# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.uv]
# no-build = true
# ///
"""Prepare and reassemble PBS install-only archives for the signing rehearsal.

Only native code for the selected platform is replaced. All other files, links,
and archive metadata are retained, and the replacement inventory must match.
The existing release publisher does not consume these experimental outputs.
"""

import argparse
import copy
import hashlib
import io
import json
import os
import re
import struct
import tarfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

VENDORED_DLLS = {"python/vcruntime140.dll", "python/vcruntime140_1.dll"}
PIP_LAUNCHER_TEMPLATES = {
    f"python/Lib/site-packages/pip/_vendor/distlib/{name}.exe"
    for name in ("t32", "t64", "t64-arm", "w32", "w64", "w64-arm")
}


@dataclass
class Member:
    """One TAR member and its data, if it is a regular file."""

    info: tarfile.TarInfo
    data: bytes | None


def sha256(path: Path) -> str:
    """Compute the checksum for an assembled archive."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def read_archive(path: Path) -> list[Member]:
    """Read a trusted install-only archive, preserving member order and metadata."""
    members = []
    names = set()
    with tarfile.open(path, "r:gz") as archive:
        for info in archive:
            parts = info.name.split("/")
            if (
                parts[0] != "python"
                or "\\" in info.name
                or ":" in info.name
                or any(not part or part.endswith((".", " ")) for part in parts)
            ):
                raise ValueError(f"Unsafe archive member: {info.name}")
            if info.name in names:
                raise ValueError(f"Duplicate archive member: {info.name}")
            names.add(info.name)
            source = archive.extractfile(info) if info.isfile() else None
            data = source.read() if source is not None else None
            if source is not None:
                source.close()
            members.append(Member(info, data))
    return members


class MachOFileType(Enum):
    """Mach-O header file types relevant to signing, from mach-o/loader.h."""

    EXECUTABLE = 2  # MH_EXECUTE
    DYNAMIC_LIBRARY = 6  # MH_DYLIB
    BUNDLE = 8  # MH_BUNDLE
    OTHER = None


SIGNABLE_MACHO_TYPES = {
    MachOFileType.EXECUTABLE,
    MachOFileType.DYNAMIC_LIBRARY,
    MachOFileType.BUNDLE,
}


def macho_filetypes(data: bytes) -> set[MachOFileType]:
    """Collect file types across Mach-O slices. Non-Mach-O data yields an empty set."""
    thin = {
        b"\xce\xfa\xed\xfe": "<",
        b"\xcf\xfa\xed\xfe": "<",
        b"\xfe\xed\xfa\xce": ">",
        b"\xfe\xed\xfa\xcf": ">",
    }
    if data[:4] in thin and len(data) >= 16:
        filetype = struct.unpack_from(thin[data[:4]] + "I", data, 12)[0]
        try:
            return {MachOFileType(filetype)}
        except ValueError:
            # Keep non-executable slices visible when checking entitlements.
            return {MachOFileType.OTHER}
    fat = {
        b"\xca\xfe\xba\xbe": (">", "I", 20),
        b"\xbe\xba\xfe\xca": ("<", "I", 20),
        b"\xca\xfe\xba\xbf": (">", "Q", 32),
        b"\xbf\xba\xfe\xca": ("<", "Q", 32),
    }
    if data[:4] not in fat or len(data) < 8:
        return set()
    endian, width, record_size = fat[data[:4]]
    count = struct.unpack_from(endian + "I", data, 4)[0]
    if len(data) < 8 + count * record_size:
        return set()
    result = set()
    for index in range(count):
        offset, size = struct.unpack_from(
            endian + width * 2, data, 16 + index * record_size
        )
        result.update(macho_filetypes(data[offset : offset + size]))
    return result


def is_native(data: bytes, system: str) -> bool:
    """Recognize loadable Mach-O images or PE images, independent of filenames."""
    if system == "macos":
        return bool(macho_filetypes(data) & SIGNABLE_MACHO_TYPES)
    if data[:2] != b"MZ" or len(data) < 64:
        return False
    offset = struct.unpack_from("<I", data, 60)[0]
    return data[offset : offset + 4] == b"PE\0\0"


def native_members(members: list[Member], system: str) -> dict[str, bytes]:
    """Return every regular native-code member that this platform must sign."""
    binaries = {
        member.info.name: member.data
        for member in members
        if member.data is not None and is_native(member.data, system)
    }
    if system == "windows":
        # Keep the Microsoft signatures on the redistributable runtime.
        # pip appends script data to these templates when it builds launchers.
        for name in VENDORED_DLLS | PIP_LAUNCHER_TEMPLATES:
            binaries.pop(name, None)
        if any(
            Path(name).suffix.lower() not in {".exe", ".dll", ".pyd"}
            for name in binaries
        ):
            raise ValueError("Found a PE image with an unsupported signing extension")

        required = {"python/python.exe", "python/pythonw.exe"}
        prefix = "python/Lib/venv/scripts/nt/"
        launchers = {
            name.removeprefix(prefix) for name in binaries if name.startswith(prefix)
        }
        # Before 3.13 the templates had the same names as the installed launchers.
        pairs = (
            {"python.exe", "pythonw.exe"},
            {"venvlauncher.exe", "venvwlauncher.exe"},
            {"venvlaunchert.exe", "venvwlaunchert.exe"},
        )
        if not required <= binaries.keys() or not any(
            pair <= launchers for pair in pairs
        ):
            raise ValueError("Missing Windows interpreter or venv launcher")
    elif not python_executables(binaries):
        raise ValueError("Missing macOS interpreter executable")
    return binaries


def python_executables(binaries: dict[str, bytes]) -> list[str]:
    """Only the interpreter hosts Python extensions and needs entitlements."""
    return sorted(
        name
        for name, data in binaries.items()
        if re.fullmatch(r"python/bin/python3(?:\.\d+)?t?d?", name)
        and macho_filetypes(data) == {MachOFileType.EXECUTABLE}
    )


def prepare(
    archive: Path, system: str, output: Path, vendored_dlls: Path | None = None
) -> None:
    """Extract only native code, retaining paths used by the shared signing actions."""
    members = read_archive(archive)
    binaries = native_members(members, system)
    output.mkdir(parents=True)
    for name, data in binaries.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as dest:
            dest.write(data)
        path.chmod(0o755)
    if vendored_dlls is not None and system == "windows":
        vendored_dlls.mkdir(parents=True)
        for member in members:
            if member.info.name in VENDORED_DLLS:
                if member.data is None:
                    raise ValueError(
                        f"Expected a regular vendored DLL: {member.info.name}"
                    )
                (vendored_dlls / Path(member.info.name).name).write_bytes(member.data)
    if github_output := os.environ.get("GITHUB_OUTPUT"):
        with Path(github_output).open("a", encoding="utf-8") as file:
            file.write(f"executables={json.dumps(python_executables(binaries))}\n")
    print(f"Prepared {len(binaries)} {system} binaries from {archive.name}")


def replacements(
    directory: Path, expected: dict[str, bytes], system: str
) -> dict[str, bytes]:
    """Require exactly the prepared native-code paths in the signing output."""
    found = {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
        and not (system == "macos" and path == directory / "certificate.pem")
    }
    if found.keys() != expected.keys():
        raise ValueError(
            f"Signing inventory differs: missing={sorted(expected.keys() - found.keys())}, "
            f"unexpected={sorted(found.keys() - expected.keys())}"
        )
    if any(not is_native(data, system) for data in found.values()):
        raise ValueError("Signing output contains a non-native file")
    return found


def assemble(members: list[Member], binaries: dict[str, bytes], output: Path) -> None:
    """Replace selected native code and write a new archive with its checksum sidecar."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(output, "x:gz") as destination:
        for member in members:
            info = copy.copy(member.info)
            data = binaries.get(info.name, member.data)
            if data is not None:
                info.size = len(data)
                if "size" in info.pax_headers:
                    info.pax_headers = {**info.pax_headers, "size": str(len(data))}
            destination.addfile(info, io.BytesIO(data) if data is not None else None)
    output.with_name(f"{output.name}.sha256").write_text(
        f"{sha256(output)}  {output.name}\n", encoding="utf-8"
    )


def check(before: list[Member], binaries: dict[str, bytes], assembled: Path) -> None:
    """Check every member's bytes and metadata against its expected replacement."""
    after = read_archive(assembled)
    if len(before) != len(after):
        raise ValueError("Archive member count changed")
    for original, actual in zip(before, after, strict=True):
        expected_data = binaries.get(original.info.name, original.data)
        expected_info = original.info.get_info()
        actual_info = actual.info.get_info()
        # TAR header checksums depend on the header encoding, not its metadata.
        del expected_info["chksum"], actual_info["chksum"]
        if expected_data is not None:
            expected_info["size"] = len(expected_data)
        if actual.data != expected_data or actual_info != expected_info:
            raise ValueError(
                f"Archive member changed unexpectedly: {original.info.name}"
            )
        # These PAX fields are already reflected in the metadata checked above.
        fields = {"path", "linkpath", "size", "mtime", "uid", "gid", "uname", "gname"}
        expected_pax = {
            k: v for k, v in original.info.pax_headers.items() if k not in fields
        }
        actual_pax = {
            k: v for k, v in actual.info.pax_headers.items() if k not in fields
        }
        if actual_pax != expected_pax:
            raise ValueError(f"Archive extended metadata changed: {original.info.name}")
    if assembled.with_name(f"{assembled.name}.sha256").read_text().split() != [
        sha256(assembled),
        assembled.name,
    ]:
        raise ValueError("Assembled archive checksum differs")
    print(f"Checked all {len(after)} members of {assembled.name}")


def main() -> None:
    """Run one phase of the release-signing rehearsal."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "assemble", "check"):
        command = commands.add_parser(name)
        command.add_argument("system", choices=("macos", "windows"))
        command.add_argument("archive", type=Path)
        if name == "prepare":
            command.add_argument(
                "--vendored-dlls",
                type=Path,
                help="Stage vendored DLLs for signature verification",
            )
        else:
            command.add_argument("signed", type=Path)
        command.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.archive, args.system, args.output_dir, args.vendored_dlls)
        return

    members = read_archive(args.archive)
    binaries = replacements(
        args.signed, native_members(members, args.system), args.system
    )
    assembled = args.output_dir / args.archive.name
    if args.command == "assemble":
        assemble(members, binaries, assembled)
    check(members, binaries, assembled)


if __name__ == "__main__":
    main()
