# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import runpy
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path

adapter = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/rehearse-release-signing.py")
)
PE = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0"
MACH_EXECUTE = struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 2)
MACH_DYLIB = struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 6)
INTERPRETERS = {"python/python.exe", "python/pythonw.exe"}
VENV = "python/Lib/venv/scripts/nt/"


def windows_inventory(names: set[str]) -> set[str]:
    members = [adapter["Member"](tarfile.TarInfo(name), PE) for name in names]
    return set(adapter["native_members"](members, "windows"))


class ReleaseSigningTests(unittest.TestCase):
    def test_rejects_unsafe_member_before_writing(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        archive = root / "original.tar.gz"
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
                with tarfile.open(archive, "w:gz") as tar:
                    tar.addfile(tarfile.TarInfo(name))
                with self.assertRaisesRegex(ValueError, "Unsafe archive member"):
                    adapter["prepare"](archive, "windows", root / "unsigned")
                self.assertFalse((root / "unsigned").exists())

    def test_windows_exclusions_are_path_specific(self) -> None:
        expected = INTERPRETERS | {
            VENV + "venvlauncher.exe",
            VENV + "venvwlauncher.exe",
            "python/DLLs/_ssl.pyd",
            "python/python314.dll",
            "python/DLLs/t64.exe",
        }
        preserved = {"python/vcruntime140.dll", "python/vcruntime140_1.dll"} | {
            f"python/Lib/site-packages/pip/_vendor/distlib/{name}.exe"
            for name in ("t32", "t64", "t64-arm", "w32", "w64", "w64-arm")
        }
        self.assertEqual(windows_inventory(expected | preserved), expected)

    def test_windows_requires_interpreters_and_a_matching_launcher_pair(self) -> None:
        for console, gui in (
            ("python.exe", "pythonw.exe"),
            ("venvlauncher.exe", "venvwlauncher.exe"),
            ("venvlaunchert.exe", "venvwlaunchert.exe"),
        ):
            with self.subTest(console=console):
                names = INTERPRETERS | {VENV + console, VENV + gui}
                self.assertEqual(windows_inventory(names), names)
                for missing in names:
                    with self.assertRaisesRegex(ValueError, "Missing Windows"):
                        windows_inventory(names - {missing})

    def test_only_interpreter_receives_entitlements(self) -> None:
        binaries = {
            "python/bin/helper": MACH_EXECUTE,
            "python/bin/python3.14": MACH_DYLIB,
        }
        members = [
            adapter["Member"](tarfile.TarInfo(name), data)
            for name, data in binaries.items()
        ]
        with self.assertRaisesRegex(ValueError, "Missing macOS interpreter"):
            adapter["native_members"](members, "macos")
        binaries["python/bin/python3.14t"] = MACH_EXECUTE
        self.assertEqual(
            adapter["python_executables"](binaries), ["python/bin/python3.14t"]
        )

    def test_reassembly_uses_changed_bytes(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        name = "python/python.exe"
        member = adapter["Member"](tarfile.TarInfo(name), PE)
        member.info.size = len(PE)
        signed = PE + b"signature"
        archive = root / "assembled.tar.gz"
        adapter["assemble"]([member], {name: signed}, archive)
        with tarfile.open(archive) as tar:
            self.assertEqual(tar.extractfile(name).read(), signed)

    def test_rejects_unexpected_signer_output(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "extra.exe").write_bytes(PE)
        with self.assertRaisesRegex(ValueError, "Signing inventory differs"):
            adapter["replacements"](root, {}, "windows")
