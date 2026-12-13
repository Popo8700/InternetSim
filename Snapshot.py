"""Versioned snapshots of a simulation in MongoDB (snapshot mode, batchSize = -1).

A logical simulation has its own database, reused by every run of the program that continues it.
The database has two collections:

    rib        one document per version of an entry (AS, prefix), written by one snapshot:
               {s: snapshot, a: AS, p: prefix, r: candidate routes, b: best route, u: needUpdateBest}
               or the tombstone {s, a, p, x: true} when the entry no longer exists
    snapshots  one document per snapshot: {_id, parentId, type, status, docs, entries,
               config, description, inputs (root only),
               randomBestRouteSeed (root only, with randomBestRoute = true)}

The first snapshot is a checkpoint (all the entries); the next ones are deltas (only the entries
changed since the parent), until the deltas accumulated since the last checkpoint would exceed
half of the state: then the snapshot is a new checkpoint. Snapshots form a tree through parentId;
a branch is a path in the tree. Only one run at a time writes into a database.
"""

import hashlib
import re
import time

from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from pymongo import ASCENDING, MongoClient, WriteConcern
from pymongo.errors import PyMongoError

from AS import AS
from Interpreter import Interpreter

MONGO_URI = "mongodb://localhost:27017"
BATCH_SIZE = 10000          # rib documents per insert_many
CHECKPOINT_THRESHOLD = 0.5  # fraction of the state that the deltas since the last checkpoint may reach


class SnapshotError(Exception):
    pass


def fileHash(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def inputFingerprint(config):
    """Hash of the structural input files: a snapshot is restored only with the same ones."""
    digest = hashlib.sha256()
    for key in ("ASRelFilePath", "policyFilePath", "ASSetFilePath", "ROVSetFilePath", "invalidSetFilePath"):
        path = config["Path"].get(key)
        digest.update(f"{key}={fileHash(path) if path else '-'};".encode("utf-8"))
    return digest.hexdigest()


class SnapshotDB:
    def __init__(self, name, config, mustExist, dryRun=False):
        """Open the database of a logical simulation.

        mustExist=True: the database must already exist (restoring a snapshot, deleting a branch).
        mustExist=False: a new simulation; the database must not contain snapshots yet.
        dryRun=True: preview of --delete-branch; the database is only read, never written.
        """
        client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)

        if mustExist and name not in client.list_database_names():
            raise SnapshotError(f"the simulation database '{name}' does not exist")

        self.name = name
        self.config = config
        self.db = client.get_database(name, write_concern=WriteConcern(j=True))
        self.rib = self.db["rib"]
        self.snapshots = self.db["snapshots"]

        self.removeIncomplete(dryRun)

        if not mustExist and self.snapshots.count_documents({}) > 0:
            raise SnapshotError(
                f"the database '{name}' already contains a simulation: "
                f"continue it with --snapshot-id, or start a new simulation in a new database"
            )

        if not dryRun:
            self.rib.create_index([("s", ASCENDING), ("a", ASCENDING), ("p", ASCENDING)], unique=True)

        self.head = None        # snapshot created or restored last by this run: parent of the next one
        self.policies = []      # policy and ROV blocks applied since the root: [kind, text]
        self.savedPolicies = 0  # how many of them are already saved in the chain of the head

    def removeIncomplete(self, dryRun=False):
        """Remove the snapshots left PENDING (Store; interrupted) or DELETING (deletion interrupted).
        In a dry run, only say which ones a real run would remove."""
        for snapshot in self.snapshots.find({"status": {"$ne": "COMMITTED"}}, {"_id": 1, "status": 1}):
            if dryRun:
                print(f"Would remove the incomplete snapshot {snapshot['_id']} ({snapshot['status']})")
                continue
            self.rib.delete_many({"s": snapshot["_id"]})
            self.snapshots.delete_one({"_id": snapshot["_id"]})
            print(f"Removed the incomplete snapshot {snapshot['_id']} ({snapshot['status']})")

    def loadAll(self):
        """All the snapshot documents, by id (the collection holds one small document per snapshot)."""
        return {snapshot["_id"]: snapshot for snapshot in self.snapshots.find({})}

    @staticmethod
    def chain(snapshots, snapshotId):
        """Snapshots whose rib documents rebuild snapshotId: its last checkpoint, then the deltas, in order."""
        chain = []
        snapshot = snapshots.get(snapshotId)

        while True:
            if snapshot is None or snapshot["status"] != "COMMITTED":
                raise SnapshotError(f"the snapshot {snapshotId} cannot be rebuilt: an ancestor is missing or not committed")

            chain.append(snapshot)
            if snapshot["type"] == "checkpoint":
                break
            snapshot = snapshots.get(snapshot["parentId"])

        chain.reverse()
        return chain

    @staticmethod
    def nextId(snapshots):
        numbers = [int(i[1:]) for i in snapshots if re.fullmatch(r"S\d+", i)]
        return f"S{max(numbers) + 1 if numbers else 0}"

    def recordPolicy(self, kind, text):
        """A 'Change routing policy' (kind 'routing') or 'Change non-BGP policy' ('nonbgp') block of the description."""
        self.policies.append([kind, text])

    # Store;

    def store(self, topology, descriptionFilePath, line):
        """Save the current state as a new snapshot, child of the head.

        Returns the new id, or None if MongoDB failed: then nothing is valid, the head does not move
        and the changed entries are kept, so the next Store; saves them.
        """
        start = time.time()
        snapshotId = None

        try:
            snapshots = self.loadAll()
            snapshotId = self.nextId(snapshots)

            if self.head is None:
                full, entries = True, None
            else:
                docs, created, deleted = AS.countChanges()
                chain = self.chain(snapshots, self.head)
                entries = chain[-1]["entries"] + created - deleted
                accumulated = sum(s["docs"] for s in chain[1:]) + docs  # delta documents since the checkpoint
                full = accumulated > CHECKPOINT_THRESHOLD * entries

            snapshot = {
                "_id": snapshotId,
                "parentId": self.head,
                "type": "checkpoint" if full else "delta",
                "status": "PENDING",
                "description": {"file": descriptionFilePath, "sha256": fileHash(descriptionFilePath), "line": line},
            }
            policies = self.policies if full else self.policies[self.savedPolicies:]
            if policies:
                snapshot["config"] = [list(p) for p in policies]
            if self.head is None:
                snapshot["inputs"] = inputFingerprint(self.config)
                if AS.randomBestRouteSeed() is not None:  # the random order of the ASNs, used again by every restore
                    snapshot["randomBestRouteSeed"] = AS.randomBestRouteSeed()

            self.snapshots.insert_one(snapshot)

            written = 0
            batch = []
            for ASN in topology.ASes:
                for document in AS.exportEntries(ASN, snapshotId, full):
                    batch.append(RawBSONDocument(document))
                    if len(batch) == BATCH_SIZE:
                        self.rib.insert_many(batch, ordered=False)
                        written += len(batch)
                        batch = []
            if batch:
                self.rib.insert_many(batch, ordered=False)
                written += len(batch)

            if full:
                entries = written
            elif written != docs:
                raise SnapshotError(f"{written} documents exported instead of {docs}")

            stored = self.rib.count_documents({"s": snapshotId})
            if stored != written:
                raise SnapshotError(f"{stored} documents in rib instead of {written}")

            result = self.snapshots.update_one(
                {"_id": snapshotId, "status": "PENDING"},
                {"$set": {"status": "COMMITTED", "docs": written, "entries": entries}},
            )
            if result.modified_count != 1:
                raise SnapshotError("the snapshot document changed while it was being written")

        except (PyMongoError, SnapshotError) as e:
            print(f"Store; at line {line}: snapshot not saved ({e}). The changes are kept for the next Store;")
            if snapshotId is not None:
                try:
                    self.rib.delete_many({"s": snapshotId})
                    self.snapshots.delete_one({"_id": snapshotId})
                except PyMongoError:
                    pass  # the PENDING snapshot is removed the next time the database is opened
            return None

        parent = self.head
        self.head = snapshotId
        self.savedPolicies = len(self.policies)
        AS.clearChanges()
        AS.setTracking(True)

        print(
            f"Store; snapshot {snapshotId} ({snapshot['type']}, parent {parent}): "
            f"{written} documents, {entries} entries, {time.time() - start:.2f} s"
        )
        return snapshotId

    # Restore

    def restore(self, snapshotId, topology):
        """Load a committed snapshot into a simulator that has just loaded its topology and input files.

        Returns the 'description' field of the snapshot (file, sha256, line of the Store;).
        """
        start = time.time()
        snapshots = self.loadAll()
        chain = self.chain(snapshots, snapshotId)

        root = next((s for s in snapshots.values() if s["parentId"] is None), None)
        if root is None or root.get("inputs") != inputFingerprint(self.config):
            raise SnapshotError("the input files (relationships, policies, AS-SET, ROV-Set, Invalid-Set) differ from those of the simulation")

        # randomBestRoute: the saved best routes follow the order of the simulation (lowest ASN or the random
        # order of its seed), and the next changes compare new routes with them: the order cannot change
        seed = root.get("randomBestRouteSeed")
        if (seed is None) != (AS.randomBestRouteSeed() is None):
            raise SnapshotError(f"randomBestRoute must be {'false' if seed is None else 'true'} in config.ini, as in the simulation")
        if seed is not None:
            AS.setRandomBestRoute(seed)

        # Policy and ROV blocks of the description, applied again without simulating:
        # the routing tables in the snapshot already contain their effect
        self.policies = [list(p) for s in chain for p in s.get("config", [])]
        for kind, text in self.policies:
            if kind == "routing":
                Interpreter().changeRoutingPolicy(topology, text)
            else:
                Interpreter().changeNonBGPPolicy(topology, text)
        self.savedPolicies = len(self.policies)

        # Routing tables: the versions of the chain, from the checkpoint on, each replacing the previous one
        AS.setTracking(False)
        rib = self.rib.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))
        read = 0

        for snapshot in chain:
            n = 0
            for document in rib.find({"s": snapshot["_id"]}, {"_id": 0}):
                AS.loadEntry(bytes(document.raw))  # pymongo may return a memoryview for some documents of a batch
                n += 1
            if n != snapshot["docs"]:
                raise SnapshotError(f"the snapshot {snapshot['_id']} has {n} documents in rib instead of {snapshot['docs']}")
            read += n

        entries = AS.countEntries()
        if entries != chain[-1]["entries"]:
            raise SnapshotError(f"{entries} entries restored instead of {chain[-1]['entries']}")

        AS.clearChanges()
        AS.setTracking(True)
        self.head = snapshotId

        print(
            f"Restored snapshot {snapshotId} from {self.name} (chain {' > '.join(s['_id'] for s in chain)}): "
            f"{read} documents, {entries} entries, {time.time() - start:.2f} s"
        )
        return chain[-1]["description"]

    # Deleting a branch

    def deleteSubtree(self, snapshotId, dryRun):
        """Delete a snapshot and all its descendants, never its ancestors.

        No other snapshot depends on them, so the others remain restorable. The snapshots are deleted
        from the leaves upwards: an interruption leaves a consistent tree.
        """
        # Only committed snapshots: a real run has already removed the incomplete ones when opening the database
        snapshots = {i: s for i, s in self.loadAll().items() if s["status"] == "COMMITTED"}
        if snapshotId not in snapshots:
            raise SnapshotError(f"the snapshot {snapshotId} does not exist in {self.name}")

        children = {}
        for snapshot in snapshots.values():
            children.setdefault(snapshot["parentId"], []).append(snapshot["_id"])

        order = []  # descendants before their parent
        stack = [(snapshotId, False)]
        while stack:
            current, visited = stack.pop()
            if visited:
                order.append(current)
            else:
                stack.append((current, True))
                stack.extend((child, False) for child in children.get(current, []))

        documents = sum(snapshots[i].get("docs", 0) for i in order)
        kept = sorted(set(snapshots) - set(order))
        print(f"{'Would delete' if dryRun else 'Deleting'} {len(order)} snapshots ({', '.join(reversed(order))}) "
              f"and their {documents} rib documents; kept: {', '.join(kept) if kept else 'none'}")

        if dryRun:
            return order

        for current in order:
            self.snapshots.update_one({"_id": current}, {"$set": {"status": "DELETING"}})
            self.rib.delete_many({"s": current})
            self.snapshots.delete_one({"_id": current})

        remaining = self.loadAll()
        for snapshot in remaining.values():
            if snapshot["parentId"] is not None and snapshot["parentId"] not in remaining:
                raise SnapshotError(f"the snapshot {snapshot['_id']} lost its parent {snapshot['parentId']}")

        print(f"Deleted {len(order)} snapshots")
        return order
