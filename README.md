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

### Windows

On Windows (MSVC) the MongoDB C++ Driver is expected from [vcpkg](https://vcpkg.io) (`vcpkg install mongo-cxx-driver:x64-windows`):

* `setup.py` uses `%VCPKG_ROOT%\installed\x64-windows` (override with `MONGOCXX_PREFIX`);
* `Main.py` registers its `bin` directory to load the driver DLLs (override with `MONGOCXX_BIN_DIR`).

Use the same interpreter for building and running (e.g. `python` or `py -3.14` instead of `python3`).