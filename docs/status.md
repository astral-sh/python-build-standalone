<a id="status"></a>

# Project Status

There is support for producing CPython distributions for Windows,
macOS, and Linux. All distributions are highly self-contained and have
limited shared library dependencies.

## Target Notes

Linux x86_64 and aarch64 targets (`x86_64-*` and `aarch64-*`) are built on
native hardware using a modern LLVM toolchain.

All other architectures are cross-compiled on x86_64 using Debian-provided
cross-compilation tools. As a result, these targets are not as highly
optimized as aarch64 and x86_64 targets.

## Standard Library Tests

This repository contains a `test-distribution.py` script that can validate
the functionality of a distribution and run its Python standard library test
harness.

The validation tests run on all distributions produced by the project.

The project periodically runs the standard library test harness using this
script. The results inform the
[test annotations](https://github.com/astral-sh/python-build-standalone/blob/main/stdlib-test-annotations.yml)
for expected failures, excluded modules, and harness skips.

To run the tests manually, pass a distribution archive or extracted
distribution directory to `test-distribution.py` with `--stdlib`:

```sh
uv run --no-dev test-distribution.py --stdlib /path/to/distribution.tar.zst
```
