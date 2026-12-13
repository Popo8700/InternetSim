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

The same command runs `tests/test_snapshots.py`, `tests/test_typen.py` and `tests/test_random_best_route.py`, end-to-end tests of the snapshots, of the Type-N announcements and of `randomBestRoute` on small topologies. They need a MongoDB server on `localhost:27017` (otherwise they are skipped) and write only to temporary databases (`snaptest_*`, and `internetsim_test_*` for the offloading, selected through the `INTERNETSIM_MONGO_DB` environment variable), dropped at the end. Rebuild with `--force` after changing any file in `cpp/`: Cython does not track those files.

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

### Type-N attacks

In a Type-N hijack the attacker H does not claim to own the prefix P (that is a Type-0, `AS H announce P;`): it announces P with a fake AS path `H s1 ... sN` that ends with the legitimate origin `sN`. N is the number of ASes after H. The description gives the fake suffix explicitly:

```
AS 64500 announce 203.0.113.0/24;
Simulate;
Prepend with [64500], AS 64510 announce 203.0.113.0/24;
Simulate;
```

The neighbors of 64510 receive the AS path `64510 64500` (Type-1); with `Prepend with [64501, 64500], ...` they would receive `64510 64501 64500` (Type-2).

* `Prepend with` is the syntax of the InternetSimCentrality fork: it is not BGP prepending (repeating one's own ASN), it gives the fake suffix.
* Only the first announcement of H changes. H keeps its own origin route, and the rest is the normal propagation: loop detection (an AS of the suffix discards the announcement), ROV (which checks the last AS of the path, the apparent origin), policies, preferences and valley-free export.
* The suffix must be non-empty, contain only ASes of the topology and not contain H; an invalid line stops the description with an error that names the line. The program does not check that the suffix is a realistic Type-N path (real links between its ASes, no real link between H and `s1`): that is up to the description.
* Put the legitimate announcement and the attack on the same prefix in different steps (`Simulate;` in between): two announcements of the same prefix in one step depend on the threads.
* The fake suffix exists only in that first announcement: if H re-announces P later (the refresh after a `Change routing policy` block on one of its sessions), its neighbors receive the plain path `H`, i.e. a Type-0.
* Snapshots and offloading need nothing special: the fake routes are normal routes.

### Last tie-break of the best route

Between routes equal in local preference, AS path length and origin, InternetSim prefers the peer with the lowest ASN. `randomBestRoute` in the `[Setting]` section of `config.ini` changes only this last step:

| `randomBestRoute` | Last tie-break |
|---|---|
| `false` (default, also when absent) | the peer with the lowest ASN |
| `true` | a random peer among the equivalent ones, each with the same probability |

Any other value is an error.

* With `true`, every run draws a seed, which fixes a random order of all the ASNs (`Route::tieBreakKey` in `cpp/Route.cpp`). The comparison operators of `Route` compare the positions of the two peers in this order instead of their ASNs. Nothing is drawn while comparing: the same routes always give the same choice, the full and the incremental selection of the best route agree, and the threads only read the seed.
* The order is the same for every AS and prefix of a run. Each choice is uniform over the runs, but it is not independent of the other choices of the same run: between the same two peers, the same one wins everywhere.
* The first snapshot of a simulation saves the seed (`randomBestRouteSeed`), and every restore uses it again. A restore with a different `randomBestRoute` is refused. In the default mode the snapshot documents do not change.
* This is an experimental option, not a BGP rule. BGP breaks the last ties with the BGP Identifier and the peer address, which InternetSim does not model.

### Windows

On Windows (MSVC) the MongoDB C++ Driver is expected from [vcpkg](https://vcpkg.io) (`vcpkg install mongo-cxx-driver:x64-windows`):

* `setup.py` uses `%VCPKG_ROOT%\installed\x64-windows` (override with `MONGOCXX_PREFIX`);
* `Main.py` registers its `bin` directory to load the driver DLLs (override with `MONGOCXX_BIN_DIR`).

Use the same interpreter for building and running (e.g. `python` or `py -3.14` instead of `python3`).