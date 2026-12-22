<a id="distributions"></a>

# Distribution Archives

This project produces tarball archives containing Python distributions.

## Full Archive

The canonical output of this project's build system is a `.tar.zst`
(Zstandard-compressed tarball).

All files within the tar are prefixed with `python/`.

Within the `python/` directory are the following well-known paths:

PYTHON.json

: Machine-readable file describing this Python distribution.

    See the `PYTHON.json File` section for the format of this file.

By convention, the `build/` directory contains artifacts from building
this distribution (object files, libraries, etc.) and the `install/` directory
contains a working, self-contained Python installation of this distribution.
The `PYTHON.json` file should be read to determine where specific entities
are located within the archive.

### PYTHON.json File

See the [PYTHON.json File](python-json.md) reference for the metadata format.

<span id="build_info-data"></span>
See [build_info Data](python-json.md#build_info-data) for build artifact metadata.

## Archive Flavors

The archive flavor denotes the content in the archive. See
[Full Archive](#full-archive) and [Install Only Archive](#install-only-archive) for more.

Casual users will likely want to use the `install_only` archive, as most
users do not need the build artifacts present in the `full` archive.
The `install_only` archive does not include the optimization options in
its filename. For each Python version, target, and threading variant,
it uses the fastest available build configuration.

An `install_only_stripped` archive is also available. This archive is
equivalent to `install_only`, but without debug symbols, which results
in a smaller download and on-disk footprint. For CPython 3.13 and newer,
free-threaded archives are identified by `freethreaded` in the filename.

Fully static musl builds are only available as `full` archives with
`+static` in their build options. The `install_only` and
`install_only_stripped` musl archives use dynamically linked builds.

## Install Only Archive

At release time, this project produces tar files containing just the
Python installation, without the `PYTHON.json` or build files from
the full `.tar.zst` archives. These are referred to as *install only*
archives.

An *install only* archive is created by taking a `.tar.zst` and
rewriting `python/install/*` to `python/*`. Only files under
`python/install/*` are carried forward to the *install only* archive.

For each Python version, target, and threading variant, the fastest
available build is selected for the *install only* archive. Builds are
generally preferred in the following order: `pgo+lto`, `pgo`,
`lto`, `noopt`.

An *install only stripped* archive is also available. This archive is
equivalent to *install only*, but without debug symbols, which results in a
smaller download and on-disk footprint.

For CPython 3.13 and newer, *install only* and *install only stripped*
archives are created separately for the GIL-enabled and free-threaded
variants. Free-threaded archives include `freethreaded` in the filename.

For musl targets, *install only* archives use dynamically linked builds.
Fully static musl builds are only available as *full* archives with
`+static` in their build options.

For maximum compatibility, *install only* and *install only stripped*
archives use gzip compression.
