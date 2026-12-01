# InternetSim

### Prerequisites

Make sure you have installed the following:
1. A C++17 compatible C++ compiler
2. [MongoDB](https://www.mongodb.com/docs/manual/installation/)
3. [MongoDB C++ Driver](https://www.mongodb.com/docs/languages/cpp/cpp-driver/current/get-started/)
4. Python's [Cython] package:

```bash
pip install Cython
```

5. Python's [pymongo] package (imported by the `Scheduler` module):

```bash
pip install pymongo
```

### Configuration

You can modify the configuration using the `config.ini` file.

### Usage

Write a simulation description file, for example, refer to the two example files in the `description` directory.

Run the script to compile:

```bash
python3 setup.py build_ext --inplace
```

Execute the program with the following command:
```bash
python3 Main.py
```

Run the regression test on the two example descriptions:
```bash
python3 -m unittest discover -s tests -v
```

The same command runs `tests/test_snapshots.py`, end-to-end tests of the snapshots on a 3-AS topology. They need a MongoDB server on `localhost:27017` (otherwise they are skipped) and write only to temporary databases (`snaptest_*`, and `internetsim_test_*` for the offloading, selected through the `INTERNETSIM_MONGO_DB` environment variable), dropped at the end. Rebuild with `--force` after changing any file in `cpp/`: Cython does not track those files.

### Offloading or versioned snapshots

`batchSize` in `config.ini` selects one of two alternative modes:

| `batchSize` | Mode | `Store;` |
|---|---|---|
| positive | offloading of the routing tables to the `RouteTable` database, in batches of `batchSize` prefixes | writes the tables to `RouteTable` and empties the memory (original behaviour) |
| `-1` | snapshots; no offloading | saves a new snapshot of the state in the simulation database; the memory is kept |

Any other value is an error. In snapshot mode a description without `Store;` runs as before, without MongoDB.

Each logical simulation has its own MongoDB database, reused by every run that continues it:

```bash
python3 Main.py --snapshot-db snap_tesi01                                   # new simulation: Store; creates S0, S1, ...
python3 Main.py --snapshot-db snap_tesi01 --snapshot-id S0                  # restore S0, continue the description after its Store;
python3 Main.py --snapshot-db snap_tesi01 --snapshot-id S0 --description attack2.txt   # restore S0, run another description
python3 Main.py --snapshot-db snap_tesi01 --delete-branch S1 --dry-run      # show what deleting S1 and its descendants would remove
python3 Main.py --snapshot-db snap_tesi01 --delete-branch S1                # delete them (never their ancestors)
```

* The first `Store;` saves every entry (checkpoint); the next ones save only the entries changed since the parent snapshot (delta), until the deltas since the last checkpoint would exceed half of the state.
* A new snapshot is a child of the last snapshot created or restored by the run: restoring an older snapshot and storing again creates an alternative branch, without changing the existing ones.
* `Store;` requires the commands before it to be simulated (`Simulate;`). A MongoDB error does not create a snapshot; the changes are saved by the next `Store;`.
* A restore needs an existing database and the same input files (relationships, policies, AS-SET, ROV-Set, Invalid-Set). The policy and ROV blocks of the description are restored with the tables.
* Only one run at a time should write to a simulation database. The database has two collections: `rib` (one document per version of an AS-prefix entry) and `snapshots` (one document per snapshot, linked by `parentId`).

### Windows

On Windows (MSVC) the MongoDB C++ Driver is expected from [vcpkg](https://vcpkg.io) (`vcpkg install mongo-cxx-driver:x64-windows`):

* `setup.py` uses `%VCPKG_ROOT%\installed\x64-windows` (override with `MONGOCXX_PREFIX`);
* `Main.py` registers its `bin` directory to load the driver DLLs (override with `MONGOCXX_BIN_DIR`).

Use the same interpreter for building and running (e.g. `python` or `py -3.14` instead of `python3`).