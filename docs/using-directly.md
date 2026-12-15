# Direct Use

## Obtaining Distributions

Prebuilt distributions are published as releases on GitHub at
<https://github.com/astral-sh/python-build-standalone/releases>.
Simply go to that page and find the latest release along with
its release notes.

Machines can find the latest release by querying the GitHub releases
API. Alternatively, a JSON file publishing metadata about the latest
release can be fetched from
<https://raw.githubusercontent.com/astral-sh/python-build-standalone/latest-release/latest-release.json>.
The JSON format is simple and hopefully self-descriptive.

Published distributions vary by their:

- Python version
- Target machine architecture
- Build configuration
- Archive flavor

See [Platforms](platforms.md), [Build Configurations](build-configurations.md),
and [Distribution Archives](distributions.md) for the supported targets, build
options, and archive flavors.

## Extracting Distributions

Distributions are provided as Zstandard- or gzip-compressed tarballs.

Modern versions of `tar` support Zstandard and can extract the archive
like any other tarball:

```
$ tar -axvf path/to/distribution.tar.zst
```

(The `-a` argument tells tar to guess the compression format by
the file extension.)

If your `tar` doesn't support `-a` (e.g. the default macOS `tar`),
try:

```
$ tar xvf path/to/distribution.tar.zst
```

If your `tar` cannot decompress zstandard archives, install and use the
`zstd` tool (typically available via a `zstd` or `zstandard` system package)
to decompress the archive first:

```
$ zstd -d path/to/distribution.tar.zst
$ tar -xvf path/to/distribution.tar
```

To extract the distribution with Python (3.14+), use the following code.

```python
import tarfile

with tarfile.open("path/to/distribution.tar.zst", "r:zst") as tf:
    tf.extractall("path/to/output/directory")
```

## Runtime Requirements

### Linux

The Linux binaries have few shared library dependencies and can run on
most Linux systems.

Distributions linked against glibc may reference the following shared
libraries:

- linux-vdso.so.1
- libpthread.so.0
- libdl.so.2 (required by the `ctypes` extension)
- libutil.so.1
- librt.so.1
- libm.so.6
- libc.so.6
- libgcc_s.so.1 (depending on the Python version and architecture)
- ld-linux-x86-64.so.2

On Python 3.12 and earlier, the deprecated `crypt` module additionally
requires `libcrypt.so.1`.

The minimum glibc version required for most targets is 2.17. This should make
binaries compatible with the following Linux distributions:

- Fedora 21+
- RHEL/CentOS 7+
- openSUSE 13.2+
- Debian 8+ (Jessie)
- Ubuntu 14.04+

For the `riscv64-unknown-linux-gnu` target, the minimum glibc version is
2.28.

Distributions linked against musl do not depend on glibc. By default, musl
distributions are dynamically linked and require musl to be installed on the
host. Fully static distributions use the `+static` build option and have
no shared library dependencies, but cannot load dynamically linked Python
extension modules.

### Windows

Windows distributions model the requirements of the official Python
distributions:

- CPython 3.14 and newer: Windows 10 or newer.
- CPython 3.13 and earlier: Windows 8.1 or newer.

Windows Server support follows the corresponding CPython release's
upstream platform policy.

## References to Build-Time Paths

The built Python distribution captures some absolute paths and other
build-time configuration in a handful of files.

- In a `_sysconfigdata_*.py` file in the standard library, for example,
  `lib/python3.10/_sysconfigdata__linux_x86_64-linux-gnu.py`.
- In a `Makefile` under a `config-*` directory in the standard library, for
  example, `lib/python3.10/config-3.10-x86_64-linux-gnu/Makefile`.
- In the python-build-standalone metadata file `PYTHON.json` (mostly
  reflected values from `_sysconfigdata_*.py`).

Each of these serves a different use case. Together, they capture aspects
of how Python was built.
The most common use of these values is to facilitate compiling or linking
other software against this Python build. For example, the `_sysconfigdata*`
module is loaded by the [sysconfig](https://docs.python.org/3/library/sysconfig.html)
module. Packaging tools like `setuptools` and `pip` use `sysconfig` to
determine how to invoke a compiler when building C extensions from source.

When installed by [uv](https://docs.astral.sh/uv/), these absolute
paths are fixed up to point to the actual location on your system where
the distribution was installed, so **this generally does not affect uv
users**. The third-party tool [sysconfigpatcher](https://github.com/bluss/sysconfigpatcher)
also does this and may be helpful when installing distributions manually.

In particular, you may see references to build-time paths on the
build infrastructure, such as `/build` and `/install` on Linux, a
particular SDK in `/Applications/Xcode.app` on macOS, and temporary
directories on Windows.

Also, Python reports the compiler and flags in use, just in case it is
needed to make binary-compatible extensions. On Linux, for instance, we
use our own builds of Clang and potentially some flags (warnings,
optimizations, locations of the build environment) that do not work or
apply in other environments. We try to configure Python to remove
unneeded flags and absolute paths to files in the build environment.
Python's `sysconfig` system requires listing a compiler, so we leave it set
to `clang` without the absolute
path, but you should be able to use another compiler like `gcc` to
compile extensions, too.

If there is a build-time normalization that you think should be performed to
make distributions more portable, please file a GitHub issue.

## Extra Python Software

Python installations include some additional software:

- [pip](https://pypi.org/project/pip/)
- [setuptools](https://pypi.org/project/setuptools/) (for Python 3.11 and older)

The pre-installed software helps users install packages without first
bootstrapping a packaging tool through an insecure installation technique
such as `curl | sh`.

## Licensing

Python and its various dependencies are governed by varied software use
licenses. This impacts the rights and requirements of downstream consumers.

Most licenses are fairly permissive. Notable exceptions are GDBM and
readline, which are both licensed under GPL Version 3.

We build CPython against libedit - as opposed to readline - to avoid this
GPL dependency. This requires patches on CPython < 3.10. Distribution releases
before 2023 may link against readline and are therefore subject to the GPL.

We globally disable the `_gdbm` extension module to avoid linking against
GDBM and introducing a GPL dependency. Distribution releases before 2023 may
link against GDBM and be subject to the GPL.

**It is important to understand the licensing requirements when integrating
the output of this project into derived works.** To help with this, the
JSON document describing the Python distribution contains licensing metadata
and the archive contains copies of license texts.

## Reconsuming Build Artifacts

Produced Python distributions contain object files and libraries for the
built Python and its dependencies. It is possible for downstream consumers
to take these build artifacts and link them into a new binary.

Reconsuming the build artifacts this way can be a bit fragile due to
incompatibilities between the host that generated them and the target that
is consuming them.

For optimal compatibility, use the same toolchain for all operations.

This is often harder than it sounds. For example, if these build artifacts
were to be combined into a Rust binary, the version of LLVM that the Rust
compiler itself was built against can matter. As a concrete example, the
Rust 1.31 compiler will produce LLVM intrinsics that vary from intrinsics
that would be produced with LLVM/Clang 7. At linking time, you would get
errors like the following:

```
Intrinsic has incorrect argument type!
void (i8*, i8, i64, i1)* @llvm.memset.p0i8.i64
```

The distributions that contain object files are useful for
embedding Python in a larger binary. See the
[PyOxidizer](https://github.com/indygreg/PyOxidizer) sister project
for such a downstream repackager.

Some users of these distributions might be better served by the
[PyOxy](https://pyoxidizer.readthedocs.io/en/latest/pyoxy.html)
sister project. PyOxy takes these Python distributions and adds Rust code
to enhance the functionality of the Python interpreter. The official
PyOxy release binaries are single-file executables providing
a full-featured Python interpreter.
