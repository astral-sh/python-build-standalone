# /// script
# requires-python = ">=3.11"
# dependencies = ["cffi==2.1.1"]
#
# [tool.uv]
# no-build = true
# ///
"""Exercise an assembled Python's native modules, callbacks, venv, and pip."""

import ctypes
import sqlite3
import ssl
import subprocess
import sys
import sysconfig
import tempfile
import tkinter
import venv
from pathlib import Path


def main() -> None:
    """Check native loading, executable memory, and a third-party extension wheel."""
    print(sys.version)
    print(ssl.OPENSSL_VERSION)
    assert sqlite3.connect(":memory:").execute("select 42").fetchone() == (42,)
    print(tkinter.Tcl().eval("info patchlevel"))
    callback = ctypes.CFUNCTYPE(ctypes.c_int)(lambda: 42)
    assert callback() == 42
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        venv.EnvBuilder(with_pip=True).create(directory)
        python = directory / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        if sys.platform == "win32":
            templates = Path(venv.__file__).parent / "scripts" / "nt"
            suffix = "t" if sysconfig.get_config_var("Py_GIL_DISABLED") else ""
            for target, launcher in (
                ("python.exe", f"venvlauncher{suffix}.exe"),
                ("pythonw.exe", f"venvwlauncher{suffix}.exe"),
            ):
                template = templates / launcher
                if not template.exists():  # Python < 3.13 uses the destination name.
                    template = templates / target
                if (python.parent / target).read_bytes() != template.read_bytes():
                    raise ValueError(
                        f"venv did not copy the verified launcher for {target}"
                    )
        subprocess.run(
            [
                python,
                "-m",
                "pip",
                "--isolated",
                "--disable-pip-version-check",
                "install",
                "--index-url",
                "https://pypi.org/simple",
                "--no-cache-dir",
                "--only-binary=:all:",
                "--require-hashes",
                "-r",
                sys.argv[1],
            ],
            check=True,
        )
        subprocess.run(
            [
                python,
                "-I",
                "-c",
                "import _cffi_backend; from cffi import FFI; f = FFI().callback('int(void)', lambda: 42); assert f() == 42",
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
