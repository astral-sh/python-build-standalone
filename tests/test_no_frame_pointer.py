# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import importlib.util
import pathlib
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "unix_build", ROOT / "cpython-unix" / "build.py"
)
unix_build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(unix_build)

FRAME_POINTER_FLAGS = (
    "-fno-omit-frame-pointer",
    "-mno-omit-leaf-frame-pointer",
)


class DummyBuildEnv:
    tools_path = "/tools"


class NoFramePointerOptionTests(unittest.TestCase):
    def _target_cflags(self, options: str) -> list[str]:
        env: dict[str, str] = {}
        with (
            mock.patch.object(
                unix_build, "current_host_platform", return_value="linux_x86_64"
            ),
            mock.patch.object(unix_build.platform, "machine", return_value="x86_64"),
        ):
            unix_build.add_target_env(
                env,
                "linux_x86_64",
                "x86_64-unknown-linux-gnu",
                DummyBuildEnv(),
                options,
            )
        return env["EXTRA_TARGET_CFLAGS"].split()

    def test_default_keeps_frame_pointers(self) -> None:
        for options in ("pgo+lto", "noopt", "pgo+lto+static"):
            with self.subTest(options=options):
                flags = self._target_cflags(options)
                for flag in FRAME_POINTER_FLAGS:
                    self.assertIn(flag, flags)

    def test_no_frame_pointer_drops_flags(self) -> None:
        for options in (
            "pgo+lto+no-frame-pointer",
            "noopt+no-frame-pointer",
            "pgo+lto+static+no-frame-pointer",
        ):
            with self.subTest(options=options):
                flags = self._target_cflags(options)
                for flag in FRAME_POINTER_FLAGS:
                    self.assertNotIn(flag, flags)
                self.assertIn("-O3", flags)


if __name__ == "__main__":
    unittest.main()
