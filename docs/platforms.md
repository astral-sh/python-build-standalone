# Platforms

The target machine architecture defines the CPU type and operating
system the distribution runs on. We use LLVM target triples.
Distributions are produced for the following target triples:

`aarch64-apple-darwin`

: macOS ARM CPUs, i.e., Apple Silicon.

`x86_64-apple-darwin`

: macOS Intel CPUs.

`x86_64-pc-windows-msvc`

: Windows 64-bit Intel/AMD CPUs.

`i686-pc-windows-msvc`

: Windows 32-bit Intel/AMD CPUs.

`aarch64-pc-windows-msvc`

: Windows 64-bit ARM CPUs. Available for CPython 3.11 and newer.

`x86_64-unknown-linux-gnu`

: Linux 64-bit Intel/AMD CPUs linking against GNU libc.

`x86_64-unknown-linux-musl`

: Linux 64-bit Intel/AMD CPUs linking against musl libc.

    Distributions are provided that dynamically link musl or are fully static
    (`+static`). Dynamically linked distributions require musl to be installed
    on the host. Fully static distributions have no shared library dependencies,
    but cannot load Python `.so` extensions.

`aarch64-unknown-linux-*`

: Similar to above except targeting Linux on ARM64 CPUs. Distributions
    are provided for GNU libc, musl, and static musl.

    For example, this target supports AWS Graviton EC2 instances. Many
    Linux ARM devices are also `aarch64`.

`x86_64_v2-*`

: Targets 64-bit Intel/AMD CPUs approximately newer than
    [Nehalem](<https://en.wikipedia.org/wiki/Nehalem_(microarchitecture)>)
    (released in 2008).

    Binaries will have SSE3, SSE4, and other CPU instructions added after the
    initial x86-64 CPUs launched in 2003.

    Binaries will crash if you attempt to run them on an older CPU not
    supporting the newer instructions.

`x86_64_v3-*`

: Targets 64-bit Intel/AMD CPUs approximately newer than
    [Haswell](<https://en.wikipedia.org/wiki/Haswell_(microarchitecture)>)
    (released in 2013) and
    [Excavator](<https://en.wikipedia.org/wiki/Excavator_(microarchitecture)>)
    (released in 2015).

    Binaries will have AVX, AVX2, MOVBE and other newer CPU instructions.

    Binaries will crash if you attempt to run them on an older CPU not
    supporting the newer instructions.

    Most x86-64 CPUs manufactured after 2013 (Intel) or 2015 (AMD) support
    this microarchitecture level. An exception is Intel Atom P processors,
    which Intel released in 2020 but did not include AVX.

`x86_64_v4-*`

: Targets 64-bit Intel/AMD CPUs with some AVX-512 instructions.

    Requires Intel CPUs manufactured after about 2017. Many Intel CPUs
    lack AVX-512.

The `x86_64_v2`, `x86_64_v3`, and `x86_64_v4` binaries usually crash
on startup when run on an incompatible CPU. We don't recommend running the
`x86_64_v4` builds in production because they likely don't yield a reliable
performance benefit. Unless you are executing these binaries on a CPU older
than about 2008 or 2013, we recommend running the `x86_64_v2` or `x86_64_v3`
binaries, as these should be slightly faster since they take advantage
of more modern CPU instructions which are more efficient. But if you want
maximum portability, stick with the baseline `x86_64` builds.

`armv7-unknown-linux-gnueabi`

: Linux 32-bit ARM CPUs without hardware floating-point instructions,
    linking against GNU libc.

    This is an uncommon platform. In most cases, the hardware floating-point
    target should be used. These distributions can be used on Debian's
    `armel` port.

`armv7-unknown-linux-gnueabihf`

: Linux 32-bit ARM CPUs with hardware floating-point instructions,
    linking against GNU libc.

    This is a common 32-bit ARM platform. Raspberry Pi model 2 and later
    can use these distributions on many 32-bit Linux distributions.

`ppc64le-unknown-linux-gnu`

: Linux 64-bit POWER8+ CPUs linking against GNU libc.

`riscv64-unknown-linux-gnu`

: Linux 64-bit RISC-V CPUs linking against GNU libc.

`s390x-unknown-linux-gnu`

: Linux 64-bit IBM Z (s390x) CPUs linking against GNU libc.

We recommend using the `*-unknown-linux-gnu` builds on Linux, since they
are able to load compiled Python extensions. The non-static
`*-unknown-linux-musl` builds should be used on musl-based Linux
distributions like Alpine Linux. If you don't need to load compiled
extensions not provided by the standard library, or you are willing to
compile and link third-party extensions into a custom binary, the static
`*-unknown-linux-musl` builds should work just fine.
