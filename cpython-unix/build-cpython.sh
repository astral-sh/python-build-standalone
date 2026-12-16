#!/usr/bin/env bash
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

set -ex

export ROOT=$(pwd)

export PATH=${TOOLS_PATH}/${TOOLCHAIN}/bin:${TOOLS_PATH}/host/bin:${TOOLS_PATH}/deps/bin:$PATH

# Ensure that `pkg-config` (run by CPython's configure script) can find our dependencies
export PKG_CONFIG_PATH=${TOOLS_PATH}/deps/share/pkgconfig:${TOOLS_PATH}/deps/lib/pkgconfig

# Ensure that `pkg-config` invocations include the static libraries
export PKG_CONFIG="pkg-config --static"

# Dependency pkg-config files use /tools/deps as their prefix. macOS builds
# extract dependencies into a temporary directory, so have pkgconf relocate
# their prefix based on the location of each .pc file.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    export PKG_CONFIG="${PKG_CONFIG} --define-prefix"

    if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
        # On macOS, CPython prefers the system libffi and provides no way to
        # select a non-system version. Disable its system-library probe so
        # _ctypes uses the bundled libffi instead.
        # https://github.com/python/cpython/issues/155813
        export ac_cv_lib_ffi_ffi_call=no
    fi
fi

# Do not resolve target dependencies from the build host's pkg-config paths.
if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
    export PKG_CONFIG_LIBDIR="${PKG_CONFIG_PATH}"
fi

# configure somehow has problems locating llvm-profdata even though it is in
# PATH. The macro it is using allows us to specify its path via an
# environment variable.
export LLVM_PROFDATA=${TOOLS_PATH}/${TOOLCHAIN}/bin/llvm-profdata

# autoconf has some paths hardcoded into scripts. These paths just work in
# the containerized build environment. But from macOS the paths are wrong.
# Explicitly point to the proper path via environment variable overrides.
export AUTOCONF=${TOOLS_PATH}/host/bin/autoconf
export AUTOHEADER=${TOOLS_PATH}/host/bin/autoheader
export AUTOM4TE=${TOOLS_PATH}/host/bin/autom4te
export autom4te_perllibdir=${TOOLS_PATH}/host/share/autoconf
export AC_MACRODIR=${TOOLS_PATH}/host/share/autoconf
export M4=${TOOLS_PATH}/host/bin/m4
export trailer_m4=${TOOLS_PATH}/host/share/autoconf/autoconf/trailer.m4

# The share/autoconf/autom4te.cfg file also hard-codes some paths. Rewrite
# those to the real tools path.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    sed_args=(-i '' -e)
else
    sed_args=(-i)
fi

sed "${sed_args[@]}" "s|/tools/host|${TOOLS_PATH}/host|g" "${TOOLS_PATH}/host/share/autoconf/autom4te.cfg"

# Prefer static linking for dependencies without bundled shared libraries.
# OpenSSL and the other explicitly bundled shared libraries remain available.
find "${TOOLS_PATH}/deps" -name '*.so*' -a \! \( -name 'libtcl*.so*' -or -name 'libtk*.so*' -or -name 'libncursesw.so*' -or -name 'libssl.so*' -or -name 'libcrypto.so*' \) -exec rm {} \;

if [ -n "${CPYTHON_STATIC}" ]; then
    # Fully static interpreters must link the OpenSSL archives.
    find "${TOOLS_PATH}/deps/lib" \( -name 'libssl.so*' -o -name 'libcrypto.so*' \) -exec rm {} \;
else
    # Shared builds use the OpenSSL libraries exclusively.
    rm "${TOOLS_PATH}/deps/lib/libssl.a" "${TOOLS_PATH}/deps/lib/libcrypto.a"
fi

tar -xf "Python-${PYTHON_VERSION}.tar.xz"

PIP_WHEEL="${ROOT}/pip-${PIP_VERSION}-py3-none-any.whl"
SETUPTOOLS_WHEEL="${ROOT}/setuptools-${SETUPTOOLS_VERSION}-py3-none-any.whl"

# Put critical config files in logs to aid debugging.
for f in Setup.local Makefile.extra stdlib-test-annotations.json; do
  echo "BEGIN $f"
  cat $f
  echo "END $f"
done

mv Setup.local "Python-${PYTHON_VERSION}/Modules/Setup.local"

pushd "Python-${PYTHON_VERSION}"

# Keep ensurepip's bundled pip in sync with the pip installed below.
rm Lib/ensurepip/_bundled/pip-*.whl
cp "${PIP_WHEEL}" Lib/ensurepip/_bundled/
sed "${sed_args[@]}" "s/^_PIP_VERSION = .*/_PIP_VERSION = \"${PIP_VERSION}\"/" Lib/ensurepip/__init__.py

# configure doesn't support cross-compiling on Apple. Teach it.
if [[ "${PYBUILD_PLATFORM}" = macos* && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_13}" ]]; then
    if [ "${PYTHON_MAJMIN_VERSION}" = "3.12" ]; then
        patch -p1 -i "${ROOT}/patch-apple-cross-3.12.patch"
    elif [ "${PYTHON_MAJMIN_VERSION}" = "3.13" ]; then
        patch -p1 -i "${ROOT}/patch-apple-cross-3.13.patch"
    else
        patch -p1 -i "${ROOT}/patch-apple-cross.patch"
    fi
fi

# configure doesn't support cross-compiling on LoongArch. Teach it.
if [ "${PYBUILD_PLATFORM}" != "macos" ]; then
    case "${PYTHON_MAJMIN_VERSION}" in
        3.11)
            patch -p1 -i "${ROOT}/patch-configure-add-loongarch-triplet.patch"
            ;;
    esac
fi

# disable readelf check when cross-compiling on older Python versions
if [ -n "${CROSS_COMPILING}" ]; then
    if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_11}" ]; then
        patch -p1 -i "${ROOT}/patch-cross-readelf.patch"
    fi
fi

# Inject -Bsymbolic* on shared library to force direct symbol resolution
# and potentially unlock more compiler+linker optimizations.
#
# Patch is safe on all arches but runs into context conflict on macOS.
# It isn't needed for macOS. So workaround by not applying there.
if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
    if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_11}" ]; then
      patch -p1 -i "${ROOT}/patch-configure-linker-symbolic.patch"
    else
      patch -p1 -i "${ROOT}/patch-configure-linker-symbolic-3.10.patch"
    fi
fi

# LIBTOOL_CRUFT is unused and breaks cross-compiling on macOS. Nuke it.
# Submitted upstream at https://github.com/python/cpython/pull/101048.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_11}" ]; then
    patch -p1 -i "${ROOT}/patch-configure-remove-libtool-cruft.patch"
fi

# Configure nerfs RUNSHARED when cross-compiling, which prevents PGO from running when
# we can in fact run the target binaries (e.g. x86_64 host and i686 target). Undo that.
# TODO this may not be needed after removing support for i686 builds. But it
# may still be useful since CPython's definition of cross-compiling has historically
# been very liberal and kicks in when it arguably shouldn't.
# Merged upstream in Python 3.15, https://github.com/python/cpython/pull/141958
if [[ -n "${CROSS_COMPILING}" && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_14}" ]]; then
    if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" ]; then
        patch -p1 -i "${ROOT}/patch-dont-clear-runshared-14.patch"
    elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]; then
        patch -p1 -i "${ROOT}/patch-dont-clear-runshared-13.patch"
    else
        patch -p1 -i "${ROOT}/patch-dont-clear-runshared.patch"
    fi
fi

# CPython <=3.12 fails to detect musl in our environment due to an autoconf bug.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-cpython-configure-target-triple-musl-3.12.patch"
fi

# CPython selects the external freezing rules only when cross-compiling.
# We always pass --with-build-python. Select those rules whenever the option
# is set so native builds also use the host Python to freeze modules and
# skip building _freeze_module and _bootstrap_python for that step.
patch -p1 -i "${ROOT}/patch-always-build-python-for-freeze.patch"

# Keep target extensions off the build interpreter's import path when host
# and target share a SOABI (e.g. arm64 and x86_64 on macOS).
# Backport https://github.com/python/cpython/pull/116294 (Python 3.13.1+).
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-isolate-build-sysconfigdata.patch"
fi

# Add a make target to write the PYTHON_FOR_BUILD variable so we can
# invoke the host Python on our own.
if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-write-python-for-build-3.12.patch"
else
    patch -p1 -i "${ROOT}/patch-write-python-for-build.patch"
fi

# The default build rule for the macOS dylib doesn't pick up libraries
# from modules / makesetup. So patch it accordingly.
# Included upstream in Python 3.14+
if [ "${PYTHON_MAJMIN_VERSION}" = "3.13" ]; then
    patch -p1 -i "${ROOT}/patch-macos-link-extension-modules-13.patch"
elif [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-macos-link-extension-modules.patch"
fi

# The macOS code for sniffing for _dyld_shared_cache_contains_path falls back on a
# possibly inappropriate code path if a configure time check fails. This is not
# appropriate for certain cross-compiling scenarios. See discussion at
# https://bugs.python.org/issue44689.
patch -p1 -i "${ROOT}/patch-ctypes-callproc.patch"

# On Windows, CPython looks for the Tcl/Tk libraries relative to the base prefix,
# which we want. But on Unix, it doesn't. This patch applies similar behavior on Unix,
# thereby ensuring that the Tcl/Tk libraries are found in the correct location.
if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_16}" ]; then
    patch -p1 -i "${ROOT}/patch-tkinter-3.16.patch"
elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" ]; then
    patch -p1 -i "${ROOT}/patch-tkinter-3.14.patch"
elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]; then
    patch -p1 -i "${ROOT}/patch-tkinter-3.13.patch"
elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-tkinter-3.12.patch"
else
    patch -p1 -i "${ROOT}/patch-tkinter-3.11.patch"
fi

# Code that runs at ctypes module import time does not work with
# non-dynamic binaries. Patch Python to work around this.
# See https://bugs.python.org/issue37060.
# Merged upstream in 3.13+
# https://github.com/python/cpython/pull/153890
if [[ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_12}" ]]; then
    patch -p1 -i "${ROOT}/patch-ctypes-static-binary.patch"
fi

# CPython 3.11 does not configure every standard-library extension, so disable
# its incomplete generated rules and supply all rules through Setup.local.
# CPython 3.12+ uses Setup.stdlib with a small Setup.local for per-module
# link-type overrides.
if [ "${PYTHON_MAJMIN_VERSION}" = "3.11" ]; then
    patch -p1 -i "${ROOT}/patch-configure-disable-stdlib-mod.patch"

    # This hack also prevents the conditional definition of the pwd module in
    # Setup.bootstrap.in from working. So we remove that conditional.
    patch -p1 -i "${ROOT}/patch-pwd-remove-conditional.patch"
fi

# The optimization make targets are both phony and non-phony. This leads
# to PGO targets getting reevaluated after a build when you use multiple
# make invocations. e.g. `make install` like we do below. Fix that.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_11}" ]; then
    patch -p1 -i "${ROOT}/patch-pgo-make-targets.patch"
fi

# Print PGO statistics and use a pool of profile data files to prevent data loss.
# CPython 3.16 already prints the statistics.
if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_16}" ]; then
    patch -p1 -i "${ROOT}/patch-pgo-file-pool-3.16.patch"
elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-pgo-print-statistics.patch"
    patch -p1 -i "${ROOT}/patch-pgo-file-pool.patch"
else
    patch -p1 -i "${ROOT}/patch-pgo-print-statistics-3.11.patch"
    patch -p1 -i "${ROOT}/patch-pgo-file-pool-3.11.patch"
fi

# Backport Tcl/Tk 9.0 support from 3.12 to Python 3.11.
if [ "${PYTHON_MAJMIN_VERSION}" = "3.11" ]; then
    # git checkout v3.11.14
    # git cherry-pick 625887e6 27cbeb08 d4680b9e ec139c8f
    # git diff v3.11.14 Modules/_tkinter.c > patch-tkinter-backport-tcl-9-311.patch
    patch -p1 -i "${ROOT}/patch-tkinter-backport-tcl-9-311.patch"
fi

# Tcl 9 is always threaded and no longer exposes tcl_platform(threaded).
# Backport https://github.com/python/cpython/pull/128103 (merged in 3.13+).
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_12}" ]; then
    patch -p1 -i "${ROOT}/patch-tkinter-tcl9-thread-detection.patch"
fi

# BOLT instrumented binaries segfault in some test_embed tests for unknown reasons.
# On 3.12 (minimum BOLT version), the segfault causes the test harness to
# abort and BOLT optimization uses the partial test results. On 3.13, the segfault
# is a fatal error. Fixed in 3.14+, https://github.com/python/cpython/pull/128474
if [ "${PYTHON_MAJMIN_VERSION}" = 3.12 ] || [ "${PYTHON_MAJMIN_VERSION}" = 3.13 ]; then
    patch -p1 -i "${ROOT}/patch-test-embed-prevent-segfault.patch"
fi

# RHEL 8 (supported until 2029) and below, including Fedora 33 and below, do not
# ship an /etc/ssl/cert.pem or a hashed /etc/ssl/cert/ directory. Patch to look at
# /etc/pki/tls/cert.pem instead, if that file exists and /etc/ssl/cert.pem does not.
patch -p1 -i ${ROOT}/patch-cpython-redhat-cert-file.patch

# Cherry-pick an upstream change in Python 3.15 to build _asyncio as
# static and take this into account when finding the AsyncioDebug section.
if [ "${PYTHON_MAJMIN_VERSION}" = 3.14 ]; then
    patch -p1 -i "${ROOT}/patch-python-3.14-asyncio-static.patch"
fi

# Ensure the new build-details.json file reports relocatable paths.
# CPython 3.16+ generates relative paths by default.
if [ "${PYTHON_MAJMIN_VERSION}" = "3.15" ]; then
    patch -p1 -i "${ROOT}/patch-python-relative-build-details-3.15.patch"
elif [ "${PYTHON_MAJMIN_VERSION}" = "3.14" ]; then
    patch -p1 -i "${ROOT}/patch-python-relative-build-details.patch"
fi

# Backport Export _Py_jit_entry symbol via PyAPI_DATA to 3.15
# https://github.com/python/cpython/pull/145840
# See https://github.com/python/cpython/issues/144712.
# This is included in 3.16.
if [ "${PYTHON_MAJMIN_VERSION}" = "3.15" ]; then
    patch -p1 -i "${ROOT}/patch-testinternalcapi-interpreter-extern.patch"
fi

# CPython uses HAVE_GETRANDOM_SYSCALL to decide whether to include
# <sys/syscall.h>, but other APIs independently depend on __NR_* definitions
# from that header. Include it whenever configure finds the header.
# Upstreamed in 3.16+
# https://github.com/python/cpython/pull/155762
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_15}" ]; then
    patch -p1 -i "${ROOT}/patch-posixmodule-sys-syscall-header.patch"
fi

# Older glibc headers do not define SYS_getrandom even when the modern UAPI
# headers provide __NR_getrandom. Use the UAPI syscall number directly so
# CPython can compile os.getrandom without raising the minimum glibc version.
# CPython 3.16 falls back to __NR_getrandom itself.
if [[ -n "${LINUX_UAPI_INCLUDE_ARCH:-}" && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_15}" ]]; then
    if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_15}" ]]; then
        patch -p1 -i "${ROOT}/patch-getrandom-use-nr-3.15.patch"
    elif [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]]; then
        patch -p1 -i "${ROOT}/patch-getrandom-use-nr-3.14.patch"
    else
        patch -p1 -i "${ROOT}/patch-getrandom-use-nr-3.12.patch"
    fi
fi

# glibc only grew copy_file_range() and memfd_create() in 2.27 and CPython
# compiles os.copy_file_range() and os.memfd_create() out when the libc it is
# built against lacks them, which loses them for good in builds targeting an
# older glibc. Call the raw syscalls when the wrappers are missing so both
# functions keep working on any kernel that implements them.
# Backport of https://github.com/python/cpython/pull/155520, included in 3.16.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_15}" ]; then
    patch -p1 -i "${ROOT}/patch-posixmodule-syscall-fallback.patch"
fi

# glibc added statx in glibc 2.28. Fallback to using a raw syscall.
# Backport of https://github.com/python/cpython/pull/159043, included in 3.16+
if [ "${PYTHON_MAJMIN_VERSION}" = "3.15" ]; then
    patch -p1 -i "${ROOT}/patch-statx-syscall-3.15.patch"
fi

# Most bits look at CFLAGS. But setup.py only looks at CPPFLAGS.
# So we need to set both.
CFLAGS="${EXTRA_TARGET_CFLAGS} -fPIC -I${TOOLS_PATH}/deps/include -I${TOOLS_PATH}/deps/include/ncursesw"
LDFLAGS="${EXTRA_TARGET_LDFLAGS} -L${TOOLS_PATH}/deps/lib"

# Python 3.16+ can require half-float helpers with newer libgcc_s symbol versions.
# Request these helpers explicitly so the linker pulls them from libgcc.a.
LDFLAGS_NODIST=""
if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_16}" ]]; then
    case "${TARGET_TRIPLE}" in
        aarch64-unknown-linux-gnu)
            LDFLAGS_NODIST="-Wl,-u,__extendhftf2"
            ;;
        x86_64-unknown-linux-gnu)
            LDFLAGS_NODIST="-Wl,-u,__extendhfsf2 -Wl,-u,__extendhfxf2 -Wl,-u,__truncdfhf2"
            ;;
    esac
fi

if [[ -n "${LINUX_UAPI_INCLUDE_ARCH:-}" ]]; then
    if [[ ! -d "${TOOLS_PATH}/deps/linux-uapi/usr/include/${LINUX_UAPI_INCLUDE_ARCH}" ]]; then
        echo "missing linux-uapi package for ${LINUX_UAPI_INCLUDE_ARCH}"
        exit 1
    fi
    CFLAGS="-isystem ${TOOLS_PATH}/deps/linux-uapi/usr/include/${LINUX_UAPI_INCLUDE_ARCH} -isystem ${TOOLS_PATH}/deps/linux-uapi/usr/include ${CFLAGS}"
fi

# Some target configurations use `-fvisibility=hidden`. Python's configure handles
# symbol visibility properly itself. So let it do its thing.
CFLAGS=${CFLAGS//-fvisibility=hidden/}

# But some symbols from some dependency libraries are still non-hidden for some
# reason. We force the linker to do our bidding.
if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
    LDFLAGS="${LDFLAGS} -Wl,--exclude-libs,ALL"
fi

EXTRA_CONFIGURE_FLAGS=

if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    CFLAGS="${CFLAGS} -I${TOOLS_PATH}/deps/include/uuid"

    # Prevent using symbols not supported by current macOS SDK target.
    CFLAGS="${CFLAGS} -Werror=unguarded-availability-new"
fi

# Always build against libedit instead of the default of readline.
# macOS always uses the system libedit, so no tweaks are needed.
if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
    # Add configure flag for proper configure support for libedit.
    EXTRA_CONFIGURE_FLAGS="${EXTRA_CONFIGURE_FLAGS} --with-readline=editline"
elif [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_16}" ]]; then
    # Recent SDKs expose has_mouse, but macOS 11's libncurses does not.
    EXTRA_CONFIGURE_FLAGS="${EXTRA_CONFIGURE_FLAGS} ac_cv_lib_curses_has_mouse=no"
fi

# On Python 3.14+, enable the tail calling interpreter which is more performant.
# The required preserve_none calling convention is supported on x86-64 and AArch64.
# https://docs.python.org/3.14/using/configure.html#cmdoption-with-tail-call-interp
if [[ "${CC}" = "clang" && -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" &&
    ( "${TARGET_TRIPLE}" == x86_64* || "${TARGET_TRIPLE}" == aarch64-* ) ]]; then
    EXTRA_CONFIGURE_FLAGS="${EXTRA_CONFIGURE_FLAGS} --with-tail-call-interp"
fi

# We're calling install_name_tool -add_rpath on extension modules, which
# eats up 0x20 bytes of space in the Mach-O header, and we need to make
# sure there's still enough room to add a code signature (0x10 bytes) on
# non-arm64 where there's no automatic ad-hoc signature. We are somehow
# on a toolchain that doesn't make sure there's enough space by default
# so give it plenty of space.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    LDFLAGS="${LDFLAGS} -Wl,-headerpad,40"
fi

CPPFLAGS=$CFLAGS

CONFIGURE_FLAGS="
    --build=${BUILD_TRIPLE}
    --host=${TARGET_TRIPLE}
    --prefix=/install
    --with-openssl=${TOOLS_PATH}/deps
    --with-system-expat
    --without-ensurepip
    ${EXTRA_CONFIGURE_FLAGS}"

# CPython 3.16 always uses the system libmpdec.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_15}" ]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-system-libmpdec"
fi

if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
    module_buildtype=shared
    if [ -n "${CPYTHON_STATIC}" ]; then
        module_buildtype=static
    fi
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} MODULE_BUILDTYPE=${module_buildtype} --enable-loadable-sqlite-extensions"
fi

if [[ "${PYTHON_MAJMIN_VERSION}" = "3.12" && "${PYBUILD_PLATFORM}" = macos* ]]; then
    # CPython 3.12 always uses UNIVERSAL on macOS for libmpdec,
    # while the bundled dependency requires CONFIG_64.
    export LIBMPDEC_CFLAGS="-DCONFIG_64=1"
fi

if [[ "${PYTHON_MAJMIN_VERSION}" = "3.12" && "${TARGET_TRIPLE}" == *-linux-* ]]; then
    # The panelw archive needs ncursesw during configure's link probe.
    export PANEL_CFLAGS="-I${TOOLS_PATH}/deps/include/ncursesw"
    export PANEL_LIBS="-lpanelw -lncursesw"
fi

# Build a libpython3.x.so, but statically link the interpreter against
# libpython.
# Merged upstream in Python 3.15, https://github.com/python/cpython/pull/133313
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_14}" ]; then
    if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
        patch -p1 -i "${ROOT}/patch-python-configure-add-enable-static-libpython-for-interpreter.patch"
    else
        patch -p1 -i "${ROOT}/patch-python-configure-add-enable-static-libpython-for-interpreter-${PYTHON_MAJMIN_VERSION}.patch"
    fi
fi
CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --enable-static-libpython-for-interpreter"

if [ "${CC}" = "musl-clang" ]; then
    # In order to build the _blake2 extension module with SSE3+ instructions, we need
    # musl-clang to find headers that provide access to the intrinsics, as they are not
    # provided by musl. These are part of the include files that are part of clang.
    # But musl-clang eliminates them from the default include path. So copy them into
    # place.
    for h in /tools/${TOOLCHAIN}/lib/clang/*/include/*intrin.h /tools/${TOOLCHAIN}/lib/clang/*/include/{__wmmintrin_aes.h,__wmmintrin_pclmul.h,mm_malloc.h,cpuid.h}; do
        filename=$(basename "$h")
        if [ -e "/tools/host/include/${filename}" ]; then
            echo "${filename} already exists; don't need to copy!"
            exit 1
        fi
        cp "$h" /tools/host/include/
    done
fi

# To enable mimalloc (which is hard requirement for free-threaded versions, but preferred in
# general), we need `stdatomic.h` which is not provided by musl. It's a part of the include files
# that are part of clang. But musl-clang eliminates them from the default include path. So copy it
# into place.
if [[ "${CC}" = "musl-clang" && -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]]; then
    for h in /tools/${TOOLCHAIN}/lib/clang/*/include/stdatomic.h; do
        filename=$(basename "$h")
        if [ -e "/tools/host/include/${filename}" ]; then
            echo "${filename} already exists; don't need to copy!"
            exit 1
        fi
        cp "$h" /tools/host/include/
    done
fi


if [ -n "${CPYTHON_STATIC}" ]; then
    CFLAGS="${CFLAGS} -static"
    CPPFLAGS="${CPPFLAGS} -static"
    LDFLAGS="${LDFLAGS} -static"
    PYBUILD_SHARED=0 
else
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --enable-shared"
    PYBUILD_SHARED=1
fi

if [ -n "${CPYTHON_DEBUG}" ]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-pydebug"
fi

# Explicitly enable mimalloc on 3.13+, it's already included by default but with this it'll fail
# if it's missing from the system.
if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-mimalloc"
fi

if [ -n "${CPYTHON_FREETHREADED}" ]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --disable-gil"
fi

if [ -n "${CPYTHON_OPTIMIZED}" ]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --enable-optimizations"
    if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" && -n "${BOLT_CAPABLE}" ]]; then
        CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --enable-bolt"

        # Prevent the perf trampoline end marker from sharing the following
        # function's address; BOLT can otherwise move it with that function.
        if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_16}" ]; then
            patch -p1 -i "${ROOT}/patch-perf-trampoline-bolt.patch" Python/asm_trampoline_x86_64.S
        else
            patch -p1 -i "${ROOT}/patch-perf-trampoline-bolt.patch"
        fi

        # CPython allows overriding the default BOLT flags via configure
        # environment variables. Use our toolchain-specific skip list, add
        # additional optimizations, use safe identical code folding, and omit
        # -use-gnu-stack because it incorrectly removes the PT_GNU_STACK
        # segment.
        # https://github.com/python/cpython/issues/128514
        # https://github.com/python/cpython/pull/134642
        # https://github.com/llvm/llvm-project/issues/174191
        # BOLT's allocation combiner can remove required stack allocations in
        # the HACL hash compressors, leaving frame-pointer-relative accesses
        # below the x86-64 red zone. Match BOLT's `/N` suffix for local symbols.
        # https://github.com/astral-sh/uv/issues/20618
        # The perf trampoline's code is copied at runtime using its start and
        # end markers, so exclude it from BOLT's function optimizations.
        BOLT_COMMON_FLAGS="-update-debug-sections -skip-funcs=_Py_trampoline_func_.*,RC4_options/1,sha256_update/.*,sha512_update/.*,PyBlake2_blake2b_compress/.*,PyBlake2_blake2s_compress/.*,update_block.*"
        BOLT_APPLY_FLAGS="${BOLT_COMMON_FLAGS} \
-reorder-blocks=ext-tsp \
-reorder-functions=cdsort \
-split-functions \
-split-strategy=cdsplit \
-icf=safe \
-inline-all \
-split-eh \
-reorder-functions-use-hot-size \
-peepholes=none \
-jump-tables=aggressive \
-inline-ap \
-indirect-call-promotion=all \
-dyno-stats \
-frame-opt=hot"
    fi

    # Allow users to enable the experimental JIT on 3.13+
    if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]]; then

        # Do not enable on x86-64 macOS because the JIT requires macOS 11+ and we are currently
        # using 10.15 as a minimum version.
        # Do not enable when free-threading, because they're not compatible yet.
        if [[ ! ( "${TARGET_TRIPLE}" == "x86_64-apple-darwin" || -n "${CPYTHON_FREETHREADED}" ) ]]; then
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --enable-experimental-jit=yes-off"
        fi

        # Respect CFLAGS during JIT compilation.
        #
        # Backports https://github.com/python/cpython/pull/134276
        if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_13}" ]]; then
            patch -p1 -i "${ROOT}/patch-jit-cflags-313.patch"
        fi


        if [[ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_13}" ]]; then
            # On 3.13, LLVM 18 is hard-coded into the configure script. Override it to our toolchain
            # version.
            patch -p1 -i "${ROOT}/patch-jit-llvm-version-3.13.patch"
        fi

        if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_14}" ]]; then
            patch -p1 -i "${ROOT}/patch-jit-llvm-version-3.14.patch"
        fi

        # Python 3.15+ supports configuration via `LLVM_VERSION`
        # https://github.com/astral-sh/python-build-standalone/issues/881
    fi
fi

if [ -n "${CPYTHON_LTO}" ]; then
    # Defaults to ThinLTO on Python 3.12+ when available, request full LTO.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-lto=full"
fi

# Python 3.11 introduces a --with-build-python to denote the host Python.
# It is required when cross-compiling. But we always build a host Python
# to avoid complexity with the bootstrap Python binary.
CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-build-python=${TOOLS_PATH}/host/bin/python${PYTHON_MAJMIN_VERSION}"

if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    # Configure may detect libintl from non-system sources, such
    # as Homebrew or MacPorts. So nerf the check to prevent this.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_lib_intl_textdomain=no"

    if [ -n "${CROSS_COMPILING}" ]; then
        # Python's configure doesn't support cross-compiling on macOS. So we need
        # to explicitly set MACHDEP to avoid busted checks. The code for setting
        # MACHDEP also sets ac_sys_system/ac_sys_release, so we have to set
        # those as well.
        if [ "${TARGET_TRIPLE}" = "aarch64-apple-darwin" ]; then
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} MACHDEP=darwin"
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_sys_system=Darwin"
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_sys_release=$(uname -r)"
        elif [ "${TARGET_TRIPLE}" = "x86_64-apple-darwin" ]; then
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} MACHDEP=darwin"
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_sys_system=Darwin"
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_sys_release=$(uname -r)"
        else
            echo "unsupported target triple: ${TARGET_TRIPLE}"
            exit 1
        fi
    fi

    # Python's configure looks exclusively at MACOSX_DEPLOYMENT_TARGET for
    # determining the platform tag. We specify the minimum target via cflags
    # like -mmacosx-version-min but configure doesn't pick up on those. In
    # addition, configure isn't smart enough to look at environment variables
    # for other SDK targets to determine the OS version. So our hack here is
    # to expose MACOSX_DEPLOYMENT_TARGET everywhere so the value percolates
    # into platform tag.
    export MACOSX_DEPLOYMENT_TARGET="${APPLE_MIN_DEPLOYMENT_TARGET}"
fi

# ptsrname_r is only available in SDK 13.4+, but we target a lower version for compatibility.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_func_ptsname_r=no"
fi

# explicit_bzero is only available in glibc 2.25+, but we target a lower version for compatibility.
# it's only needed for the HACL Blake2 implementation in Python 3.14+
if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}"  ]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_func_explicit_bzero=no"
fi

# Define the base PGO profiling task, which we'll extend below with ignores
export PROFILE_TASK='-m test --pgo'

# Run tests in parallel to reduce wall time.
#
# LLVM's PGO instruments compiled code to increment counters to track
# call count. Same story for BOLT in instrumented mode, which we also use.
# This approach is in contrast to sample based profiling where the program is
# sampled periodically to see which code is active. In instrumented mode,
# the wall time execution doesn't matter: a counter will be incremented
# regardless of how fast the code runs.
#
# Use of instrumented mode means that it is safe to profile in parallel
# and there will be no loss in profile quality.
PROFILE_TASK="${PROFILE_TASK} -j ${NUM_CPUS}"

# On 3.14+ `test_strftime_y2k` fails when cross-compiling for `x86_64_v2` and `x86_64_v3` targets on
# Linux, so we ignore it. See https://github.com/python/cpython/issues/128104
if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" && -n "${CROSS_COMPILING}" && "${PYBUILD_PLATFORM}" != macos* ]]; then
    PROFILE_TASK="${PROFILE_TASK} --ignore test_strftime_y2k"
fi

# PGO optimized / BOLT instrumented binaries segfault in a test_bytes test. Skip it.
if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" && "${TARGET_TRIPLE}" == x86_64* ]]; then
    PROFILE_TASK="${PROFILE_TASK} --ignore test.test_bytes.BytesTest.test_from_format"
fi

# We use ndbm on macOS and BerkeleyDB elsewhere.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-dbmliborder=ndbm"
else
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} --with-dbmliborder=bdb"
fi

if [ -n "${CROSS_COMPILING}" ]; then
    # configure assumes cross compiling when host != target and doesn't
    # provide a way to override. Our target triple normalization may
    # lead configure into thinking we aren't cross-compiling when we
    # are. So force a static "yes" value when our build system says we
    # are cross-compiling.
    # See also https://savannah.gnu.org/support/?110348
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} cross_compiling=yes"

    # configure doesn't like a handful of scenarios when cross-compiling.
    #
    # getaddrinfo buggy test fails for some reason. So we short-circuit it.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_buggy_getaddrinfo=no"
    # The /dev/* check also fails for some reason.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_file__dev_ptc=no"
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_file__dev_ptmx=no"

    # When cross-compiling, configure cannot detect if the target system has a
    # working tzset function in C. This influences whether or not the compiled
    # python will end up with the time.tzset function or not. All linux and
    # macOS targets, however, have a working tzset function via libc.
    # Manually indicate this to the configure script.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_working_tzset=yes"

    # Musl reports only the currently mapped portion of the main thread's
    # stack. Cross-compilation prevents configure from detecting this, so
    # have CPython use the process stack limit when setting recursion limits.
    if [[ "${TARGET_TRIPLE}" == *-linux-musl && -n "${PYTHON_MEETS_MINIMUM_VERSION_3_15}" ]]; then
        CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_unreliable_pthread_getattr_np=yes"
        # Musl also defaults new threads to 128 KiB stacks. Match CPython's
        # native configure check, which sets the executable's stack size.
        LDFLAGS="${LDFLAGS} -Wl,-z,stack-size=1048576"
        CFLAGS="${CFLAGS} -D_Py_LINKER_THREAD_STACK_SIZE=1048576"
    fi

    # Also, it cannot detect whether the compiler supports -pthread or
    # not, and conservatively defaults to no, which is not the right
    # default on relatively modern compilers.
    CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_pthread=yes"

    # Also, it cannot detect whether misaligned memory accesses should
    # be avoided, and conservatively defaults to yes, which makes it
    # pick the 'fnv' hash instead of 'siphash', which numba does not
    # like (#683, see also comment in cpython/configure.ac). These
    # answers are taken from the Linux kernel source's Kconfig files,
    # search for HAVE_EFFICIENT_UNALIGNED_ACCESS.
    case "${TARGET_TRIPLE}" in
        arm64*|aarch64*|armv7*|thumb7*|ppc64*|s390*|x86*)
            CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_aligned_required=no"
            ;;
    esac

    # When cross-compiling, configure defaults to assuming `sem_getvalue` is broken,
    # which causes `multiprocessing.Queue.qsize()` to raise `NotImplementedError`.
    # Linux has a working `sem_getvalue`, so we explicitly tell configure it's not broken.
    # macOS is excluded because it genuinely has a non-functional `sem_getvalue`.
    # See: https://github.com/astral-sh/python-build-standalone/issues/977
    # See also: https://github.com/python/cpython/issues/101094 (macOS `sem_getvalue` issue)
    if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
        CONFIGURE_FLAGS="${CONFIGURE_FLAGS} ac_cv_broken_sem_getvalue=no"
    fi

    # TODO: There are probably more of these, see #599.
fi

# Apply weak sem_clockwait patch for runtime detection on old glibc.
# When building against glibc headers older than 2.30, configure cannot detect
# sem_clockwait, causing threading.Event.wait() to use CLOCK_REALTIME instead of
# CLOCK_MONOTONIC. This makes waits hang when the system clock jumps backward.
# CPython 3.16 already checks for the weak symbol at runtime.
if [[ "${PYBUILD_PLATFORM}" != macos* && -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_15}" ]]; then
    if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_15}" ]; then
        patch -p1 -i ${ROOT}/patch-sem-clockwait-weak-parking-lot.patch
    elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]; then
        patch -p1 -i ${ROOT}/patch-sem-clockwait-weak-3.13.patch
        patch -p1 -i ${ROOT}/patch-sem-clockwait-weak-parking-lot.patch
    elif [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]; then
        patch -p1 -i ${ROOT}/patch-sem-clockwait-weak-3.12.patch
    else
        patch -p1 -i ${ROOT}/patch-sem-clockwait-weak-3.11.patch
    fi
fi

# Adjust the Python startup logic (getpath.py) to properly locate the installation, even when
# invoked through a symlink or through an incorrect argv[0]. Because this Python is relocatable, we
# don't get to rely on the fallback to the compiled-in installation prefix.
if [ -e "${ROOT}/patch-python-getpath-backport-${PYTHON_MAJMIN_VERSION}.patch" ]; then
    # Sync the getpath logic in older minor releases to the current version.
    patch -p1 -i "${ROOT}/patch-python-getpath-backport-${PYTHON_MAJMIN_VERSION}.patch"
fi
patch -p1 -i "${ROOT}/patch-python-getpath-library.patch"

# Another, similar change to getpath: When reading inside a venv use the base_executable path to
# determine executable_dir when valid. This allows venv to be created from symlinks and covers some
# cases the above patch doesn't. See:
# https://github.com/python/cpython/issues/106045#issuecomment-2594628161
# Python 3.14 and later include the fix.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_13}" ]; then
    patch -p1 -i "${ROOT}/patch-getpath-use-base_executable-for-executable_dir.patch"

    # Look for lib-dynload under the detected prefix before searching from
    # the executable, which may be outside the installation (e.g. embedding).
    # This required the patch-python-getpath-backport-3.XX.patches above.
    # Backport https://github.com/python/cpython/pull/127974 from Python 3.14.
    patch -p1 -i "${ROOT}/patch-getpath-exec-prefix.patch"
fi

# We patched configure.ac above. Reflect those changes.
autoconf

# Ensure `CFLAGS` are propagated to JIT compilation for 3.13+ (note this variable has no effect on
# 3.12 and earlier)
CFLAGS_JIT="${CFLAGS}"

# JIT stencils should not inherit target-wide stack hardening flags.
CFLAGS_JIT+=" -fno-stack-protector -fno-stack-clash-protection"

# In 3.14+, the JIT compiler on x86-64 Linux uses a model that conflicts with `-fPIC`, so strip it
# from the flags. See:
# - https://github.com/python/cpython/issues/135690
# - https://github.com/python/cpython/pull/130097
if [[ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_14}" && "${TARGET_TRIPLE}" == x86_64* ]]; then
    CFLAGS_JIT="${CFLAGS_JIT//-fPIC/}"
fi

BOLT_COMMON_FLAGS="${BOLT_COMMON_FLAGS:-}" BOLT_APPLY_FLAGS="${BOLT_APPLY_FLAGS:-}" \
    CFLAGS=$CFLAGS CPPFLAGS=$CFLAGS CFLAGS_JIT=$CFLAGS_JIT LDFLAGS=$LDFLAGS \
    LDFLAGS_NODIST="${LDFLAGS_NODIST}" \
    ./configure ${CONFIGURE_FLAGS}

# Supplement produced Makefile with our modifications.
cat ../Makefile.extra >> Makefile

# CPython checks extension imports from the build tree during make and install.
# Include the dependency directory in RUNSHARED so those imports can resolve
# shared libraries.
if [[ -z "${CPYTHON_STATIC}" ]]; then
    printf '\nRUNSHARED := $(RUNSHARED):%s/deps/lib\n' "${TOOLS_PATH}" >> Makefile
fi

if [[ "${PYBUILD_PLATFORM}" = macos* && -z "${CPYTHON_STATIC}" ]]; then
    # Leave room for installers like uv to replace libpython's @rpath install
    # name with its absolute path without padding every extension module.
    printf '\n$(LDLIBRARY): PY_CORE_LDFLAGS += -Wl,-headerpad_max_install_names\n' >> Makefile
fi

# In Python 3.11, both install targets write to lib-dynload. Finish
# setup.py's chmod before oldsharedinstall replaces the same files.
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_11}" ]; then
    printf '\noldsharedinstall: sharedinstall\n' >> Makefile
fi

if [[ "${PYBUILD_PLATFORM}" = macos* && -n "${PYTHON_MEETS_MINIMUM_VERSION_3_12}" ]]; then
    # Hide symbols from bundled archives whether they are linked into
    # libpython (MODLIBS) or a shared extension (MODULE_<name>_LDFLAGS).
    for var in MODLIBS $(sed -En 's/^(MODULE_[A-Z0-9_]+_LDFLAGS)=.*/\1/p' Makefile); do
        printf '\n%s := $(patsubst -l%%,-Xlinker -hidden-l%%,$(%s))\n' "$var" "$var" >> Makefile
    done
fi

make -j "${NUM_CPUS}"
make -j "${NUM_CPUS}" sharedinstall DESTDIR="${ROOT}/out/python"
make -j "${NUM_CPUS}" install DESTDIR="${ROOT}/out/python"


if [ -n "${CPYTHON_FREETHREADED}" ]; then
    PYTHON_BINARY_SUFFIX=t
    PYTHON_LIB_SUFFIX=t
else
    PYTHON_BINARY_SUFFIX=
    PYTHON_LIB_SUFFIX=
fi
if [ -n "${CPYTHON_DEBUG}" ]; then
    PYTHON_BINARY_SUFFIX="${PYTHON_BINARY_SUFFIX}d"
fi

# Python interpreter to use during the build. When cross-compiling,
# we have the Makefile emit a script which sets some environment
# variables that force the invoked Python to pick up the configuration
# of the target Python but invoke the host binary.
if [ -n "${CROSS_COMPILING}" ]; then
    make write-python-for-build
    BUILD_PYTHON=$(pwd)/python-for-build
else
    BUILD_PYTHON=${ROOT}/out/python/install/bin/python3
fi

# If we're building a shared library hack some binaries so rpath is set.
# This ensures we can run the binary in any location without
# LD_LIBRARY_PATH pointing to the directory containing libpython.
if [ "${PYBUILD_SHARED}" = "1" ]; then
    if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
        # There's only 1 dylib produced on macOS and it has the binary suffix.
        LIBPYTHON_SHARED_LIBRARY_BASENAME=libpython${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}.dylib
        LIBPYTHON_SHARED_LIBRARY=${ROOT}/out/python/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}

        # Fix the Python binary to reference libpython via @rpath and add
        # an rpath entry so it can find the library.
        install_name_tool \
            -change "/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" "@rpath/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" \
            -add_rpath @executable_path/../lib \
            "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}"

        # Python's build system doesn't make this file writable.
        chmod 755 "${ROOT}/out/python/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}"
        # Set libpython's install name to @rpath so binaries linking against it
        # can locate it via their own rpath entries.
        install_name_tool \
            -id "@rpath/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" \
            "${ROOT}/out/python/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}"

        # We also normalize /tools/deps/lib/libz.1.dylib to the system location.
        install_name_tool \
            -change /tools/deps/lib/libz.1.dylib /usr/lib/libz.1.dylib \
            "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}"
        install_name_tool \
            -change /tools/deps/lib/libz.1.dylib /usr/lib/libz.1.dylib \
            "${ROOT}/out/python/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}"

        # generate tbd files from the libpython dylib. Installers can modify
        # this with the install path if desired.
        xcrun tapi stubify --filetype=tbd-v4 \
            -o "${LIBPYTHON_SHARED_LIBRARY%.dylib}.tbd.in" \
            "${LIBPYTHON_SHARED_LIBRARY}"

        if [ -n "${PYTHON_BINARY_SUFFIX}" ]; then
            install_name_tool \
                -change "/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" "@rpath/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" \
                -add_rpath @executable_path/../lib \
                "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}"
        fi

        # At the moment, python3 and libpython don't have shared-library
        # dependencies, but at some point we will want to run this for
        # them too.
        for module in ${ROOT}/out/python/install/lib/python*/lib-dynload/*.so; do
            install_name_tool -add_rpath @loader_path/../.. "$module"
        done
    else # (not macos)
        LIBPYTHON_SHARED_LIBRARY_BASENAME=libpython${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}.so.1.0
        LIBPYTHON_SHARED_LIBRARY=${ROOT}/out/python/install/lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}

        # Although we are statically linking libpython, some extension
        # modules link against libpython.so even though they are not
        # supposed to do that. If you try to import them on an
        # interpreter statically linking libpython, all the symbols they
        # need are resolved from the main program (because neither glibc
        # nor musl has two-level namespaces), so there is hopefully no
        # correctness risk, but they need to be able to successfully
        # find libpython.so in order to load the module.  To allow such
        # extensions to load, we set an rpath to point at our lib
        # directory, so that if anyone ever tries to find a libpython,
        # they successfully find one. See
        # https://github.com/astral-sh/python-build-standalone/issues/619
        # for some reports of extensions that need this workaround.
        #
        # Note that this matches the behavior of Debian/Ubuntu/etc.'s
        # interpreter (if package libpython3.x is installed, which it
        # usually is thanks to gdb, vim, etc.), because libpython is in
        # the system lib directory, as well as the behavior in practice
        # on conda-forge miniconda and probably other Conda-family
        # Python distributions, which too set an rpath.
        #
        # There is a downside of making this libpython locatable: some user
        # code might do e.g.
        #     ctypes.CDLL(f"libpython3.{sys.version_info.minor}.so.1.0")
        # to get at things in the CPython API not exposed to pure
        # Python. This code may _silently misbehave_ on a
        # static-libpython interpreter, because you are actually using
        # the second copy of libpython. For loading static data or using
        # accessors, you might get lucky and things will work, with the
        # full set of dangers of C undefined behavior being possible.
        # However, there are a few reasons we think this risk is
        # tolerable.  First, we can't actually fix it by not setting the
        # rpath - user code may well find a system libpython3.x.so or
        # something which is even more likely to break. Second, this
        # exact problem happens with Debian, Conda, etc., so it is very
        # unlikely (compared to the extension modules case above) that
        # any widely-used code has this problem; the risk is largely
        # backwards incompatibility of our own builds. Also, it's quite
        # easy for users to fix: simply do
        #    ctypes.CDLL(None)
        # (i.e., dlopen(NULL)), to use symbols already in the process;
        # this will work reliably on all interpreters regardless of
        # whether they statically or dynamically link libpython. Finally,
        # we can (and should, at some point) add a warning, error, or
        # silent fix to ctypes for user code that does this, which will
        # also cover the case of other libpython3.x.so files on the
        # library search path that we cannot suppress.
        #
        # In the past, when we dynamically linked libpython, we avoided
        # using an rpath and instead used a DT_NEEDED entry with
        # $ORIGIN/../lib/libpython.so, because LD_LIBRARY_PATH takes
        # precedence over DT_RUNPATH, and it's not uncommon to have an
        # LD_LIBRARY_PATH that points to some sort of unwanted libpython
        # (e.g., actions/setup-python does this as of May 2025).
        # Now, though, because we're not actually using code from the
        # libpython that's loaded and just need _any_ file of that name
        # to satisfy the link, that's not a problem. (This also implies
        # another approach to the problem: ensure that libraries find an
        # empty dummy libpython.so, which allows the link to succeed but
        # ensures they do not use any unwanted symbols. That might be
        # worth doing at some point.)
        patchelf --force-rpath --set-rpath "\$ORIGIN/../lib" \
            "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}"

        if [ -n "${PYTHON_BINARY_SUFFIX}" ]; then
            patchelf --force-rpath --set-rpath "\$ORIGIN/../lib" \
                "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}"
        fi

        # For libpython3.so (the ABI3 library for embedders), we do
        # still dynamically link libpython3.x.so.1.0 (the
        # version-specific library), because there is no particular
        # speedup/benefit in statically linking libpython into
        # libpython3.so, and we'd just be shipping a third copy of the
        # libpython code. Therefore we use the old logic for that and
        # set an $ORIGIN-relative DT_NEEDED, at least for glibc.
        # Unfortunately, musl does not (as of May 2025) support $ORIGIN
        # in DT_NEEDED, only in DT_RUNPATH/RPATH, so we did set an rpath
        # for bin/python3, and still do for libpython3.so. In both
        # cases, we have no concerns/need no workarounds for code
        # referencing libpython3.x.so.1.0, because we are actually
        # dynamically linking it and so all code will get the real
        # libpython3.x.so.1.0 that they want (and it's fine to use
        # DT_RUNPATH instead of DT_RPATH).
        if [ "${CC}" == "musl-clang" ]; then
            # libpython3.so isn't present in debug builds.
            if [ -z "${CPYTHON_DEBUG}" ]; then
                patchelf --set-rpath "\$ORIGIN/../lib" \
                    "${ROOT}/out/python/install/lib/libpython3.so"
            fi
        else
            # libpython3.so isn't present in debug builds.
            if [ -z "${CPYTHON_DEBUG}" ]; then
                patchelf --replace-needed "${LIBPYTHON_SHARED_LIBRARY_BASENAME}" "\$ORIGIN/../lib/${LIBPYTHON_SHARED_LIBRARY_BASENAME}" \
                    "${ROOT}/out/python/install/lib/libpython3.so"
            fi
        fi

        # Locate bundled ncurses and Tcl/Tk even when Python is embedded.
        cp -L "${TOOLS_PATH}/deps/lib/libncursesw.so.6" "${ROOT}/out/python/install/lib/"
        cp -L "${TOOLS_PATH}/deps/lib/libssl.so.3" "${TOOLS_PATH}/deps/lib/libcrypto.so.3" "${ROOT}/out/python/install/lib/"
        patchelf --force-rpath --set-rpath '$ORIGIN' "${ROOT}/out/python/install/lib/libssl.so.3"
        for module in "${ROOT}"/out/python/install/lib/python*/lib-dynload/{_curses*,readline*,_tkinter*,_ssl*,_hashlib*}.so; do
            patchelf --force-rpath --set-rpath "\$ORIGIN/../.." "$module"
        done
    fi
fi

# Install setuptools and pip as they are common tools that should be in any
# Python distribution.
#
# We disabled ensurepip because we insist on providing our own pip and don't
# want the final product to possibly be contaminated by another version.
#
# It is possible for the Python interpreter to run wheels directly. So we
# simply use our pip to install self. Kinda crazy, but it works!

${BUILD_PYTHON} "${PIP_WHEEL}/pip" install --prefix="${ROOT}/out/python/install" --no-cache-dir --no-index "${PIP_WHEEL}"

# Setuptools is only installed for Python 3.11 and older, for parity with
# `ensurepip` and `venv`: https://github.com/python/cpython/pull/101039
if [ -n "${PYTHON_MEETS_MAXIMUM_VERSION_3_11}" ]; then
    ${BUILD_PYTHON} "${PIP_WHEEL}/pip" install --prefix="${ROOT}/out/python/install" --no-cache-dir --no-index "${SETUPTOOLS_WHEEL}"
fi

# Hack up the system configuration settings to aid portability.
#
# The goal here is to make the system configuration as generic as possible so
# that a) it works on as many machines as possible b) doesn't leak details
# about the build environment, which is non-portable.
cat > "${ROOT}/hack_sysconfig.py" << 'EOF'
import json
import os
import sys
import sysconfig

ROOT = sys.argv[1]

FREETHREADED = sysconfig.get_config_var("Py_GIL_DISABLED")
MAJMIN = ".".join([str(sys.version_info[0]), str(sys.version_info[1])])
LIB_SUFFIX = "t" if FREETHREADED else ""
PYTHON_CONFIG = os.path.join(ROOT, "install", "bin", "python%s-config" % MAJMIN)
PLATFORM_CONFIG = os.path.join(ROOT, sysconfig.get_config_var("LIBPL").lstrip("/"))
MAKEFILE = os.path.join(PLATFORM_CONFIG, "Makefile")
SYSCONFIGDATA = os.path.join(
    ROOT,
    "install",
    "lib",
    "python%s%s" % (MAJMIN, LIB_SUFFIX),
    "%s.py" % sysconfig._get_sysconfigdata_name(),
)

def replace_in_file(path, search, replace):
    with open(path, "rb") as fh:
        data = fh.read()

    if search.encode("utf-8") in data:
        print("replacing '%s' in %s with '%s'" % (search, path, replace))
    else:
        print("warning: '%s' not in %s" % (search, path))

    data = data.replace(search.encode("utf-8"), replace.encode("utf-8"))

    with open(path, "wb") as fh:
        fh.write(data)


def replace_in_all(search, replace):
    replace_in_file(PYTHON_CONFIG, search, replace)
    replace_in_file(MAKEFILE, search, replace)
    replace_in_file(SYSCONFIGDATA, search, replace)


def replace_in_sysconfigdata(search, replace, keys):
    """Replace a string in the sysconfigdata file for select keys."""
    with open(SYSCONFIGDATA, "rb") as fh:
        data = fh.read()

    globals_dict = {}
    locals_dict = {}
    exec(data, globals_dict, locals_dict)
    build_time_vars = locals_dict['build_time_vars']

    for key in keys:
        if key in build_time_vars:
            build_time_vars[key] = build_time_vars[key].replace(search, replace)

    with open(SYSCONFIGDATA, "wb") as fh:
        fh.write(b'# system configuration generated and used by the sysconfig module\n')
        fh.write(('build_time_vars = %s' % json.dumps(build_time_vars, indent=4, sort_keys=True)).encode("utf-8"))
        fh.close()


def format_sysconfigdata():
    """Reformat the sysconfigdata file to avoid implicit string concatenations.

    In some Python versions, the sysconfigdata file contains implicit string
    concatenations that extend over multiple lines, which make string replacement
    much harder. This function reformats the file to avoid this issue.

    See: https://github.com/python/cpython/blob/a03efb533a58fd13fb0cc7f4a5c02c8406a407bd/Mac/BuildScript/build-installer.py#L1360C1-L1385C15.
    """
    with open(SYSCONFIGDATA, "rb") as fh:
        data = fh.read()

    globals_dict = {}
    locals_dict = {}
    exec(data, globals_dict, locals_dict)
    build_time_vars = locals_dict['build_time_vars']

    with open(SYSCONFIGDATA, "wb") as fh:
        fh.write(b'# system configuration generated and used by the sysconfig module\n')
        fh.write(('build_time_vars = %s' % json.dumps(build_time_vars, indent=4, sort_keys=True)).encode("utf-8"))
        fh.close()


# Format sysconfig to ensure that string replacements take effect.
format_sysconfigdata()

# Remove `-Werror=unguarded-availability-new` from `CFLAGS` and `CPPFLAGS`.
# These flags are passed along when building extension modules. In that context,
# `-Werror=unguarded-availability-new` can cause builds that would otherwise
# succeed to fail. While the issues raised by `-Werror=unguarded-availability-new`
# are legitimate, enforcing them in extension modules is stricter than CPython's
# own behavior.
replace_in_sysconfigdata(
    "-Werror=unguarded-availability-new",
    "",
    ["CFLAGS", "CPPFLAGS"],
)

# Remove the Xcode path from the compiler flags.
#
# CPython itself will drop this from `sysconfig.get_config_var("CFLAGS")` and
# similar calls, but _not_ if `CFLAGS` is set in the environment (regardless of
# the `CFLAGS` value). It will almost always be wrong, so we drop it unconditionally.
xcode_path = os.getenv("APPLE_SDK_PATH")
if xcode_path:
    replace_in_all("-isysroot %s" % xcode_path, "")

# Strip Clang-only flags so compiling works on GCC.
replace_in_all("-fdebug-default-version=4", "")
if os.environ["TARGET_TRIPLE"].startswith("armv7-"):
    replace_in_all("-mno-omit-leaf-frame-pointer", "")
    replace_in_all("-mno-thumb", "")

# Downstream extension builds can use their compiler's default linker and need
# not have LLVM installed.
replace_in_all("-fuse-ld=lld", "")

# Target sysroots and GCC installations only exist in the build container.
# Downstream native extension builds should not inherit cross-compilation flags.
for flag in os.environ.get("EXTRA_TARGET_CFLAGS", "").split():
    if (
        flag.startswith(("--sysroot=", "--gcc-install-dir=", "--target="))
        or flag in ("-fuse-ld=lld", "-Wno-unused-command-line-argument")
    ):
        replace_in_all(flag, "")

for flag in os.environ.get("EXTRA_TARGET_LDFLAGS", "").split():
    if flag == "-static-libgcc":
        replace_in_all(flag, "")

# Remove some build environment paths.
# This is /tools on Linux but can be a dynamic path / temp directory on macOS
# and when not using container builds.
tools_path = os.environ["TOOLS_PATH"]
replace_in_all("-I%s/deps/include/ncursesw" % tools_path, "")
replace_in_all("-I%s/deps/include/uuid" % tools_path, "")
replace_in_all("-I%s/deps/include" % tools_path, "")
replace_in_all("-L%s/deps/lib" % tools_path, "")
linux_uapi_include_arch = os.environ.get("LINUX_UAPI_INCLUDE_ARCH")
if linux_uapi_include_arch:
    replace_in_all(
        "-isystem %s/deps/linux-uapi/usr/include/%s"
        % (tools_path, linux_uapi_include_arch),
        "",
    )
replace_in_all("-isystem %s/deps/linux-uapi/usr/include" % tools_path, "")
EOF

${BUILD_PYTHON} "${ROOT}/hack_sysconfig.py" "${ROOT}/out/python"

# Emit metadata to be used in PYTHON.json.
cat > "${ROOT}/generate_metadata.py" << EOF
import codecs
import importlib.machinery
import importlib.util
import json
import os
import sys
import sysconfig

# When doing cross builds, sysconfig still picks up abiflags from the
# host Python, which is never built in debug or free-threaded mode. Patch abiflags accordingly.
if os.environ.get("CPYTHON_FREETHREADED") and "t" not in sysconfig.get_config_var("abiflags"):
    sys.abiflags += "t"
    sysconfig._CONFIG_VARS["abiflags"] += "t"
if os.environ.get("CPYTHON_DEBUG") and "d" not in sysconfig.get_config_var("abiflags"):
    sys.abiflags += "d"
    sysconfig._CONFIG_VARS["abiflags"] += "d"

# importlib.machinery.EXTENSION_SUFFIXES picks up its value from #define in C
# code. When we're doing a cross-build, the C code is the build machine, not
# the host/target and is wrong. The logic here essentially reimplements the
# logic for _PyImport_DynLoadFiletab in dynload_shlib.c, which is what
# importlib.machinery.EXTENSION_SUFFIXES ultimately calls into.
extension_suffixes = [".%s.so" % sysconfig.get_config_var("SOABI")]

alt_soabi = sysconfig.get_config_var("ALT_SOABI")
if alt_soabi:
    # The value can be double quoted for some reason.
    extension_suffixes.append(".%s.so" % alt_soabi.strip('"'))

# Always version 3 in Python 3.
extension_suffixes.append(".abi3.so")

extension_suffixes.append(".so")

metadata = {
    "python_abi_tag": sys.abiflags,
    "python_implementation_cache_tag": sys.implementation.cache_tag,
    "python_implementation_hex_version": sys.implementation.hexversion,
    "python_implementation_name": sys.implementation.name,
    "python_implementation_version": [str(x) for x in sys.implementation.version],
    "python_platform_tag": sysconfig.get_platform(),
    "python_suffixes": {
        "bytecode": importlib.machinery.BYTECODE_SUFFIXES,
        "debug_bytecode": importlib.machinery.DEBUG_BYTECODE_SUFFIXES,
        "extension": extension_suffixes,
        "optimized_bytecode": importlib.machinery.OPTIMIZED_BYTECODE_SUFFIXES,
        "source": importlib.machinery.SOURCE_SUFFIXES,
    },
    "python_bytecode_magic_number": codecs.encode(importlib.util.MAGIC_NUMBER, "hex").decode("ascii"),
    "python_paths": {},
    "python_paths_abstract": sysconfig.get_paths(expand=False),
    "python_exe": "install/bin/python%s%s" % (sysconfig.get_python_version(), sys.abiflags),
    "python_major_minor_version": sysconfig.get_python_version(),
    "python_stdlib_platform_config": sysconfig.get_config_var("LIBPL").lstrip("/"),
    "python_config_vars": {k: str(v) for k, v in sysconfig.get_config_vars().items()},
}

# When cross-compiling, we use a host Python to run this script. There are
# some hacks to get sysconfig to pick up the correct data file. However,
# these hacks don't work for sysconfig.get_paths() and we get paths to the host
# Python paths. We work around this by overwriting some variables used for
# expansion. The Rust validator ensures any paths referenced by python_paths
# exist, so we don't need to validate here.
root = os.environ["ROOT"]
prefix = os.path.join(root, "out", "python")

# These are modified in _PYTHON_BUILD mode. Restore to normal.
sysconfig._INSTALL_SCHEMES["posix_prefix"]["include"] = "{installed_base}/include/python{py_version_short}{abiflags}"
sysconfig._INSTALL_SCHEMES["posix_prefix"]["platinclude"] = "{installed_platbase}/include/python{py_version_short}{abiflags}"

sysconfig_vars = dict(sysconfig.get_config_vars())
sysconfig_vars["base"] = os.path.join(prefix, "install")
sysconfig_vars["installed_base"] = os.path.join(prefix, "install")
sysconfig_vars["installed_platbase"] = os.path.join(prefix, "install")
sysconfig_vars["platbase"] = os.path.join(prefix, "install")

for name, path in sysconfig.get_paths(vars=sysconfig_vars).items():
    rel = os.path.relpath(path, prefix)
    metadata["python_paths"][name] = rel

with open(sys.argv[1], "w") as fh:
    json.dump(metadata, fh, sort_keys=True, indent=4)
EOF

${BUILD_PYTHON} "${ROOT}/generate_metadata.py" "${ROOT}/metadata.json"
cat "${ROOT}/metadata.json"

if [[ "${PYBUILD_PLATFORM}" = linux* && "${CC}" != "musl-clang" && -z "${CPYTHON_STATIC}" ]]; then
    # GNU and LLVM objdump use different columns for symbol versions.
    objdump -T "${ROOT}"/out/python/install/lib/*.so* "${ROOT}"/out/python/install/lib/python*/lib-dynload/*.so | grep -oE 'GLIBC_[0-9]+(\.[0-9]+)*' | sort -V | tail -n 1 | cut -d_ -f2 > "${ROOT}/glibc_version.txt"
    cat "${ROOT}/glibc_version.txt"
fi

# Downstream consumers don't require bytecode files. So remove them.
# Ideally we'd adjust the build system. But meh.
find "${ROOT}/out/python/install" -type d -name __pycache__ -print0 | xargs -0 rm -rf

# Ensure lib-dynload exists, or Python complains on startup.
LIB_DYNLOAD=${ROOT}/out/python/install/lib/python${PYTHON_MAJMIN_VERSION}${PYTHON_LIB_SUFFIX}/lib-dynload
mkdir -p "${LIB_DYNLOAD}"
touch "${LIB_DYNLOAD}/.empty"

# Symlink libpython so we don't have 2 copies.
# TODO(geofft): Surely we can get PYTHON_ARCH out of the build?
case "${TARGET_TRIPLE}" in
aarch64-unknown-linux-*)
    if [[ "${CC}" = "musl-clang" ]]; then
        PYTHON_ARCH="aarch64-linux-musl"
    else
        PYTHON_ARCH="aarch64-linux-gnu"
    fi
    ;;
# This is too aggressive. But we don't have patches in place for
# setting the platform name properly on non-Darwin.
*-apple-*)
    PYTHON_ARCH="darwin"
    ;;
armv7-unknown-linux-gnueabi)
    PYTHON_ARCH="arm-linux-gnueabi"
    ;;
armv7-unknown-linux-gnueabihf)
    PYTHON_ARCH="arm-linux-gnueabihf"
    ;;
loongarch64-unknown-linux-gnu)
    PYTHON_ARCH="loongarch64-linux-gnu"
    ;;
ppc64le-unknown-linux-gnu)
    PYTHON_ARCH="powerpc64le-linux-gnu"
    ;;
riscv64-unknown-linux-gnu)
    PYTHON_ARCH="riscv64-linux-gnu"
    ;;
s390x-unknown-linux-gnu)
    PYTHON_ARCH="s390x-linux-gnu"
    ;;
x86_64-unknown-linux-*)
    if [[ "${CC}" = "musl-clang" ]]; then
        PYTHON_ARCH="x86_64-linux-musl"
    else
        PYTHON_ARCH="x86_64-linux-gnu"
    fi
    ;;
*)
    echo "unhandled target triple: ${TARGET_TRIPLE}"
    exit 1
esac

LIBPYTHON=libpython${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}.a
ln -sf \
    "python${PYTHON_MAJMIN_VERSION}${PYTHON_LIB_SUFFIX}/config-${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}-${PYTHON_ARCH}/${LIBPYTHON}" \
    "${ROOT}/out/python/install/lib/${LIBPYTHON}"

if [ -n "${PYTHON_BINARY_SUFFIX}" ]; then
    # Ditto for Python executable.
    ln -sf \
        "python${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}" \
        "${ROOT}/out/python/install/bin/python${PYTHON_MAJMIN_VERSION}"
fi

if [ ! -f "${ROOT}/out/python/install/bin/python3" ]; then
    echo "python3 executable does not exist"
    exit 1
fi

ln -sf \
    "$(readlink "${ROOT}/out/python/install/bin/python3")" \
    "${ROOT}/out/python/install/bin/python"

# Add a matching alias for the manpage.
ln -sf \
    "python${PYTHON_MAJMIN_VERSION}.1" \
    "${ROOT}/out/python/install/share/man/man1/python.1"

# Fixup shebangs in Python scripts to reference the local python interpreter.
cat > "${ROOT}/fix_shebangs.py" << EOF
import os
import sys

ROOT = sys.argv[1]

def fix_shebang(full):
    if os.path.islink(full) or not os.path.isfile(full):
        return

    with open(full, "rb") as fh:
        initial = fh.read(256)

    if not initial.startswith(b"#!"):
        return

    if b"\n" not in initial:
        raise Exception("could not find end of shebang line; consider increasing read count")

    initial = initial.splitlines()[0].decode("utf-8", "replace")

    # Some shebangs are allowed.
    if "bin/env" in initial or "bin/sh" in initial or "bin/bash" in initial:
        print("ignoring %s due to non-python shebang (%s)" % (full, initial))
        return

    # Make sure it is a Python script and not something else.
    if "/python" not in initial:
       raise Exception("unexpected shebang (%s) in %s" % (initial, full))

    print("rewriting Python shebang (%s) in %s" % (initial, full))

    lines = []

    with open(full, "rb") as fh:
        next(fh)

        lines.extend([
            b"#!/bin/sh\n",
            b"'''exec' \"\$(dirname -- \"\$(realpath -- \"\$0\")\")/python${PYTHON_MAJMIN_VERSION}${PYTHON_BINARY_SUFFIX}\" \"\$0\" \"\$@\"\n",
            b"' '''\n",
        ])

        lines.extend(fh)

    with open(full, "wb") as fh:
        fh.write(b"".join(lines))


for root, dirs, files in os.walk(ROOT):
    dirs[:] = sorted(dirs)

    for f in sorted(files):
        fix_shebang(os.path.join(root, f))
EOF

${BUILD_PYTHON} "${ROOT}/fix_shebangs.py" "${ROOT}/out/python/install"

# Also copy object files so they can be linked in a custom manner by
# downstream consumers.
OBJECT_DIRS="Objects Parser Parser/lexer Parser/pegen Parser/tokenizer Programs Python Python/deepfreeze"
OBJECT_DIRS="${OBJECT_DIRS} Modules"
for ext in _blake2 cjkcodecs _ctypes _ctypes/darwin _decimal _expat _hacl _io _multiprocessing _remote_debugging _sha3 _sqlite _sre _testcapi _testinternalcapi _testlimitedcapi _xxtestfuzz _zstd; do
    OBJECT_DIRS="${OBJECT_DIRS} Modules/${ext}"
done

for d in ${OBJECT_DIRS}; do
    # Not all directories are in all Python versions. And some directories may
    # exist but not have object files.
    if compgen -G "${d}/*.o" > /dev/null; then
        mkdir -p "${ROOT}/out/python/build/$d"
        cp -av "$d"/*.o "${ROOT}/out/python/build/$d"/
    fi
done

# The object files need to be linked against library dependencies. So copy
# library files as well.
mkdir -p "${ROOT}/out/python/build/lib"
cp -av "${TOOLS_PATH}/deps/lib"/*.a "${ROOT}/out/python/build/lib/"

# On Apple, Python uses __builtin_available() to sniff for feature
# availability. This symbol is defined by clang_rt, which isn't linked
# by default. When building a static library, one must explicitly link
# against clang_rt or you will get an undefined symbol error for
# ___isOSVersionAtLeast.
#
# We copy the libclang_rt.<platform>.a library from our clang into the
# distribution so it is available. See documentation in quirks.rst for more.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
  cp -av "$(dirname "$(which clang)")/../lib/clang"/*/lib/darwin/libclang_rt.osx.a "${ROOT}/out/python/build/lib/"
fi

# And prune libraries we never reference.
rm -f "${ROOT}/out/python/build/lib"/{libdb-6.0,libxcb-*,libX11-xcb}.a

if [ -d "${TOOLS_PATH}/deps/lib/tcl9" ]; then
    # Copy tcl/tk resources needed by tkinter.
    mkdir "${ROOT}/out/python/install/lib/tcl"
    # Keep this list in sync with tcl_library_paths.
    for source in ${TOOLS_PATH}/deps/lib/{itcl4.3.9,tcl9,tcl9.0,thread3.0.7,tk9.0}; do
        cp -av "$source" "${ROOT}/out/python/install/lib/"
    done

    (
        shopt -s nullglob
        dylibs=(${TOOLS_PATH}/deps/lib/lib*.dylib ${TOOLS_PATH}/deps/lib/libtcl*.so ${TOOLS_PATH}/deps/lib/libtk*.so)
        if [ "${#dylibs[@]}" -gt 0 ]; then
            cp -av "${dylibs[@]}" "${ROOT}/out/python/install/lib/"
        fi
    )
fi

# Prune the tk demos which are > 1 MB and not used
rm -rf "${ROOT}/out/python/install/lib/tk9.0/demos"

# Prune the tcl/tk translations
rm -rf "${ROOT}/out/python/install/lib/tcl9.0/msgs"
rm -rf "${ROOT}/out/python/install/lib/tk9.0/msgs"

# Copy the terminfo database if present.
if [ -d "${TOOLS_PATH}/deps/usr/share/terminfo" ]; then
  cp -av "${TOOLS_PATH}/deps/usr/share/terminfo" "${ROOT}/out/python/install/share/"
fi

# config.c defines _PyImport_Inittab and extern references to modules, which
# downstream consumers may want to strip. We bundle config.c and config.c.in so
# a custom one can be produced downstream.
# frozen.c is something similar for frozen modules.
# Setup.dist/Setup.local are useful to parse for active modules and library
# dependencies.
cp -av Modules/config.c "${ROOT}/out/python/build/Modules/"
cp -av Modules/config.c.in "${ROOT}/out/python/build/Modules/"
cp -av Python/frozen.c "${ROOT}/out/python/build/Python/"
cp -av Modules/Setup* "${ROOT}/out/python/build/Modules/"

# Copy the test harness runner for convenience.
# As of Python 3.13, the test harness runner has been removed so we provide a compatibility script
if [ -n "${PYTHON_MEETS_MINIMUM_VERSION_3_13}" ]; then
    cp -av "${ROOT}/run_tests-13.py" "${ROOT}/out/python/build/run_tests.py"
else
    cp -av Tools/scripts/run_tests.py "${ROOT}/out/python/build/"
fi

# Copy standard library test annotations so it is in the artifact and the
# distribution self-describes expected test wonkiness.
cp -av "${ROOT}/stdlib-test-annotations.json" "${ROOT}/out/python/build/stdlib-test-annotations.json"

# Don't hard-code the build-time prefix into the pkg-config files. See
# the description of `pcfiledir` in `man pkg-config`.
find "${ROOT}/out/python/install/lib/pkgconfig" -name \*.pc -type f -exec \
    sed "${sed_args[@]}" 's|^prefix=/install|prefix=${pcfiledir}/../..|' {} +

mkdir "${ROOT}/out/python/licenses"
cp "${ROOT}"/LICENSE.*.txt "${ROOT}/out/python/licenses/"
