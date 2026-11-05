import os
import sys
from distutils.core import setup
from distutils.extension import Extension
from Cython.Build import cythonize
from Cython.Distutils import build_ext

common_libraries = []
common_library_dirs = []

if sys.platform == "win32":
    # MSVC + mongo-cxx-driver installed with vcpkg (x64-windows triplet)
    mongo_prefix = os.environ.get(
        "MONGOCXX_PREFIX",
        os.path.join(os.environ.get("VCPKG_ROOT", r"C:\dev\vcpkg"), "installed", "x64-windows"),
    )
    common_compile_args = ["/std:c++17"]
    common_link_args = []
    common_include_dirs = [
        os.path.join(mongo_prefix, "include", "mongocxx", "v_noabi"),
        os.path.join(mongo_prefix, "include", "bsoncxx", "v_noabi"),
        os.path.join(mongo_prefix, "include"),
        "./parallel_hashmap"
    ]
    # Import library names of mongo-cxx-driver 4.4.0 (vcpkg), see <prefix>/lib
    common_libraries = ["mongocxx1-v1-rhi-md", "bsoncxx1-v1-rhi-md"]
    common_library_dirs = [os.path.join(mongo_prefix, "lib")]
else:
    common_compile_args = ["-std=c++17"]
    common_link_args = ["-lmongocxx", "-lbsoncxx", "-lpthread"]
    common_include_dirs = [
        "/usr/local/include/mongocxx/v_noabi",
        "/usr/local/include/bsoncxx/v_noabi",
        "./parallel_hashmap"
    ]

cython_dirs = "cython"
shared_cpp_sources = ["cpp/MongoManager.cpp", "cpp/Trie.cpp", "cpp/TrieNode.cpp"]

ext_modules = [
    Extension(
        name="Route",
        sources=[f"{cython_dirs}/Route.pyx"],
        extra_compile_args=common_compile_args,
        language="c++",
    ),
    Extension(
        name="RouteTable",
        sources=[f"{cython_dirs}/RouteTable.pyx"] + shared_cpp_sources,
        include_dirs=common_include_dirs,
        extra_compile_args=common_compile_args,
        extra_link_args=common_link_args,
        libraries=common_libraries,
        library_dirs=common_library_dirs,
        language="c++",
    ),
    Extension(
        name="Extension",
        sources=[f"{cython_dirs}/Extension.pyx"],
        extra_compile_args=common_compile_args,
        language="c++",
    ),
    Extension(
        name="Message",
        sources=[f"{cython_dirs}/Message.pyx"],
        extra_compile_args=common_compile_args,
        language="c++",
    ),
    Extension(
        name="AS",
        sources=[f"{cython_dirs}/AS.pyx"] + shared_cpp_sources,
        include_dirs=common_include_dirs,
        extra_compile_args=common_compile_args,
        extra_link_args=common_link_args,
        libraries=common_libraries,
        library_dirs=common_library_dirs,
        language="c++",
    ),
    Extension(
        name="Topology",
        sources=[f"{cython_dirs}/Topology.pyx"] + shared_cpp_sources,
        include_dirs=common_include_dirs,
        extra_compile_args=common_compile_args,
        extra_link_args=common_link_args,
        libraries=common_libraries,
        library_dirs=common_library_dirs,
        language="c++",
    ),
    Extension(
        name="Processor",
        sources=[f"{cython_dirs}/Processor.pyx"] + shared_cpp_sources,
        include_dirs=common_include_dirs,
        extra_compile_args=common_compile_args,
        extra_link_args=common_link_args,
        libraries=common_libraries,
        library_dirs=common_library_dirs,
        language="c++",
    ),
    Extension(
        name="Scheduler",
        sources=[f"{cython_dirs}/Scheduler.pyx"] + shared_cpp_sources,
        include_dirs=common_include_dirs,
        extra_compile_args=common_compile_args,
        extra_link_args=common_link_args,
        libraries=common_libraries,
        library_dirs=common_library_dirs,
        language="c++",
    ),
]

setup(
    ext_modules=cythonize(
        ext_modules,
    ),
    cmdclass={"build_ext": build_ext},
)
