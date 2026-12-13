"""End-to-end tests of the versioned snapshots (snapshot mode, batchSize = -1).

Every scenario runs the real simulator in separate processes (tests/snapshot_runner.py) against the
local MongoDB server, in temporary databases snaptest_* (internetsim_test_* for the offloading),
dropped at the end. The topology is the didactic one:

    64500 (legitimate origin of P) --peer-- 64501 (intermediate) --provider of-- 64510 (attacker)

The state in memory is compared with an independent text dump (AS.dumpState) and the snapshots
are rebuilt from MongoDB by this file, without the simulator's code.

    python -m unittest tests.test_snapshots -v
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

from pymongo import MongoClient
from pymongo.errors import PyMongoError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "tests", "snapshot_runner.py")

P, P25, Q, R, NEW = "203.0.113.0/24", "203.0.113.0/25", "198.51.100.0/24", "192.0.2.0/24", "198.18.0.0/24"

TOPOLOGY = "64500|64501|0\n64501|64510|-1\n"

LEGITIMATE = f"AS 64500 announce {P};\nAS 64501 announce {Q};\nAS 64500 announce {R};\nSimulate;\n"  # 9 entries
A1 = f"AS 64510 announce {P};\nSimulate;\n"     # origin hijack of P: 3 entries change
A2 = f"AS 64510 announce {P25};\nSimulate;\n"   # sub-prefix hijack: 3 new entries
ATTACK_Q = f"AS 64510 announce {Q};\nSimulate;\n"
ANNOUNCE_NEW = f"AS 64500 announce {NEW};\nSimulate;\n"

DENY_P_TO_64510 = f"""Change routing policy:
AS 64501 peer AS 64510
filter out
add rule
match "prefix is {P}"
action "deny"
end
end
end;
"""


def mongoAvailable():
    try:
        MongoClient(serverSelectionTimeoutMS=2000).admin.command("ping")
        return True
    except PyMongoError:
        return False


def formatEntry(doc):
    """A rib document in the format of AS.dumpState()."""
    line = f"{doc['a']} {doc['p']}"

    if "r" in doc:
        table = ""
        for group in doc["r"]:
            communities = group.get("c", [""] * len(group["p"]))
            table += f"({group['o']},{group['l']}:" + "".join(f" [{p}|{c}]" for p, c in zip(group["p"], communities)) + ")"
        line += " | table " + table
    else:
        line += " | no table"

    best = doc.get("b")
    if best is None:
        line += " | no best"
    elif isinstance(best, str):
        group, community = next(
            (g, c) for g in doc["r"] for p, c in zip(g["p"], g.get("c", [""] * len(g["p"]))) if p == best
        )
        line += f" | best ({doc['p']},{group['o']},{group['l']}) [{best}|{community}]"
    else:
        line += f" | best ({best['f']},{best['o']},{best['l']}) [{best['p']}|{best['c']}]"

    if doc.get("u"):
        line += " | needUpdateBest"

    return line


def entriesOf(dump):
    """{'ASN prefix': line} of a dump."""
    return {" ".join(line.split(" ")[:2]): line for line in dump.splitlines() if line}


class Run:
    def __init__(self, output, dumps):
        self.output = output
        self.dumps = dumps

    def dump(self, name):
        path = os.path.join(self.dumps, name + ".txt")
        if not os.path.exists(path):
            raise AssertionError(f"no dump {name}:\n{self.output[-3000:]}")
        with open(path, encoding="utf-8") as f:
            return f.read()


@unittest.skipUnless(mongoAvailable(), "no MongoDB server on localhost:27017")
class SnapshotTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="snaptest_")
        cls.client = MongoClient(serverSelectionTimeoutMS=5000)
        cls.databases = []
        cls.runs = 0
        cls.write("topology.txt", TOPOLOGY)
        cls.write("invalid.txt", f"64510 {P}\n")
        cls.write("nothing.txt", "# nothing to run\n")
        try:
            cls.scenario()
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def scenario(cls):
        pass

    @classmethod
    def tearDownClass(cls):
        for name in cls.databases:
            cls.client.drop_database(name)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def newDatabase(cls, prefix="snaptest_"):
        name = prefix + uuid.uuid4().hex[:12]
        cls.databases.append(name)
        return name

    @classmethod
    def write(cls, name, text):
        with open(os.path.join(cls.tmp, name), "w", encoding="utf-8") as f:
            f.write(text)
        return name

    @classmethod
    def simulate(cls, *args, description="nothing.txt", batchSize=-1, threads=4, invalidSet=False, env=None, runner=(), ok=True,
                 randomBestRoute=None):
        """Run Main.py (through the runner) in the temporary directory; returns a Run.
        randomBestRoute: the value written in config.ini, None to leave it out."""
        cls.runs += 1
        dumps = os.path.join(cls.tmp, f"run{cls.runs}")
        os.makedirs(dumps)

        cls.write("config.ini", (
            f"[Path]\nASRelFilePath = topology.txt\ndescriptionFilePath = {description}\n"
            + ("invalidSetFilePath = invalid.txt\n" if invalidSet else "")
            + f"\n[Setting]\nthreadNum = {threads}\nbatchSize = {batchSize}\n"
            + (f"randomBestRoute = {randomBestRoute}\n" if randomBestRoute is not None else "")
        ))

        result = subprocess.run(
            [sys.executable, "-u", RUNNER, dumps, *runner, "--", *args],
            cwd=cls.tmp, capture_output=True, text=True, timeout=600, env=env,
        )
        output = result.stdout + result.stderr

        if ok and result.returncode != 0:
            raise AssertionError(f"run {args} failed ({result.returncode}):\n{output[-3000:]}")
        if not ok and result.returncode == 0:
            raise AssertionError(f"run {args} should have failed:\n{output[-3000:]}")

        return Run(output, dumps)

    @classmethod
    def reference(cls, description, invalidSet=False):
        """Final state of an uninterrupted simulation, without snapshots."""
        return cls.simulate(description=cls.write(f"reference{cls.runs + 1}.txt", description), invalidSet=invalidSet).dump("final")

    def snapshots(self, db):
        return {s["_id"]: s for s in self.client[db]["snapshots"].find()}

    def ribDocuments(self, db, snapshotId):
        return sorted(self.client[db]["rib"].find({"s": snapshotId}, {"_id": 0}), key=lambda d: (d["a"], d["p"]))

    def rebuild(self, db, snapshotId):
        """Rebuild a snapshot from MongoDB: parentId up to the checkpoint, then the versions in order."""
        snapshots = self.snapshots(db)
        chain = []
        snapshot = snapshots[snapshotId]
        while True:
            self.assertEqual(snapshot["status"], "COMMITTED")
            chain.append(snapshot)
            if snapshot["type"] == "checkpoint":
                break
            snapshot = snapshots[snapshot["parentId"]]

        entries = {}
        for snapshot in reversed(chain):
            for doc in self.client[db]["rib"].find({"s": snapshot["_id"]}):
                if doc.get("x"):
                    entries.pop((doc["a"], doc["p"]), None)
                else:
                    entries[(doc["a"], doc["p"])] = doc

        return "\n".join(sorted(formatEntry(doc) for doc in entries.values()))


class TestModes(SnapshotTestCase):
    """Test 1: batchSize selects offloading (positive) or snapshots (-1), never both."""

    def test_positive_batch_size_keeps_the_traditional_offloading_and_store(self):
        offloadingDB = self.newDatabase("internetsim_test_")
        before = set(self.client.list_database_names())
        description = self.write("store.txt", LEGITIMATE + "Store;\n" + f"AS 64501 show routes {P};\n")

        run = self.simulate(description=description, batchSize=1, env=dict(os.environ, INTERNETSIM_MONGO_DB=offloadingDB))

        document = self.client[offloadingDB]["501"].find_one({"AS": 64501, "prefix": P})
        self.assertEqual(document["route"], [{"origin": "IGP", "localPref": 80, "ASPath": ["64500"]}])
        self.assertEqual(set(self.client.list_database_names()) - before, {offloadingDB})  # no snapshot database
        self.assertNotIn("Store; snapshot", run.output)
        self.assertEqual(run.dump("final"), "")  # the traditional Store; empties the memory

    def test_snapshot_options_are_refused_with_offloading(self):
        db = self.newDatabase()
        run = self.simulate("--snapshot-db", db, batchSize=1, ok=False)
        self.assertIn("alternative", run.output)
        self.assertNotIn(db, self.client.list_database_names())

    def test_other_batch_sizes_are_refused(self):
        for batchSize in (0, -2):
            run = self.simulate(batchSize=batchSize, ok=False)
            self.assertIn("Invalid batchSize", run.output)

    def test_store_in_snapshot_mode_needs_a_database(self):
        run = self.simulate(description=self.write("store.txt", LEGITIMATE + "Store;\n"), ok=False)
        self.assertIn("needs a simulation database", run.output)

    def test_store_refuses_commands_not_simulated(self):
        db = self.newDatabase()
        run = self.simulate("--snapshot-db", db, description=self.write("pending.txt", f"AS 64500 announce {P};\nStore;\n"), ok=False)
        self.assertIn("not simulated", run.output)
        self.assertEqual(self.snapshots(db), {})

    def test_snapshot_mode_does_not_use_the_offloading_database(self):
        offloadingDB, db = self.newDatabase("internetsim_test_"), self.newDatabase()
        routeTable = self.client["RouteTable"]["501"].estimated_document_count()

        self.simulate("--snapshot-db", db, description=self.write("s0.txt", LEGITIMATE + "Store;\n"),
                 env=dict(os.environ, INTERNETSIM_MONGO_DB=offloadingDB))

        self.assertIn("S0", self.snapshots(db))
        self.assertNotIn(offloadingDB, self.client.list_database_names())
        self.assertEqual(self.client["RouteTable"]["501"].estimated_document_count(), routeTable)


class TestCheckpointAndDelta(SnapshotTestCase):
    """Tests 2 and 3: the first Store; is a full checkpoint, the next one a delta; memory is kept."""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        description = cls.write("d.txt", LEGITIMATE + "Store;\n" + f"AS 64501 show routes {P};\n" + A1 + "Store;\n")
        cls.result = cls.simulate("--snapshot-db", cls.db, description=description)

    def test_first_snapshot_is_a_checkpoint_with_every_entry(self):
        s0 = self.snapshots(self.db)["S0"]
        self.assertEqual((s0["type"], s0["status"], s0["parentId"]), ("checkpoint", "COMMITTED", None))
        self.assertEqual((s0["docs"], s0["entries"]), (9, 9))
        self.assertEqual(len(self.ribDocuments(self.db, "S0")), 9)
        self.assertEqual(self.rebuild(self.db, "S0"), self.result.dump("S0"))

    def test_store_does_not_empty_the_memory(self):
        self.assertIn("Route(prefix=203.0.113.0/24, origin=IGP, localPref=80, ASPath=64500, community=)", self.result.output)
        self.assertNotIn("No such route", self.result.output)
        self.assertEqual(self.result.dump("final"), self.result.dump("S1"))

    def test_delta_contains_exactly_the_changed_entries(self):
        s1 = self.snapshots(self.db)["S1"]
        self.assertEqual((s1["type"], s1["parentId"], s1["docs"], s1["entries"]), ("delta", "S0", 3, 9))

        before, after = entriesOf(self.result.dump("S0")), entriesOf(self.result.dump("S1"))
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        written = {f"{d['a']} {d['p']}" for d in self.ribDocuments(self.db, "S1")}
        self.assertEqual(written, changed)
        self.assertEqual(self.rebuild(self.db, "S1"), self.result.dump("S1"))

    def test_previous_snapshot_is_unchanged(self):
        self.assertEqual(self.rebuild(self.db, "S0"), self.result.dump("S0"))
        self.assertTrue(all(d["s"] == "S0" for d in self.ribDocuments(self.db, "S0")))


class TestBranchesAndRestore(SnapshotTestCase):
    """Tests 4, 5 and 11: S0 and S1 in one run, S2 from S0 in another run, then every snapshot restored
    in a new process and compared with uninterrupted simulations; all in the same database."""

    @classmethod
    def scenario(cls):
        cls.before = set(cls.client.list_database_names())
        cls.db = cls.newDatabase()

        cls.first = cls.simulate("--snapshot-db", cls.db, description=cls.write("d1.txt", LEGITIMATE + "Store;\n" + A1 + "Store;\n"))
        cls.s1Before = list(cls.client[cls.db]["rib"].find({"s": "S1"}).sort("_id"))

        cls.second = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description", cls.write("d2.txt", A2 + "Store;\n"))

        cls.restored = {
            snapshotId: cls.simulate("--snapshot-db", cls.db, "--snapshot-id", snapshotId, "--description", "nothing.txt")
            for snapshotId in ("S0", "S1", "S2")
        }

        # Continue the original description d1.txt after the Store; that created S0: A1 again, then Store;
        cls.continued = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0")
        cls.after = set(cls.client.list_database_names())

        cls.references = {
            "S0": cls.reference(LEGITIMATE),
            "S1": cls.reference(LEGITIMATE + A1),
            "S2": cls.reference(LEGITIMATE + A2),
        }

    def test_alternative_branch_is_a_new_child_of_S0(self):
        snapshots = self.snapshots(self.db)
        self.assertEqual(snapshots["S1"]["parentId"], "S0")
        self.assertEqual((snapshots["S2"]["parentId"], snapshots["S2"]["type"]), ("S0", "delta"))
        self.assertEqual(snapshots["S2"]["docs"], 3)  # only the three entries of the /25
        self.assertEqual({d["p"] for d in self.ribDocuments(self.db, "S2")}, {P25})

    def test_existing_branch_is_not_modified(self):
        self.assertEqual(list(self.client[self.db]["rib"].find({"s": "S1"}).sort("_id")), self.s1Before)
        self.assertEqual(self.rebuild(self.db, "S1"), self.first.dump("S1"))

    def test_every_snapshot_is_rebuilt_from_the_same_database(self):
        self.assertEqual(self.rebuild(self.db, "S0"), self.first.dump("S0"))
        self.assertEqual(self.rebuild(self.db, "S1"), self.first.dump("S1"))
        self.assertEqual(self.rebuild(self.db, "S2"), self.second.dump("S2"))

    def test_restored_state_equals_the_uninterrupted_simulation(self):
        for snapshotId in ("S0", "S1", "S2"):
            with self.subTest(snapshot=snapshotId):
                self.assertEqual(self.restored[snapshotId].dump("restored"), self.references[snapshotId])
        self.assertEqual(self.second.dump("S2"), self.references["S2"])

    def test_runs_reuse_the_database_of_the_simulation(self):
        self.assertEqual(self.after - self.before, {self.db})
        self.assertEqual(set(self.snapshots(self.db)), {"S0", "S1", "S2", "S3"})

    def test_original_description_continues_after_the_store(self):
        s3 = self.snapshots(self.db)["S3"]
        self.assertEqual((s3["parentId"], s3["description"]["file"], s3["description"]["line"]), ("S0", "d1.txt", 8))
        self.assertEqual(self.continued.dump("S3"), self.first.dump("S1"))
        self.assertEqual(self.rebuild(self.db, "S3"), self.first.dump("S1"))

    def test_changed_description_is_refused(self):
        description = self.write("changed.txt", LEGITIMATE + "Store;\n")
        db = self.newDatabase()
        self.simulate("--snapshot-db", db, description=description)
        self.write("changed.txt", LEGITIMATE + "Store;\n# edited\n")
        run = self.simulate("--snapshot-db", db, "--snapshot-id", "S0", ok=False)
        self.assertIn("has changed", run.output)

    def test_missing_database_or_snapshot_is_an_error(self):
        missing = self.newDatabase()
        run = self.simulate("--snapshot-db", missing, "--snapshot-id", "S0", ok=False)
        self.assertIn("does not exist", run.output)
        self.assertNotIn(missing, self.client.list_database_names())

        run = self.simulate("--snapshot-db", self.db, "--snapshot-id", "S9", ok=False)
        self.assertIn("cannot be rebuilt", run.output)

    def test_new_simulation_needs_a_new_database(self):
        run = self.simulate("--snapshot-db", self.db, description="d1.txt", ok=False)
        self.assertIn("already contains a simulation", run.output)


class TestDeleteBranch(SnapshotTestCase):
    """Test 6: S0 -> S1 -> S3 and S0 -> S2; deleting the branch of S1 removes S1 and S3 only."""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        cls.first = cls.simulate("--snapshot-db", cls.db, description=cls.write("d1.txt", LEGITIMATE + "Store;\n" + A1 + "Store;\n"))
        cls.second = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description", cls.write("d2.txt", A2 + "Store;\n"))
        cls.third = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S1", "--description", cls.write("d3.txt", ATTACK_Q + "Store;\n"))

        # What an interrupted Store; leaves (a PENDING snapshot with its documents) and a missing rib index:
        # the dry run must leave both as they are, the real deletion cleans them up when it opens the database
        database = cls.client[cls.db]
        database["snapshots"].insert_one({"_id": "S4", "parentId": "S2", "type": "delta", "status": "PENDING"})
        database["rib"].insert_one({"s": "S4", "a": 64501, "p": R, "x": True})
        database["rib"].drop_index("s_1_a_1_p_1")

        cls.before = cls.databaseState()
        cls.dryRun = cls.simulate("--snapshot-db", cls.db, "--delete-branch", "S1", "--dry-run")
        cls.afterDryRun = cls.databaseState()
        cls.deletion = cls.simulate("--snapshot-db", cls.db, "--delete-branch", "S1")
        cls.afterDeletion = cls.databaseState()
        cls.restoredS2 = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S2", "--description", "nothing.txt")

    @classmethod
    def databaseState(cls):
        """Every document of both collections and the names of the rib indexes."""
        database = cls.client[cls.db]
        return {
            "snapshots": list(database["snapshots"].find().sort("_id")),
            "rib": list(database["rib"].find().sort("_id")),
            "indexes": sorted(database["rib"].index_information()),
        }

    def test_dry_run_only_shows_the_plan(self):
        self.assertIn("Would remove the incomplete snapshot S4 (PENDING)", self.dryRun.output)
        self.assertRegex(self.dryRun.output, r"Would delete 2 snapshots \(S1, S3\) and their \d+ rib documents; kept: S0, S2\n")
        self.assertNotIn("Removed", self.dryRun.output)
        self.assertNotIn("Deleted", self.dryRun.output)
        self.assertEqual(self.afterDryRun, self.before)  # not a single document or index changed
        self.assertNotIn("s_1_a_1_p_1", self.afterDryRun["indexes"])

    def test_branch_and_descendants_are_deleted(self):
        self.assertEqual(set(self.snapshots(self.db)), {"S0", "S2"})
        self.assertEqual(self.client[self.db]["rib"].count_documents({"s": {"$in": ["S1", "S3", "S4"]}}), 0)
        self.assertIn("Removed the incomplete snapshot S4 (PENDING)", self.deletion.output)
        self.assertIn("Deleting 2 snapshots (S1, S3)", self.deletion.output)
        self.assertIn("s_1_a_1_p_1", self.afterDeletion["indexes"])

    def test_shared_ancestor_and_other_branch_remain_restorable(self):
        self.assertEqual(self.rebuild(self.db, "S0"), self.first.dump("S0"))
        self.assertEqual(self.rebuild(self.db, "S2"), self.second.dump("S2"))
        self.assertEqual(self.restoredS2.dump("restored"), self.second.dump("S2"))


class TestTombstone(SnapshotTestCase):
    """Test 7: an export filter makes 64510 lose its only route to P: the entry disappears."""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        cls.result = cls.simulate("--snapshot-db", cls.db, description=cls.write("d.txt", LEGITIMATE + "Store;\n" + DENY_P_TO_64510 + "Store;\n"))
        cls.restored = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S1", "--description", "nothing.txt")
        cls.referenceState = cls.reference(LEGITIMATE + DENY_P_TO_64510)

    def test_deleted_entry_is_saved_as_a_tombstone(self):
        self.assertIn(f"64510 {P}", entriesOf(self.result.dump("S0")))
        self.assertNotIn(f"64510 {P}", entriesOf(self.result.dump("S1")))

        s1 = self.snapshots(self.db)["S1"]
        self.assertEqual((s1["type"], s1["docs"], s1["entries"]), ("delta", 1, 8))
        self.assertEqual(self.ribDocuments(self.db, "S1"), [{"s": "S1", "a": 64510, "p": P, "x": True}])

    def test_tombstone_hides_the_older_version(self):
        self.assertEqual(self.rebuild(self.db, "S1"), self.result.dump("S1"))
        self.assertEqual(self.restored.dump("restored"), self.referenceState)
        self.assertEqual(self.rebuild(self.db, "S0"), self.result.dump("S0"))  # S0 still has the entry


class TestPeriodicCheckpoint(SnapshotTestCase):
    """Test 8: a new checkpoint when the delta documents since the last one exceed half of the entries."""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        description = LEGITIMATE + "Store;\n" + A1 + "Store;\n" + ATTACK_Q + "Store;\n" + ANNOUNCE_NEW + "Store;\n"
        cls.result = cls.simulate("--snapshot-db", cls.db, description=cls.write("d.txt", description))
        cls.restored = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S3", "--description", "nothing.txt")

    def test_threshold(self):
        snapshots = self.snapshots(self.db)
        summary = {i: (s["type"], s["docs"], s["entries"]) for i, s in snapshots.items()}
        self.assertEqual(summary, {
            "S0": ("checkpoint", 9, 9),
            "S1": ("delta", 3, 9),        # 3 <= 0.5 * 9
            "S2": ("checkpoint", 9, 9),   # 3 + 2 > 0.5 * 9: the 2 changed entries become a full checkpoint
            "S3": ("delta", 3, 12),       # 3 <= 0.5 * 12, counted from S2
        })

    def test_restore_reads_from_the_last_checkpoint(self):
        self.assertIn("chain S2 > S3", self.restored.output)
        self.assertEqual(self.restored.dump("restored"), self.result.dump("S3"))
        for snapshotId in ("S0", "S1", "S2", "S3"):
            self.assertEqual(self.rebuild(self.db, snapshotId), self.result.dump(snapshotId))


class TestFailedStore(SnapshotTestCase):
    """Test 9: a MongoDB error or an interruption never leaves a valid incomplete snapshot."""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        description = LEGITIMATE + "Store;\n" + A1 + "Store;\n" + ANNOUNCE_NEW + "Store;\n"
        # insert_many #1 writes S0, #2 (the Store; after A1) fails, #3 writes the last Store;
        cls.result = cls.simulate("--snapshot-db", cls.db, description=cls.write("d.txt", description), runner=("--fail-insert", "2"))

        cls.crashDB = cls.newDatabase()
        cls.crash = cls.simulate("--snapshot-db", cls.crashDB, description=cls.write("s0.txt", LEGITIMATE + "Store;\n"),
                            runner=("--crash-before-commit",), ok=False)
        cls.pendingLeft = list(cls.client[cls.crashDB]["snapshots"].find())
        cls.ribLeft = cls.client[cls.crashDB]["rib"].count_documents({})
        cls.restoreAfterCrash = cls.simulate("--snapshot-db", cls.crashDB, "--snapshot-id", "S0", "--description", "nothing.txt", ok=False)

    def test_failed_write_is_not_a_snapshot(self):
        self.assertIn("snapshot not saved (simulated failure of insert_many)", self.result.output)
        snapshots = self.snapshots(self.db)
        self.assertEqual(set(snapshots), {"S0", "S1"})
        self.assertTrue(all(s["status"] == "COMMITTED" for s in snapshots.values()))

    def test_changes_are_kept_for_the_next_store(self):
        s1 = self.snapshots(self.db)["S1"]
        self.assertEqual((s1["parentId"], s1["type"], s1["docs"], s1["entries"]), ("S0", "delta", 6, 12))
        self.assertEqual(self.rebuild(self.db, "S1"), self.result.dump("S1"))  # contains A1 and the new prefix

    def test_interrupted_store_is_never_restored(self):
        self.assertEqual([(s["_id"], s["status"]) for s in self.pendingLeft], [("S0", "PENDING")])
        self.assertEqual(self.ribLeft, 9)
        self.assertIn("Removed the incomplete snapshot S0 (PENDING)", self.restoreAfterCrash.output)
        self.assertIn("cannot be rebuilt", self.restoreAfterCrash.output)
        self.assertEqual(self.client[self.crashDB]["rib"].count_documents({}), 0)


class TestUnusualEntries(SnapshotTestCase):
    """The snapshot keeps the state as it is. Before the correction of A1 the withdrawals of S2 left unusual
    entries (obsolete best routes, needUpdateBest flags, an empty table with a default best route, entries
    with only the flag): now they must leave none (tests/test_withdrawals.py tests the withdrawals).
    S1 also changes three prefixes in parallel (4 threads) with the tracking active."""

    UNKNOWN = "198.18.9.0/24"

    @classmethod
    def scenario(cls):
        hijacks = f"AS 64510 announce {P};\nAS 64510 announce {Q};\nAS 64510 announce {R};\nSimulate;\n"
        withdrawals = f"AS 64510 withdraw {P};\nSimulate;\nAS 64510 withdraw {cls.UNKNOWN};\nSimulate;\n"
        after = f"AS 64510 announce {P};\nAS 64510 announce {cls.UNKNOWN};\nSimulate;\nAS 64500 withdraw {R};\nSimulate;\n"
        # four more prefixes (21 entries), so that S1 (8 changed entries) stays a delta
        extra = "".join(f"AS 64500 announce 198.18.{i}.0/24;\n" for i in range(1, 5)) + "Simulate;\n"
        before = LEGITIMATE + extra + "Store;\n" + hijacks + "Store;\n" + withdrawals + "Store;\nStore;\n"

        cls.db = cls.newDatabase()
        cls.first = cls.simulate("--snapshot-db", cls.db, description=cls.write("before.txt", before))
        cls.resumed = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S2", "--description", cls.write("after.txt", after + "Store;\n"))

        cls.referenceDB = cls.newDatabase()
        cls.uninterrupted = cls.simulate("--snapshot-db", cls.referenceDB, description=cls.write("all.txt", before + after + "Store;\n"))

    def test_parallel_changes_are_all_tracked(self):
        s1 = self.snapshots(self.db)["S1"]
        before, after = entriesOf(self.first.dump("S0")), entriesOf(self.first.dump("S1"))
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        self.assertEqual(s1["type"], "delta")
        self.assertEqual({f"{d['a']} {d['p']}" for d in self.ribDocuments(self.db, "S1")}, changed)
        self.assertEqual(self.rebuild(self.db, "S1"), self.first.dump("S1"))

    def test_withdrawals_leave_no_obsolete_best_routes_or_flags(self):
        documents = {(d["a"], d["p"]): d for d in self.ribDocuments(self.db, "S2")}
        self.assertFalse(any(isinstance(d.get("b"), dict) for d in documents.values()))  # every best route is a candidate
        self.assertFalse(any(d.get("u") for d in documents.values()))
        self.assertNotIn(self.UNKNOWN, self.first.dump("S2"))  # withdrawn without being announced: no entry
        ofP = lambda dump: {key: line for key, line in entriesOf(dump).items() if key.endswith(" " + P)}
        self.assertEqual(ofP(self.first.dump("S2")), ofP(self.first.dump("S0")))  # P as before the hijack
        self.assertEqual(self.rebuild(self.db, "S2"), self.first.dump("S2"))

    def test_store_without_changes_writes_an_empty_delta(self):
        s3 = self.snapshots(self.db)["S3"]
        self.assertEqual((s3["parentId"], s3["type"], s3["docs"]), ("S2", "delta", 0))
        self.assertEqual(self.rebuild(self.db, "S3"), self.first.dump("S2"))

    def test_resumed_simulation_equals_the_uninterrupted_one(self):
        self.assertEqual(self.resumed.dump("restored"), self.first.dump("S2"))
        self.assertEqual(self.resumed.dump("final"), self.uninterrupted.dump("final"))


class TestConfigurationRestore(SnapshotTestCase):
    """Test 10: policies (with communities) and ROV of the description are restored with the tables."""

    BEFORE = f"""Change routing policy:
AS 64501 peer AS 64500
filter in
add rule
match "any"
action "community add 64501:100;local-pref 80"
end
end
end;
Change routing policy:
AS 64501 peer AS 64510
filter out
add rule
match "community contains 64501:100"
action "prepend 2"
end
end
end;
{LEGITIMATE}Change non-BGP policy:
AS 64501 enable ROV
end;
"""

    AFTER = f"""{A1}{ANNOUNCE_NEW}Change routing policy:
AS 64501 peer AS 64510
filter out
add rule
match "prefix is {R}"
action "deny"
end
end
end;
"""

    @classmethod
    def scenario(cls):
        cls.db = cls.newDatabase()
        cls.first = cls.simulate("--snapshot-db", cls.db, description=cls.write("before.txt", cls.BEFORE + "Store;\n"), invalidSet=True)
        cls.resumed = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description",
                              cls.write("after.txt", cls.AFTER + "Store;\n"), invalidSet=True)

        cls.referenceDB = cls.newDatabase()
        cls.uninterrupted = cls.simulate("--snapshot-db", cls.referenceDB, invalidSet=True,
                                    description=cls.write("all.txt", cls.BEFORE + "Store;\n" + cls.AFTER + "Store;\n"))

    def test_communities_are_saved(self):
        entry = next(d for d in self.ribDocuments(self.db, "S0") if (d["a"], d["p"]) == (64510, P))
        self.assertEqual(entry["r"], [{"o": "IGP", "l": 60, "p": ["64501 64501 64500"], "c": ["64501:100"]}])

    def test_policy_blocks_are_saved_in_the_snapshot(self):
        snapshots = self.snapshots(self.db)
        self.assertEqual([kind for kind, _ in snapshots["S0"]["config"]], ["routing", "routing", "nonbgp"])
        self.assertEqual([kind for kind, _ in snapshots["S1"]["config"]], ["routing"])  # only the new block

    def test_resumed_simulation_equals_the_uninterrupted_one(self):
        self.assertEqual(self.resumed.dump("restored"), self.first.dump("S0"))
        self.assertEqual(self.resumed.dump("final"), self.uninterrupted.dump("final"))
        self.assertEqual(self.rebuild(self.db, "S1"), self.rebuild(self.referenceDB, "S1"))

    def test_rov_and_policies_act_after_the_restore(self):
        final = entriesOf(self.resumed.dump("final"))
        self.assertNotIn("[64510|", final[f"64501 {P}"])                  # ROV of 64501 rejected the hijack
        self.assertIn("[64501 64501 64500|64501:100]", final[f"64510 {NEW}"])  # import and export rules


if __name__ == "__main__":
    unittest.main()
