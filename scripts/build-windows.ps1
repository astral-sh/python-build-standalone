# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# Use identical toolchain arguments when producing dependencies
# and building CPython. Forward task-specific flags to build.py.
$matrix = $env:WINDOWS_MATRIX | ConvertFrom-Json
uv run --no-dev build.py `
    --target-triple $matrix.target_triple --python "cpython-$($matrix.python)" `
    --sh C:\cygwin\bin\sh.exe --options $matrix.build_options `
    --vs $matrix.vs_version --platform-toolset $matrix.platform_toolset `
    --vc-tools-version $matrix.vc_tools_version --compression $env:ARCHIVE_COMPRESSION `
    --dependency-dir "$env:GITHUB_WORKSPACE/build/dependencies" `
    @args
exit $LASTEXITCODE
