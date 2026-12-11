# Use with uv

The most common method of using the prebuilt distributions from this
project is with [uv](https://docs.astral.sh/uv/). By default, uv will
download, install, and use an appropriate distribution if the system does
not provide a compatible Python installation that uv can discover. These
downloaded distributions are referred to as *managed* Python installations.
Python installations provided by the system are called *system* installations.
You can configure uv to always use a *managed* Python installation with the
`--managed-python` flag.

To run a particular distribution using `uv`:

```
uvx --managed-python python
```

A Python version or another specifier can be included:

```
uvx --managed-python python@3.13
uvx --managed-python python@3.14+freethreaded
```

The uv documentation on
[installing Python](https://docs.astral.sh/uv/guides/install-python/)
and [Python versions](https://docs.astral.sh/uv/concepts/python-versions/)
provides more information and examples.
