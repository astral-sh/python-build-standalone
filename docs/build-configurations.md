# Build Configurations

The build configuration denotes how Python and its dependencies were built.
Common configurations include:

`pgo+lto`

: Profile-guided optimization and link-time optimization. **These should be
    the fastest distributions because they have the most build-time
    optimizations.**

`pgo`

: Profile-guided optimization.

    Starting with CPython 3.12, BOLT is also applied alongside traditional
    PGO on platforms supporting BOLT. (Currently Linux x86-64 only.)

`lto`

: Link-time optimization.

`noopt`

: A regular optimized build without PGO or LTO.

`debug`

: A debug build. No optimizations.

    On Windows, a debug build links against the debug C runtime
    (`ucrtbased.dll` and `vcruntime*d.dll`). That runtime ships with Visual
    Studio and is not redistributable, so a Windows debug distribution only
    runs on a machine with Visual Studio installed.

`freethreaded`

: A free-threaded build, available for CPython 3.13 and newer. This
    option is combined with an optimization option, such as
    `freethreaded+pgo+lto` or `freethreaded+lto`.

`static`

: A fully static musl build. Has no shared library dependencies and
    cannot load dynamically linked Python extensions.
