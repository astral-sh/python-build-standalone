#!/usr/bin/env bash
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

set -ex

ROOT=$(pwd)

export PATH=${TOOLS_PATH}/host/bin:${TOOLS_PATH}/${TOOLCHAIN}/bin:$PATH
export PKG_CONFIG_PATH=${TOOLS_PATH}/deps/share/pkgconfig:${TOOLS_PATH}/deps/lib/pkgconfig
export PKG_CONFIG_LIBDIR=${PKG_CONFIG_PATH}
export PKG_CONFIG="pkg-config --static"

tar -xf "fontconfig-${FONTCONFIG_VERSION}.tar.xz"
pushd "fontconfig-${FONTCONFIG_VERSION}"

CC_FOR_BUILD="${HOST_CC}" CFLAGS_FOR_BUILD="${EXTRA_HOST_CFLAGS}" \
    LDFLAGS_FOR_BUILD="${EXTRA_HOST_LDFLAGS:- }" \
    CFLAGS="${EXTRA_TARGET_CFLAGS} -fPIC" \
    CPPFLAGS="${EXTRA_TARGET_CFLAGS} -fPIC" \
    LDFLAGS="${EXTRA_TARGET_LDFLAGS}" \
    ./configure \
    --build="${BUILD_TRIPLE}" \
    --host="${TARGET_TRIPLE}" \
    --prefix=/tools/deps \
    --disable-shared \
    --enable-static \
    --disable-docs \
    --disable-docbook \
    --disable-cache-build \
    --sysconfdir=/etc \
    --localstatedir=/var

make -j "${NUM_CPUS}"
make -j "${NUM_CPUS}" install DESTDIR="${ROOT}/out"
