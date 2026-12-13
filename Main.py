import os
import sys

if sys.platform == "win32":
    # Python >= 3.8 does not search PATH for the DLLs of extension modules:
    # register the mongo-cxx-driver (vcpkg) bin directory before importing them
    os.add_dll_directory(os.environ.get(
        "MONGOCXX_BIN_DIR",
        os.path.join(os.environ.get("VCPKG_ROOT", r"C:\dev\vcpkg"), "installed", "x64-windows", "bin"),
    ))

from Topology import Topology
from Scheduler import Scheduler
from AS import AS
from Interpreter import Interpreter
from Engine import Engine, offloadingEnabled, randomBestRoute
from Snapshot import SnapshotDB, SnapshotError, fileHash

import argparse
import configparser
import time
import random


def generate_random_prefix():
    subnet = random.randint(1, 32)
    
    ip_int = random.getrandbits(32)
    
    mask = (0xFFFFFFFF << (32 - subnet)) & 0xFFFFFFFF
    network_int = ip_int & mask
    
    octets = [
        (network_int >> 24) & 0xFF,
        (network_int >> 16) & 0xFF,
        (network_int >> 8) & 0xFF,
        network_int & 0xFF
    ]
    
    return ".".join(map(str, octets)) + "/" + str(subnet)


def parseArguments(argv):
    parser = argparse.ArgumentParser(description="InternetSim")
    parser.add_argument("--snapshot-db", metavar="DB",
                        help="MongoDB database of the logical simulation (snapshot mode, batchSize = -1): "
                             "a new database starts a new simulation")
    parser.add_argument("--snapshot-id", metavar="ID",
                        help="restore this snapshot of --snapshot-db and continue from it")
    parser.add_argument("--description", metavar="FILE",
                        help="description to run instead of descriptionFilePath of config.ini; with --snapshot-id, "
                             "the default is the rest of the description that created the snapshot")
    parser.add_argument("--delete-branch", metavar="ID",
                        help="delete this snapshot of --snapshot-db and all its descendants, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --delete-branch: only show what would be deleted")

    args = parser.parse_args(argv)

    if (args.snapshot_id or args.delete_branch) and not args.snapshot_db:
        parser.error("--snapshot-id and --delete-branch need --snapshot-db")

    if args.dry_run and not args.delete_branch:
        parser.error("--dry-run is used with --delete-branch")

    return args


def main(argv=None):
    args = parseArguments(argv)

    config = configparser.ConfigParser()
    config.read("config.ini")

    offloading = offloadingEnabled(config)

    if args.delete_branch:
        SnapshotDB(args.snapshot_db, config, mustExist=True, dryRun=args.dry_run).deleteSubtree(args.delete_branch, args.dry_run)
        return

    if offloading and args.snapshot_db:
        raise SnapshotError("snapshots and offloading are alternative: set batchSize = -1 to use --snapshot-db")

    # Last tie-break of the best route: the lowest peer ASN, or a random order of the ASNs drawn now
    # (a restored snapshot brings back the order of its simulation, see SnapshotDB.restore)
    AS.setRandomBestRoute(random.getrandbits(63) if randomBestRoute(config) else None)

    snapshots = None
    if args.snapshot_db:
        snapshots = SnapshotDB(args.snapshot_db, config, mustExist=args.snapshot_id is not None)

    topology = Topology()
    interpreter = Interpreter()
    interpreter.loadRoutingInformation(config, topology)

    descriptionFilePath = args.description or config["Path"]["descriptionFilePath"]
    startAfterLine = 0

    if args.snapshot_id:
        origin = snapshots.restore(args.snapshot_id, topology)

        if not args.description:  # continue the description that created the snapshot
            descriptionFilePath, startAfterLine = origin["file"], origin["line"]

            if not os.path.isfile(descriptionFilePath) or fileHash(descriptionFilePath) != origin["sha256"]:
                raise SnapshotError(
                    f"the description {descriptionFilePath} that created {args.snapshot_id} is missing or has changed: "
                    f"pass the commands to run with --description"
                )

    engine = Engine(config, snapshots)
    engine.run(descriptionFilePath, topology, startAfterLine)


if __name__ == "__main__":

    try:
        main()

    except SnapshotError as e:
        sys.exit(f"Error: {e}")
