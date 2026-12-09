#!/usr/bin/env bash
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

set -ex

ROOT=$(pwd)

export PATH=${TOOLS_PATH}/${TOOLCHAIN}/bin:${TOOLS_PATH}/host/bin:$PATH

tar -xf "${ZLIB_NG_VERSION}.tar.gz"

pushd "zlib-ng-${ZLIB_NG_VERSION}"

# set CHOST when cross-compiling on Linux
if [[ "${PYBUILD_PLATFORM}" = linux_* && -n "${CROSS_COMPILING}" ]]; then
    export CHOST="${TARGET_TRIPLE}"
fi

# --without-crc32-vx is needed to build for s390x with -march=z10
# SIMD instructions require z13+
# See https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=1132458
CFLAGS="${EXTRA_TARGET_CFLAGS} -fPIC" LDFLAGS="${EXTRA_TARGET_LDFLAGS}" sh ./configure \
  --prefix=/tools/deps \
  --without-crc32-vx \
  --zlib-compat \
  --static
make -j "${NUM_CPUS}"
make -j "${NUM_CPUS}" install DESTDIR="${ROOT}/out"
