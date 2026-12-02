# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from compression import zstd
from pathlib import Path

from pythonbuild.utils import compress_python_archive, extract_python_archive


class ArchiveCompressionTests(unittest.TestCase):
    def test_compression_profiles_round_trip(self) -> None:
        contents = b"Python distribution archive\0" * 100000
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "python.tar"
            source.write_bytes(contents)
            for profile in ("small", "fast"):
                with self.subTest(profile=profile):
                    archive = compress_python_archive(
                        source, root, profile, compression=profile
                    )
                    compressed = archive.read_bytes()
                    self.assertEqual(
                        zstd.get_frame_info(compressed).decompressed_size,
                        len(contents),
                    )
                    self.assertEqual(
                        zstd.decompress(compressed),
                        contents,
                    )
                    self.assertFalse(root.joinpath(f"{profile}.tar.zst.tmp").exists())

    def test_default_compression_is_small(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "python.tar"
            source.write_bytes(b"Python distribution archive\0" * 1024)
            default = compress_python_archive(source, root, "default")
            small = compress_python_archive(source, root, "small", compression="small")
            self.assertEqual(default.read_bytes(), small.read_bytes())

    def test_extract_python_archive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "python.tar"
            contents = b"distribution metadata"
            with tarfile.open(source, "w") as tar:
                entry = tarfile.TarInfo("python/metadata.txt")
                entry.size = len(contents)
                tar.addfile(entry, io.BytesIO(contents))

            archive = compress_python_archive(source, root, "distribution")
            extracted = extract_python_archive(archive, root / "output")
            self.assertEqual((extracted / "metadata.txt").read_bytes(), contents)


if __name__ == "__main__":
    unittest.main()
