"""Runs Main.main() in this process and writes the routing state to text files, for the snapshot tests.

    python snapshot_runner.py DUMP_DIR [--seed N] [--fail-insert N] [--crash-before-commit] -- MAIN_ARGUMENTS...

DUMP_DIR receives <snapshot id>.txt after every successful Store; (the state in memory at that
moment), restored.txt after a restore, final.txt at the end and seed.txt, the seed of the random
order of randomBestRoute (None in the default mode). --seed N seeds the Python random module
before Main.main(), so that the seed it draws is reproducible. --fail-insert N makes the N-th
insert_many of the run raise a MongoDB error; --crash-before-commit ends the process just before
a snapshot becomes COMMITTED. The state is written by AS.dumpState(), which does not use the
snapshot documents.
"""

import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import Main  # registers the DLL directory of the MongoDB driver before the extension modules
import Snapshot
from AS import AS
from pymongo.collection import Collection
from pymongo.errors import PyMongoError


def main():
    separator = sys.argv.index("--")
    options, mainArguments = sys.argv[1:separator], sys.argv[separator + 1:]
    dumpDir = options.pop(0)

    def dump(name):
        with open(os.path.join(dumpDir, name + ".txt"), "w", encoding="utf-8") as f:
            f.write(AS.dumpState())

    store, restore = Snapshot.SnapshotDB.store, Snapshot.SnapshotDB.restore

    def storeAndDump(self, *args):
        snapshotId = store(self, *args)
        if snapshotId:
            dump(snapshotId)
        return snapshotId

    def restoreAndDump(self, *args):
        description = restore(self, *args)
        dump("restored")
        return description

    Snapshot.SnapshotDB.store = storeAndDump
    Snapshot.SnapshotDB.restore = restoreAndDump

    if "--fail-insert" in options:
        failAt = int(options[options.index("--fail-insert") + 1])
        insertMany, calls = Collection.insert_many, [0]

        def failingInsertMany(self, *args, **kwargs):
            calls[0] += 1
            if calls[0] == failAt:
                raise PyMongoError("simulated failure of insert_many")
            return insertMany(self, *args, **kwargs)

        Collection.insert_many = failingInsertMany

    if "--seed" in options:
        random.seed(int(options[options.index("--seed") + 1]))

    if "--crash-before-commit" in options:
        updateOne = Collection.update_one

        def crashingUpdateOne(self, filter, update, *args, **kwargs):
            if update.get("$set", {}).get("status") == "COMMITTED":
                sys.stdout.flush()
                os._exit(3)
            return updateOne(self, filter, update, *args, **kwargs)

        Collection.update_one = crashingUpdateOne

    try:
        Main.main(mainArguments)
    except Snapshot.SnapshotError as e:
        sys.exit(f"Error: {e}")

    dump("final")
    with open(os.path.join(dumpDir, "seed.txt"), "w", encoding="utf-8") as f:
        f.write(str(AS.randomBestRouteSeed()))


if __name__ == "__main__":
    main()
