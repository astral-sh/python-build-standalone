#!/usr/bin/env bash
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

set -ex

ROOT=$(pwd)

# Force linking to static libraries from our dependencies.
# TODO(geofft): This is copied from build-cpython.sh. Really this should
# be done at the end of the build of each dependency, rather than before
# the build of each consumer.
find "${TOOLS_PATH}/deps" -name '*.so*' -exec rm {} \;

export PATH=${TOOLS_PATH}/deps/bin:${TOOLS_PATH}/${TOOLCHAIN}/bin:${TOOLS_PATH}/host/bin:$PATH
export PKG_CONFIG_PATH=${TOOLS_PATH}/deps/share/pkgconfig:${TOOLS_PATH}/deps/lib/pkgconfig

tar -xf "tk${TK_VERSION}-src.tar.gz"

pushd tk*/unix

# configure invokes pkg-config directly even if PKG_CONFIG is set.
# Patch to honor PKG_CONFIG so static dependency information is available.
# This has been fixed upstream but is not yet included in a release:
# https://core.tcl-lang.org/tk/tktview/acb3684f666f00e60b2ec58a6c34ef9957209c0d
# TODO(jjh) check if this is needed in 9.0.6+/9.1.1+
patch -p1 <<'EOF'
--- a/configure
+++ b/configure
@@ -8610,2 +8610,2 @@
-	    XFT_CFLAGS=`pkg-config --cflags xft fontconfig 2>/dev/null` || found_xft="no"
-	    XFT_LIBS=`pkg-config --libs xft fontconfig 2>/dev/null` || found_xft="no"
+	    XFT_CFLAGS=`${PKG_CONFIG:-pkg-config} --cflags xft fontconfig 2>/dev/null` || found_xft="no"
+	    XFT_LIBS=`${PKG_CONFIG:-pkg-config} --libs xft fontconfig 2>/dev/null` || found_xft="no"
EOF

CFLAGS="${EXTRA_TARGET_CFLAGS} -fPIC"
LDFLAGS="${EXTRA_TARGET_LDFLAGS}"

if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    # Tk's pkg-config template lists X11 as a private dependency even for Aqua.
    patch -p1 <<'EOF'
diff --git a/tk.pc.in b/tk.pc.in
--- a/tk.pc.in
+++ b/tk.pc.in
@@ -10,7 +10,6 @@ Description: Tk is a cross-platform graphical user interface toolkit, the stand
 URL: https://www.tcl-lang.org/
 Version: @TK_VERSION@@TK_PATCH_LEVEL@
 Requires: tcl >= 9.0
-Requires.private: x11 @XFT_DEPS@
 Libs: -L${libdir} @TK_LIB_FLAG@ @TK_STUB_LIB_FLAG@
 Libs.private: @XFT_LIBS@ @XLIBSW@
 Cflags: -I${includedir}
EOF
    CFLAGS="${CFLAGS} -I${TOOLS_PATH}/deps/include -Wno-availability"
    CFLAGS="${CFLAGS} -Wno-deprecated-declarations -Wno-unknown-attributes -Wno-typedef-redefinition"
    # Clang 23 emits Objective-C class selector stubs that ld64.lld cannot link.
    # Probe the flag because older macOS toolchains do not recognize it.
    # lld from LLVM 23 does not yet support theses stubs
    # https://github.com/llvm/llvm-project/pull/219744
    if "${CC}" -fno-objc-msgsend-class-selector-stubs -x objective-c -fsyntax-only /dev/null >/dev/null 2>&1; then
        CFLAGS="${CFLAGS} -fno-objc-msgsend-class-selector-stubs"
    fi
    LDFLAGS="${LDFLAGS} -L${TOOLS_PATH}/deps/lib"
    EXTRA_CONFIGURE_FLAGS="--enable-aqua=yes --without-x"
else
    LDFLAGS="${LDFLAGS} -Wl,--exclude-libs,ALL"
    export PKG_CONFIG_LIBDIR="${PKG_CONFIG_PATH}"
    export PKG_CONFIG="pkg-config --static"
    $PKG_CONFIG --exists xft fontconfig xrender x11
    EXTRA_CONFIGURE_FLAGS="--x-includes=${TOOLS_PATH}/deps/include --x-libraries=${TOOLS_PATH}/deps/lib --enable-xft"
fi

CFLAGS="${CFLAGS}" CPPFLAGS="${CFLAGS}" LDFLAGS="${LDFLAGS}" ./configure \
    --build="${BUILD_TRIPLE}" \
    --host="${TARGET_TRIPLE}" \
    --prefix=/tools/deps \
    --with-tcl="${TOOLS_PATH}/deps/lib" \
    --enable-shared"${STATIC:+=no}" \
    --enable-threads \
    --disable-zipfs \
    ${EXTRA_CONFIGURE_FLAGS}

if [[ "${PYBUILD_PLATFORM}" != macos* ]]; then
    # Tk can silently fall back to classic fonts when Xft is unavailable.
    grep -q '^AC_FLAGS.*-DHAVE_LIBXFT=1' Makefile
fi

# Remove wish, since we don't need it.
if [[ "${PYBUILD_PLATFORM}" = macos* ]]; then
    sed_args=(-i '' -e)
else
    sed_args=(-i)
fi
sed "${sed_args[@]}" 's/all: binaries libraries/all: libraries/' Makefile
sed "${sed_args[@]}" 's/install-binaries: $(TK_STUB_LIB_FILE) $(TK_LIB_FILE) ${WISH_EXE}/install-binaries: $(TK_STUB_LIB_FILE) $(TK_LIB_FILE)/' Makefile

MAKE_VARS=(DYLIB_INSTALL_DIR=@rpath)

make -j "${NUM_CPUS}" "${MAKE_VARS[@]}"
touch wish
make -j "${NUM_CPUS}" install DESTDIR="${ROOT}/out" "${MAKE_VARS[@]}"
make -j "${NUM_CPUS}" install-private-headers DESTDIR="${ROOT}/out"

# For some reason libtk*.a have weird permissions. Fix that.
if [ -n "${STATIC}" ]; then
    chmod 644 "/${ROOT}/out/tools/deps/lib"/libtk*.a
fi

rm "${ROOT}/out/tools/deps/bin"/wish*
