# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import io
import os
import runpy
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

adapter = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/rehearse-release-signing.py")
)
PE = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0"
MACH_EXECUTE = struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 2)
INTERPRETERS = {"python/python.exe", "python/pythonw.exe"}
VENV = "python/Lib/venv/scripts/nt/"


class ReleaseSigningTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "original.tar.gz"
        self.unsigned = self.root / "unsigned"
        self.output = self.root / "outputs"
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(self.output)))

    def write_archive(self, files: dict[str, bytes]) -> None:
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))

    def test_rejects_unsafe_member_before_writing(self) -> None:
        for name in (
            "../outside.dll",
            "python/../../outside.dll",
            "/outside.dll",
            r"python/..\outside.dll",
            "python/C:/outside.dll",
            "python/alias./outside.dll",
            "python/alias /outside.dll",
        ):
            with self.subTest(name=name):
                self.write_archive({name: PE})
                with self.assertRaisesRegex(ValueError, "Unsafe archive member"):
                    adapter["prepare"](self.archive, "windows", self.unsigned)
                self.assertFalse(self.unsigned.exists())

    def test_windows_signing_inventory_and_reassembly(self) -> None:
        expected = INTERPRETERS | {
            VENV + "venvlauncher.exe",
            VENV + "venvwlauncher.exe",
            "python/DLLs/_ssl.pyd",
            "python/python314.dll",
            "python/DLLs/t64.exe",
        }
        runtimes = {"python/vcruntime140.dll", "python/vcruntime140_1.dll"}
        preserved = runtimes | {
            f"python/Lib/site-packages/pip/_vendor/distlib/{name}.exe"
            for name in ("t32", "t64", "t64-arm", "w32", "w64", "w64-arm")
        }
        self.write_archive(dict.fromkeys(expected | preserved, PE))
        suppliers = self.root / "suppliers"
        adapter["prepare"](self.archive, "windows", self.unsigned, suppliers)
        self.assertEqual(
            {p.name: p.read_bytes() for p in suppliers.iterdir()},
            {Path(name).name: PE for name in runtimes},
        )
        staged = {
            p.relative_to(self.unsigned).as_posix()
            for p in self.unsigned.rglob("*")
            if p.is_file()
        }
        self.assertEqual(staged, expected)
        for name in expected:
            (self.unsigned / name).write_bytes(PE + b"replacement")
        members = adapter["read_archive"](self.archive)
        binaries = adapter["native_members"](members, "windows")
        replacements = adapter["replacements"](self.unsigned, binaries, "windows")
        assembled = self.root / "assembled.tar.gz"
        adapter["assemble"](members, replacements, assembled)
        adapter["check"](members, replacements, assembled)
        with tarfile.open(assembled) as archive:
            for name in preserved:
                self.assertEqual(archive.extractfile(name).read(), PE)
        (self.unsigned / "extra.exe").write_bytes(PE)
        with self.assertRaisesRegex(ValueError, "Signing inventory differs"):
            adapter["replacements"](self.unsigned, binaries, "windows")

    def test_windows_requires_interpreters_and_a_matching_launcher_pair(self) -> None:
        for console, gui in (
            ("python.exe", "pythonw.exe"),
            ("venvlauncher.exe", "venvwlauncher.exe"),
            ("venvlaunchert.exe", "venvwlaunchert.exe"),
        ):
            with self.subTest(console=console):
                names = INTERPRETERS | {VENV + console, VENV + gui}
                self.write_archive(dict.fromkeys(names, PE))
                members = adapter["read_archive"](self.archive)
                self.assertEqual(
                    set(adapter["native_members"](members, "windows")), names
                )
                for missing in names:
                    with (
                        self.subTest(missing=missing),
                        self.assertRaisesRegex(
                            ValueError, "Missing Windows interpreter or venv launcher"
                        ),
                    ):
                        adapter["native_members"](
                            [m for m in members if m.info.name != missing], "windows"
                        )

    def test_only_interpreter_receives_entitlements(self) -> None:
        self.write_archive(
            {
                "python/bin/python3.14t": MACH_EXECUTE,
                "python/bin/helper": MACH_EXECUTE,
                "python/bin/python3.14": struct.pack(
                    "<IIII", 0xFEEDFACF, 0x0100000C, 0, 6
                ),
            }
        )
        adapter["prepare"](self.archive, "macos", self.unsigned)
        self.assertEqual(
            self.output.read_text(), 'executables=["python/bin/python3.14t"]\n'
        )
        self.assertTrue((self.unsigned / "python/bin/helper").is_file())

    def test_macos_requires_an_interpreter(self) -> None:
        self.write_archive({"python/bin/helper": MACH_EXECUTE})
        with self.assertRaisesRegex(ValueError, "Missing macOS interpreter"):
            adapter["prepare"](self.archive, "macos", self.unsigned)
