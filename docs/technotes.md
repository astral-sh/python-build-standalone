<a id="technotes"></a>

# Technical Notes

## How It Works

The `build.py` scripts first bootstrap an environment for building Python.
Linux builds use Docker images based on deterministic Debian 13 (Trixie)
snapshots. Build tools and host programs run against the libraries in these
images.

For most Linux targets, CPython and its dependencies are built with a prebuilt
LLVM toolchain against a target sysroot. The sysroot provides glibc and headers
from an older Debian release, allowing the resulting distributions to run on
Linux systems with older glibc versions. The sysroot depends on the target
architecture.

- x86-64 targets use a Debian Jessie sysroot.
- aarch64 targets and most other cross-compiled targets use Debian Stretch
  sysroots.
- riscv64 uses a Debian Buster sysroot.

These sysroots keep the target libraries and headers independent of the
Debian 13 build environment. Musl targets use their own target libc instead.

The selected toolchain is used to build Python's dependencies (OpenSSL,
ncurses, libedit, SQLite, etc.). Finally, Python itself is built.

On Linux and macOS, the default build installs most standard-library extension
modules as shared libraries in `lib-dynload`. CPython keeps its bootstrap
modules built in. Fully static builds link all enabled modules into the
interpreter.

Shared extensions can still link their dependencies statically. For example,
`_sqlite3` includes SQLite and can load without a system `libsqlite3`.

On dynamically linked Linux builds, `_dbm` includes Berkeley DB. Users can
remove the extension if they wish to avoid the Berkeley DB license (see the
DBM section below). On macOS, `_dbm` uses the system NDBM implementation.
On both platforms, `_tkinter` links dynamically to Tcl and Tk in builds that
support shared extensions.

From the built Python, we produce an archive containing the raw Python
distribution (as if you had run `make install`) as well as other files
useful for downstream consumers.

## Setup.local Hackery

Starting with Python 3.12, C extension modules are configured and built
using `configure`, `Modules/Setup.stdlib`, and `Makefile`. A
generated `Modules/Setup.local` file disables selected modules and
overrides whether others are linked statically or built as shared
libraries.

Prior to 3.12, many extensions were configured and built using `setup.py`
scripts. These scripts do not provide much flexibility and rely on default
behaviors in `distutils`, as well as other inline code in `setup.py`.
This default behavior is often undesirable for our desired outcome of
producing a standalone Python distribution.

Because of this, when building Python prior to 3.12, a custom `Setup.local`
file is generated that builds all C extensions in a specific manner.
The undesirable behavior of `setup.py` is bypassed and the Python C
extensions are compiled just the way we want.

## Dependency Notes

### DBM

Python has the option of building its `_dbm` extension against NDBM,
GDBM, and Berkeley DB. GDBM and its NDBM compatibility libraries are
licensed under GNU GPL Version 3. Modern versions of Berkeley DB are
licensed under GNU AGPL v3. Versions 6.0.19 and older are licensed under
the more permissive Sleepycat License.

On Linux, we build the `_dbm` extension against Berkeley DB 6.0.19. On
macOS, `_dbm` uses the NDBM implementation provided by the system
`libSystem` library instead.

We explicitly disable the `_gdbm` extension on all targets to avoid
the GPL dependency.

### readline / libedit / ncurses

Python has the option of building its `readline` extension against
either `libreadline` or `libedit`. `libreadline` is licensed under
GNU GPL Version 3, and `libedit` has a more permissive license.

`libedit`/`libreadline` link against a curses library, most likely
`ncurses`. And `ncurses` has tie-ins with a terminal database. This
is a thorny situation, as terminal databases can be difficult to
distribute because end-users often want software to respect their
terminal databases. But for that to work, `ncurses` needs to be compiled
in a way that respects the user's environment.

On macOS, we use the system `libedit` and `libncurses`, which are
typically provided in `/usr/lib`.

On Linux, we build `libedit` and `ncurses` from source and statically
link against their respective libraries. Project releases before 2023 linked
against `readline` on Linux.

### gettext / locale Module

The `locale` Python module exposes some functionality from the `gettext`
software (specifically `libintl`). (Technically, this functionality is exposed
from the `_locale` C extension module and `locale` re-exports symbols.)

`gettext` is GPL version 3 or later licensed. And having it statically linked
in the Python distribution via the `_locale` module can have licensing
implications.

Python's configure script probes for the ability to compile/link with
`-lintl`. If it works, Python is linked against `libintl`. If it doesn't,
`libintl` is omitted. (Search `configure` for `ac_cv_lib_intl_textdomain`
and `-lintl` references.)

With the container-based build environment on Linux, the presence of `gettext`
and `libintl` is deterministic. However, on macOS where there is no
sandboxing of the build environment, Python's configure script can find and
use a `gettext`/`libintl` installed outside the system default (e.g. via
Homebrew or MacPorts). This can result in the built Python referencing a shared
library not reliably present on every macOS machine. So our build system
disables the configure check.

This means that the `gettext`/`libintl` features in the Python distribution
are not available.

### libnsl / nis Module

The `nis` Python extension module has a dependency on `libnsl`.

`libnsl` has historically been in base Linux distribution installations.
But it is being phased away, with it being an optional install in modern
versions of Fedora and RHEL.

Because the `nis` extension is perceived to be likely unused functionality,
we've decided to not build it instead of adding complexity to deal with
the `libnsl` dependency. See further discussion in
<https://github.com/astral-sh/python-build-standalone/issues/51>.

The `nis` module was deprecated in Python 3.11 and removed in 3.13.

## Upgrading CPython

This section documents some of the work that needs to be performed
when upgrading CPython major versions.

### Review Release Notes

CPython's release notes often have a section on build system changes, such as
<https://docs.python.org/3/whatsnew/3.13.html#build-changes>.
Review these sections when upgrading.

### `Modules/Setup`

The `Modules/Setup` file defines the default extension build settings.

We need to audit it for differences such as added/removed extensions,
changes to compile settings, etc just in case we have special code
handling an extension defined in this file.

See code in `cpython.py` dealing with this file.
