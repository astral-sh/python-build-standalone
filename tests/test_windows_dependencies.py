# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import argparse
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import astral_yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/windows.yml"
spec = importlib.util.spec_from_file_location(
    "windows_build", ROOT / "cpython-windows" / "build.py"
)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(build, "BUILD", self.root / "build"))
        build.BUILD.mkdir()
        for minor in (11, 12, 13, 14):
            self.pin_source(minor, b"older script" if minor == 11 else b"shared script")
        for name in ["cl.exe", "link.exe", "sh.exe"]:
            path = self.root / name
            path.write_bytes(name.encode())
            path.chmod(0o755)
        self.env = {
            "Path": str(self.root),
            "VCToolsVersion": "14.44.1",
            "WindowsSDKVersion": "10.0.26100.0",
            "GITHUB_ACTIONS": "true",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "1",
        }
        self.enterContext(
            mock.patch.dict(
                build.WINDOWS_VARIANTS,
                libffi_prepare_scripts={
                    hashlib.sha256(script).hexdigest(): minors
                    for script, minors in (
                        (b"older script", ["3.11"]),
                        (b"shared script", ["3.12", "3.13", "3.14"]),
                    )
                },
            )
        )
        self.args = argparse.Namespace(
            python="cpython-3.14",
            target_triple="x86_64-pc-windows-msvc",
            vs="2022",
            platform_toolset="v143",
            vc_tools_version="14.4",
            windows_sdk_version="10.0.26100.0",
            options="pgo",
            sh=self.root / "sh.exe",
        )

    def pin_source(self, minor, script):
        entry = build.DOWNLOADS[f"cpython-3.{minor}"]
        source = self.root / f"Python-{entry['version']}.tar.xz"
        with tarfile.open(source, "w:xz") as tf:
            member = tarfile.TarInfo(
                f"Python-{entry['version']}/PCbuild/prepare_libffi.bat"
            )
            member.size = len(script)
            tf.addfile(member, io.BytesIO(script))
        self.enterContext(
            mock.patch.dict(
                entry,
                url=source.as_uri(),
                sha256=build.hash_path(source),
                size=source.stat().st_size,
            )
        )

    def archive(self, dep, **args):
        return build.dependency_archive(
            dep, argparse.Namespace(**(vars(self.args) | args)), self.env
        )

    def test_cpython_variants(self):
        for dep in ("openssl", "libffi"):
            for options in ("debug", "noopt", "freethreaded+pgo", "freethreaded+debug"):
                self.assertEqual(self.archive(dep), self.archive(dep, options=options))
        self.assertEqual(
            self.archive("openssl"), self.archive("openssl", python="cpython-3.12")
        )
        self.assertNotEqual(
            self.archive("openssl"), self.archive("openssl", python="cpython-3.11")
        )
        self.assertNotEqual(
            self.archive("libffi"), self.archive("libffi", python="cpython-3.11")
        )
        self.assertEqual(
            self.archive("libffi"), self.archive("libffi", python="cpython-3.12")
        )

    def test_changed_prepare_script_isolates_unreviewed_sources(self):
        shared = self.archive("libffi")
        changed = b"call another-file-from-cpython.bat"
        for minor in (13, 14):
            self.pin_source(minor, changed)
        unknown = self.archive("libffi")
        prefix = hashlib.sha256(changed).hexdigest()[:7]
        self.assertTrue(unknown.name.startswith(f"libffi-{prefix}-"))
        self.assertNotEqual(shared, unknown)
        self.assertNotEqual(self.archive("libffi", python="cpython-3.13"), unknown)

    def test_script_matching_another_minor_reuses_its_archive(self):
        shared = self.archive("libffi")
        self.pin_source(11, b"shared script")
        self.assertEqual(self.archive("libffi", python="cpython-3.11"), shared)

    def test_no_reviewed_hashes_isolates_sources(self):
        build.WINDOWS_VARIANTS["libffi_prepare_scripts"].clear()
        self.assertNotEqual(
            self.archive("libffi"), self.archive("libffi", python="cpython-3.13")
        )

    def test_short_name_collision_does_not_reuse_archive(self):
        with mock.patch.object(build, "hashlib") as hashes:
            hashes.sha256.return_value.hexdigest.side_effect = [
                "abcdef0" + "1" * 57,
                "abcdef0" + "2" * 57,
            ]
            first = self.archive("openssl")
            second = self.archive("openssl", target_triple="i686-pc-windows-msvc")
        first.parent.mkdir()
        first.touch()
        self.assertEqual(first.name, second.name)
        self.assertFalse(second.exists())

    def test_toolchain_and_flags_invalidate(self):
        for dep in ("openssl", "libffi"):
            original = self.archive(dep)
            for field, value in {
                "target_triple": "i686-pc-windows-msvc",
                "vs": "2026",
                "platform_toolset": "v145",
                "vc_tools_version": "14.5",
                "windows_sdk_version": "10.0.22621.0",
            }.items():
                with self.subTest(dep=dep, field=field):
                    self.assertNotEqual(original, self.archive(dep, **{field: value}))
            for field in ("VCToolsVersion", "WindowsSDKVersion", "CFLAGS", "_CL_"):
                with (
                    self.subTest(dep=dep, field=field),
                    mock.patch.dict(self.env, {field: "changed"}),
                ):
                    self.assertNotEqual(original, self.archive(dep))
            cl = self.root / "cl.exe"
            cl.write_bytes(b"compiler updated in place")
            self.assertNotEqual(original, self.archive(dep))
            cl.write_bytes(b"cl.exe")

    def test_sources_and_recipes_invalidate(self):
        for dep, entry in (
            ("openssl", build.openssl_recipe(self.args.python)["source"]),
            ("openssl", "nasm-windows-bin"),
            ("openssl", "jom-windows-bin"),
            ("openssl", "strawberryperl"),
            ("libffi", "libffi"),
        ):
            original = self.archive(dep)
            with (
                self.subTest(entry=entry),
                mock.patch.dict(build.DOWNLOADS[entry], sha256="new"),
            ):
                self.assertNotEqual(original, self.archive(dep))

        # Only the uplink build consumes this patch.
        with mock.patch.object(build, "SUPPORT", self.root):
            script = self.root / "build.py"
            script.write_text("recipe")
            patch = self.root / "patch-openssl-uplink.patch"
            patch.write_text("original patch")
            uplink = self.archive("openssl", python="cpython-3.11")
            plain = self.archive("openssl")
            patch.write_text("different patch")
            self.assertNotEqual(uplink, self.archive("openssl", python="cpython-3.11"))
            self.assertEqual(plain, self.archive("openssl"))
            script.write_text("different recipe")
            self.assertNotEqual(plain, self.archive("openssl"))

    def test_openssl_variant_controls_build_and_archive_key(self):
        original = self.archive("openssl")
        with mock.patch.dict(
            build.WINDOWS_VARIANTS["openssl_by_python"], {"3.14": "uplink"}
        ):
            archive = self.archive("openssl")
            self.assertNotEqual(archive, original)
            with (
                mock.patch.object(
                    build, "fetch_strawberry_perl", return_value=self.root
                ),
                mock.patch.object(build, "build_openssl") as compile_openssl,
            ):
                compile_openssl.side_effect = lambda source, perl, arch, tmp, **kw: (
                    tmp.touch()
                )
                build.ensure_dependency("openssl", archive, self.args)
            self.assertEqual(
                compile_openssl.call_args.args[0],
                build.openssl_recipe(self.args.python)["source"],
            )
            self.assertTrue(compile_openssl.call_args.kwargs["with_uplink"])

    def test_ci_producer_workflow_invalidates_both_libraries(self):
        hash_path = build.hash_path

        for dependency in ("openssl", "libffi"):
            original = self.archive(dependency)
            with mock.patch.object(
                build,
                "hash_path",
                side_effect=lambda p: "0" * 64 if p == WORKFLOW else hash_path(p),
            ):
                self.assertNotEqual(original, self.archive(dependency))

    def test_produce_restore_and_fallback(self):
        # Use the real CLI, fingerprints, archive format and extraction.
        # Substitute the native build commands so this runs on the check host.
        def make_archive(tmp, directory):
            files = self.root / directory
            files.mkdir(exist_ok=True)
            (files / "library.dll").write_bytes(b"fixture")
            with tmp.open("wb") as fh:
                build.create_tar_from_directory(fh, files, directory)

        def consume(python, triple, arch, *, openssl_archive, libffi_archive, **kwargs):
            for dep, archive in (
                ("openssl", openssl_archive),
                ("libffi", libffi_archive),
            ):
                with tarfile.open(archive) as tf:
                    self.assertEqual(
                        tf.extractfile(f"{dep}/library.dll").read(), b"fixture"
                    )
            return self.root / "cpython.tar"

        self.enterContext(mock.patch.object(build, "LOG_FH", [None]))
        self.enterContext(mock.patch.dict(os.environ, PYBUILD_RELEASE_TAG="test"))
        self.enterContext(mock.patch.object(build, "DIST", self.root / "dist"))
        self.enterContext(
            mock.patch.object(
                build, "get_visual_studio_environment", return_value=self.env
            )
        )
        perl = self.enterContext(
            mock.patch.object(build, "fetch_strawberry_perl", return_value=self.root)
        )
        ssl = self.enterContext(
            mock.patch.object(
                build,
                "build_openssl",
                side_effect=lambda entry, perl, arch, tmp, with_uplink: make_archive(
                    tmp, "openssl"
                ),
            )
        )
        ffi = self.enterContext(
            mock.patch.object(
                build,
                "build_libffi",
                side_effect=lambda python, arch, sh, vs, vc, tmp: make_archive(
                    tmp, "libffi"
                ),
            )
        )
        cpython = self.enterContext(
            mock.patch.object(build, "build_cpython", side_effect=consume)
        )
        self.enterContext(mock.patch.object(build, "compress_python_archive"))

        def run(job, *args):
            with (
                mock.patch.object(build, "BUILD", self.root / job),
                mock.patch.object(
                    sys,
                    "argv",
                    [
                        "build.py",
                        "--target-triple",
                        self.args.target_triple,
                        "--python",
                        self.args.python,
                        "--sh",
                        str(self.args.sh),
                        *args,
                    ],
                ),
            ):
                build.main()

        keys = self.root / "outputs"
        run("consumer", "--write-dependency-keys", str(keys))
        archives = dict(line.split("=") for line in keys.read_text().splitlines())
        self.assertRegex(
            archives["openssl"], r"^[0-9a-f]{64}/openssl-[0-9a-f]{7}\.tar$"
        )
        self.assertRegex(
            archives["libffi"], r"^[0-9a-f]{64}/libffi-[0-9a-f]{7}-[0-9a-f]{7}\.tar$"
        )
        for dep in ("openssl", "libffi"):
            run(dep, "--dependency", dep)
            # A single-file artifact keeps the basename, not the parent directory.
            destination = self.root / "consumer" / archives[f"{dep}_digest"]
            destination.mkdir()
            shutil.copy(self.root / dep / archives[dep], destination)
        cpython.assert_not_called()
        run("consumer", "--python", "cpython-3.13", "--options", "freethreaded+debug")
        self.assertEqual((ssl.call_count, ffi.call_count, perl.call_count), (1, 1, 1))
        self.assertEqual(
            cpython.call_args.kwargs["build_options"], "freethreaded+debug"
        )

        self.pin_source(14, b"updated script")
        new_keys = self.root / "new-outputs"
        run("consumer", "--write-dependency-keys", str(new_keys))
        changed = dict(line.split("=") for line in new_keys.read_text().splitlines())
        self.assertEqual(archives["openssl"], changed["openssl"])
        self.assertNotEqual(archives["libffi"], changed["libffi"])
        self.assertFalse((self.root / "consumer" / changed["libffi"]).exists())
        run("consumer")
        self.assertEqual((ssl.call_count, ffi.call_count), (1, 2))
        self.assertEqual(cpython.call_count, 2)
        run("consumer")
        self.assertEqual((ssl.call_count, ffi.call_count), (1, 2))

        # A partial workflow rerun may only run the consumer. Even if the
        # old archives are still present, both dependencies must be built.
        with mock.patch.dict(self.env, GITHUB_RUN_ATTEMPT="2"):
            run("consumer")
            self.assertEqual((ssl.call_count, ffi.call_count), (2, 3))
        with mock.patch.dict(self.env, GITHUB_RUN_ID="124"):
            run("consumer")
            self.assertEqual((ssl.call_count, ffi.call_count), (3, 4))

    def test_failure_does_not_publish_partial_archive(self):
        def fail(python, arch, sh, vs, vc, tmp):
            tmp.write_bytes(b"partial")
            raise RuntimeError("failed")

        archive = self.root / "libffi.tar"
        with (
            mock.patch.object(build, "BUILD", self.root),
            mock.patch.object(build, "build_libffi", side_effect=fail),
        ):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                build.ensure_dependency("libffi", archive, self.args)
        self.assertFalse(archive.exists())


class MatrixTests(unittest.TestCase):
    def matrix(self, labels="", *extra, mode="windows-jobs"):
        argv = [
            "uv",
            "run",
            "ci-matrix.py",
            "--platform",
            "windows",
            "--matrix-type",
            mode,
            "--event",
            "pull_request",
            "--labels",
            labels,
            *extra,
        ]
        return json.loads(subprocess.check_output(argv, cwd=ROOT))

    def test_no_speculative_producers(self):
        default = self.matrix()
        jobs = default["windows-jobs"]
        self.assertEqual(
            set(jobs), {"crate-windows-x86_64", "build-x86_64-v143-standard-3_12"}
        )
        self.assertEqual(
            jobs["build-x86_64-v143-standard-3_12"],
            self.matrix(mode="all")["python-build"]["include"],
        )
        for labels in ("platform:linux", "python:3.10", "ci:skip"):
            self.assertEqual(self.matrix(labels)["windows-jobs"], {})
        dry_run = self.matrix("ci:dry-run,python:all")["windows-jobs"]
        self.assertTrue(dry_run)
        self.assertTrue(all(name.startswith(("crate-", "build-")) for name in dry_run))
        for name, rows in dry_run.items():
            if name.startswith("build-"):
                self.assertTrue(all(row["dry-run"] for row in rows))
        crate_only = self.matrix("platform:linux", "--force-crate-build")
        self.assertEqual(
            set(crate_only["windows-jobs"]),
            {
                row["crate_artifact_name"]
                for row in self.matrix(
                    "platform:linux", "--force-crate-build", mode="all"
                )["crate-build"]["include"]
            },
        )

    def test_only_shared_configurations_get_producers(self):
        result = self.matrix("python:3.11,python:3.12,build:all")
        producers = [
            row
            for name, rows in result["windows-jobs"].items()
            if name.startswith(("openssl-", "libffi-"))
            for row in rows
        ]
        self.assertCountEqual(
            [(row["dependency"], row["python"]) for row in producers],
            [
                (dep, minor)
                for dep in ("openssl", "libffi")
                for minor in ("3.11", "3.12")
            ],
        )
        result = self.matrix("python:3.11,python:3.12,python:3.13")
        jobs = result["windows-jobs"]
        self.assertCountEqual(
            [name for name in jobs if name.startswith(("openssl-", "libffi-"))],
            ["openssl-x86_64-v143-standard", "libffi-x86_64-v143-3_12"],
        )

    def test_reduced_matrix(self):
        jobs = self.matrix("platform:windows,arch:all,build:all")["windows-jobs"]
        self.assertEqual(len(jobs), 2 + 6 + 3)
        for arch in ("i686", "x86_64", "aarch64"):
            rows = jobs[f"build-{arch}-v143-standard-3_12"]
            self.assertEqual({row["python"] for row in rows}, {"3.14"})
            self.assertCountEqual(
                [row["build_options"] for row in rows],
                ["debug", "pgo", "freethreaded+debug", "freethreaded+pgo"],
            )
            for name in (f"libffi-{arch}-v143-3_12", f"openssl-{arch}-v143-standard"):
                self.assertEqual(len(jobs[name]), 1)

    def test_full_matrix(self):
        labels = "platform:windows,arch:all,python:all,build:all"
        result = self.matrix(labels)
        jobs = result["windows-jobs"]
        graph = result["windows-graph"]
        self.assertEqual(set(jobs), set(graph))
        for dep in ("openssl", "libffi"):
            self.assertEqual(sum(name.startswith(dep + "-") for name in jobs), 7)

        builds = []
        for name, rows in jobs.items():
            if not name.startswith("build-"):
                self.assertEqual(len(rows), 1)
                self.assertEqual(graph[name], [])
                continue
            builds.extend(rows)
            crate, ssl, ffi = graph[name]
            for row in rows:
                self.assertEqual(crate, row["crate_artifact_name"])
                uplink = row["python"] == "3.11"
                self.assertTrue(ssl.endswith("-uplink" if uplink else "-standard"))
                self.assertTrue(ffi.endswith("-3_11" if uplink else "-3_12"))
                for key, dep in ((ssl, "openssl"), (ffi, "libffi")):
                    producer = jobs[key][0]
                    self.assertEqual(producer["dependency"], dep)
                    for field in (
                        "target_triple",
                        "runner",
                        "vs_version",
                        "platform_toolset",
                        "vc_tools_version",
                    ):
                        self.assertEqual(producer[field], row[field])
        self.assertCountEqual(
            builds, self.matrix(labels, mode="all")["python-build"]["include"]
        )

    def test_dependency_artifacts(self):
        jobs = astral_yaml.loads(WORKFLOW.read_text())["jobs"]
        producer = jobs["openssl-x86_64-v145-standard"]["steps"]
        consumer = jobs["build-x86_64-v145-standard-3_12"]["steps"]
        self.assertFalse(
            any(
                step.get("uses", "").startswith("actions/cache@")
                for step in producer + consumer
            )
        )
        (upload,) = [
            step
            for step in producer
            if step.get("uses", "").startswith("actions/upload-artifact@")
        ]
        downloads = {step.get("id"): step for step in consumer}
        for dep in ("openssl", "libffi"):
            step = downloads[dep]
            self.assertTrue(step["uses"].startswith("actions/download-artifact@"))
            self.assertTrue(step["continue-on-error"])
            self.assertNotIn("run-id", step["with"])
            self.assertNotIn("github-token", step["with"])
            expected = (
                upload["with"]["name"]
                .replace("${{ matrix.dependency }}", dep)
                .replace("[format('{0}_digest', matrix.dependency)]", f".{dep}_digest")
            )
            self.assertIn("${{ github.run_attempt }}", expected)
            self.assertIn(f"steps.keys.outputs.{dep}_digest", expected)
            self.assertEqual(step["with"]["pattern"], expected)

    def test_windows_workflow(self):
        subprocess.run(
            [sys.executable, "scripts/generate-windows-workflow.py", "--check"],
            cwd=ROOT,
            check=True,
        )
        source = WORKFLOW.read_text()
        header, generated = source.split("  # BEGIN GENERATED JOBS\n")
        self.assertNotIn("uses:", generated)
        templates = {
            "crate": "crate-windows-x86_64",
            "dependency": "openssl-x86_64-v145-standard",
            "build": "build-x86_64-v145-standard-3_12",
        }
        self.assertEqual(
            set(astral_yaml.loads(header)["jobs"]),
            {"generate-matrix", *templates.values()},
        )
        dag = astral_yaml.loads(source)
        self.assertEqual(dag["permissions"], {})
        workflow = dag["jobs"]
        self.assertEqual(
            workflow["generate-matrix"]["outputs"]["plan"],
            "${{ steps.set-matrix.outputs.plan }}",
        )
        graph = self.matrix("ci:all-targets")["windows-graph"]
        self.assertEqual(set(workflow), {"generate-matrix", *graph})
        for name, needs in graph.items():
            job = workflow[name]
            selector = f"fromJSON(needs.generate-matrix.outputs.plan).{name}"
            self.assertEqual(
                job["strategy"]["matrix"]["include"], "${{ " + selector + " }}"
            )
            self.assertIn(f"{selector}[0] != null", job["if"])
            self.assertEqual(job["runs-on"], "${{ matrix.runner }}")
            if needs:
                worker = "build"
                self.assertEqual(job["needs"], ["generate-matrix", *needs])
                self.assertEqual(
                    job["permissions"], {"id-token": "write", "attestations": "write"}
                )
                self.assertIn(f"needs.{needs[0]}.result == 'success'", job["if"])
                self.assertIn("!cancelled()", job["if"])
            else:
                worker = "crate" if name.startswith("crate-") else "dependency"
                self.assertEqual(job["needs"], "generate-matrix")
                self.assertNotIn("permissions", job)
            template = workflow[templates[worker]]
            self.assertEqual(job["steps"], template["steps"])
            self.assertEqual(job.get("env"), template.get("env"))
            self.assertEqual(job["name"], template["name"])
            self.assertEqual(
                job.get("continue-on-error", False), worker == "dependency"
            )
            if worker != "crate":
                self.assertFalse(job["strategy"]["fail-fast"])
