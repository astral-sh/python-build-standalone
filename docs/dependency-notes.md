# Dependency Notes

## DBM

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

## readline / libedit / ncurses

Python has the option of building its `readline` extension against
either `libreadline` or `libedit`. `libreadline` is licensed under
GNU GPL Version 3, and `libedit` has a more permissive license.

`libedit` and `libreadline` link against a curses library, most likely
`ncurses`. The `ncurses` library uses a terminal database. Terminal databases
can be difficult to distribute because users often want software to respect
their own databases. For that to work, `ncurses` needs to be compiled to
respect the user's environment.

On macOS, we use the system `libedit` and `libncurses`, which are
typically provided in `/usr/lib`.

On Linux, we build `libedit` and `ncurses` from source and statically
link against their respective libraries. Project releases before 2023 linked
against `readline` on Linux.

## gettext / locale Module

The `locale` Python module exposes some functionality from the `gettext`
software (specifically `libintl`). (Technically, this functionality is exposed
from the `_locale` C extension module and `locale` re-exports symbols.)

`gettext` is licensed under GPL version 3 or later. Statically linking it
into the Python distribution via the `_locale` module can have licensing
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

## libnsl / nis Module

The `nis` Python extension module has a dependency on `libnsl`.

`libnsl` has historically been in base Linux distribution installations.
But it is being phased away, with it being an optional install in modern
versions of Fedora and RHEL.

Because the `nis` extension is perceived to be likely unused functionality,
we've decided to not build it instead of adding complexity to deal with
the `libnsl` dependency. See further discussion in
<https://github.com/astral-sh/python-build-standalone/issues/51>.

The `nis` module was deprecated in Python 3.11 and removed in 3.13.
