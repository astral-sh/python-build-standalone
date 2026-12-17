# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import importlib.util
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
ACTIONS = ROOT / ".github/actions"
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
        self.enterContext(mock.patch.object(build, "LOG_FH", [None]))
        self.enterContext(mock.patch.dict(os.environ, PYBUILD_RELEASE_TAG="test"))
        self.enterContext(mock.patch.object(build, "DIST", self.root / "dist"))
        self.enterContext(
            mock.patch.object(build, "get_visual_studio_environment", return_value={})
        )
        self.enterContext(mock.patch.object(build, "compress_python_archive"))
        self.enterContext(
            mock.patch.object(build, "fetch_strawberry_perl", return_value=self.root)
        )
        self.ssl = self.enterContext(
            mock.patch.object(
                build,
                "build_openssl",
                side_effect=lambda entry, perl, arch, tmp, **kw: self.make_archive(
                    tmp, "openssl"
                ),
            )
        )
        self.ffi = self.enterContext(
            mock.patch.object(
                build,
                "build_libffi",
                side_effect=lambda python, arch, sh, vs, vc, tmp, **kw: (
                    self.make_archive(tmp, "libffi")
                ),
            )
        )
        self.cpython = self.enterContext(
            mock.patch.object(
                build, "build_cpython", return_value=self.root / "cpython.tar"
            )
        )

    def make_archive(self, tmp, directory):
        files = self.root / directory
        files.mkdir(exist_ok=True)
        (files / "library.dll").write_bytes(b"fixture")
        with tmp.open("wb") as fh:
            build.create_tar_from_directory(fh, files, directory)

    def run_build(self, *args, python="3.14", options="pgo"):
        argv = [
            "build.py",
            "--target-triple",
            "x86_64-pc-windows-msvc",
            "--python",
            f"cpython-{python}",
            "--sh",
            "sh.exe",
            "--options",
            options,
            *args,
        ]
        with mock.patch.object(sys, "argv", argv):
            build.main()

    def test_local_archive_names_and_reuse(self):
        self.run_build()
        self.run_build()
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (1, 1))
        paths = self.cpython.call_args.kwargs
        target = "x86_64-pc-windows-msvc"
        self.assertEqual(
            paths["openssl_archive"],
            build.BUILD / f"openssl-3.5-{target}-pgo-no-uplink-v143-14.4.tar",
        )
        self.assertEqual(
            paths["libffi_archive"],
            build.BUILD
            / f"libffi-{build.DOWNLOADS['libffi']['version']}-{target}-pgo-v143-14.4.tar",
        )
        self.assertFalse(paths["check_libffi_variant"])
        self.assertFalse(self.ffi.call_args.kwargs["check_variant"])
        self.run_build(python="3.11")
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (2, 1))
        self.assertTrue(self.ssl.call_args.kwargs["with_uplink"])
        self.assertEqual(
            self.cpython.call_args.kwargs["openssl_archive"],
            build.BUILD / f"openssl-3.5-{target}-pgo-uplink-v143-14.4.tar",
        )
        self.run_build(options="freethreaded+debug")
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (3, 2))
        self.run_build(python="3.16")
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (4, 3))
        self.assertTrue(
            self.cpython.call_args.kwargs["libffi_archive"].name.endswith(
                "-v145-14.5.tar"
            )
        )

    def test_produce_restore_and_fallback(self):
        consumer = self.root / "consumer"
        consumer.mkdir()
        for dep in ("openssl", "libffi"):
            producer = self.root / f"producer-{dep}"
            self.run_build("--dependency-dir", str(producer), "--dependency", dep)
            self.assertEqual(list(producer.iterdir()), [producer / f"{dep}.tar"])
            shutil.copy(producer / f"{dep}.tar", consumer)
        self.cpython.assert_not_called()
        self.assertTrue(self.ffi.call_args.kwargs["check_variant"])

        # A different minor and build type can use the same graph variants.
        self.run_build(
            "--dependency-dir",
            str(consumer),
            python="3.13",
            options="freethreaded+debug",
        )
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (1, 1))
        paths = self.cpython.call_args.kwargs
        self.assertTrue(paths["check_libffi_variant"])
        for dep in ("openssl", "libffi"):
            archive = paths[f"{dep}_archive"]
            self.assertEqual(archive, consumer / f"{dep}.tar")
            with tarfile.open(archive) as tf:
                self.assertEqual(
                    tf.extractfile(f"{dep}/library.dll").read(), b"fixture"
                )

        (consumer / "libffi.tar").unlink()
        self.run_build("--dependency-dir", str(consumer))
        self.assertEqual((self.ssl.call_count, self.ffi.call_count), (1, 2))

    def test_shared_libffi_script_allowlist(self):
        script = self.root / "prepare_libffi.bat"
        self.assertEqual(len(build.LIBFFI_PREPARE_HASHES), 2)
        for digest in build.LIBFFI_PREPARE_HASHES:
            with mock.patch.object(build, "hash_path", return_value=digest):
                build.check_libffi_script("cpython-3.11", script)
                build.check_libffi_script("cpython-3.16", script)

        script.write_bytes(b"changed")
        for python in ("cpython-3.11", "cpython-3.16", "cpython-3.17"):
            with self.assertRaisesRegex(ValueError, "LIBFFI_PREPARE_HASHES"):
                build.check_libffi_script(python, script)

    def test_failure_does_not_publish_partial_archive(self):
        def fail(python, arch, sh, vs, vc, tmp, **kw):
            tmp.write_bytes(b"partial")
            raise RuntimeError("failed")

        self.ffi.side_effect = fail
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.run_build("--dependency-dir", str(self.root), "--dependency", "libffi")
        self.assertFalse((self.root / "libffi.tar").exists())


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

    def test_single_build_requires_both_producers(self):
        default = self.matrix()
        jobs = default["windows-jobs"]
        self.assertEqual(
            set(jobs),
            {
                "crate-windows-x86_64",
                "openssl-x86_64-v143-standard",
                "libffi-x86_64-v143",
                "build-x86_64-v143-standard",
            },
        )
        self.assertEqual(
            jobs["build-x86_64-v143-standard"],
            [
                {
                    **row,
                    "openssl_artifact_name": "windows-dependency-openssl-x86_64-v143-standard",
                    "libffi_artifact_name": "windows-dependency-libffi-x86_64-v143",
                }
                for row in self.matrix(mode="all")["python-build"]["include"]
            ],
        )
        for labels in ("platform:linux", "python:3.10", "ci:skip"):
            self.assertEqual(self.matrix(labels)["windows-jobs"], {})
        dry_run = self.matrix("ci:dry-run,python:all")["windows-jobs"]
        self.assertTrue(dry_run)
        self.assertEqual(set(dry_run), set(self.matrix("python:all")["windows-jobs"]))
        for name, rows in dry_run.items():
            if not name.startswith("crate-"):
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

    def test_partial_plans_preserve_dependency_edges(self):
        full = self.matrix("ci:all-targets")["windows-graph"]
        for labels in (
            "",
            "python:3.16",
            "ci:dry-run,python:all",
            "arch:all,build:all",
        ):
            with self.subTest(labels=labels):
                partial = self.matrix(labels)["windows-graph"]
                self.assertTrue(partial)
                for name, job in partial.items():
                    self.assertEqual(job, full[name])

    def test_one_producer_per_selected_variant(self):
        result = self.matrix("python:3.11,python:3.12,python:3.13,build:all")
        jobs = result["windows-jobs"]
        self.assertCountEqual(
            [name for name in jobs if name.startswith(("openssl-", "libffi-"))],
            [
                "openssl-x86_64-v143-standard",
                "openssl-x86_64-v143-uplink",
                "libffi-x86_64-v143",
            ],
        )
        for variant in ("standard", "uplink"):
            job = result["windows-graph"][f"build-x86_64-v143-{variant}"]
            self.assertIn("libffi-x86_64-v143", job["dependencies"])

    def test_reduced_matrix(self):
        jobs = self.matrix("platform:windows,arch:all,build:all")["windows-jobs"]
        self.assertEqual(len(jobs), 2 + 6 + 3)
        for arch in ("i686", "x86_64", "aarch64"):
            rows = jobs[f"build-{arch}-v143-standard"]
            self.assertEqual({row["python"] for row in rows}, {"3.14"})
            self.assertCountEqual(
                [row["build_options"] for row in rows],
                ["debug", "pgo", "freethreaded+debug", "freethreaded+pgo"],
            )
            for name in (f"libffi-{arch}-v143", f"openssl-{arch}-v143-standard"):
                self.assertEqual(len(jobs[name]), 1)

    def test_full_matrix(self):
        labels = "platform:windows,arch:all,python:all,build:all"
        result = self.matrix(labels)
        jobs = result["windows-jobs"]
        graph = result["windows-graph"]
        self.assertEqual(set(jobs), set(graph))
        self.assertEqual(sum(name.startswith("openssl-") for name in jobs), 7)
        self.assertEqual(
            {name for name in jobs if name.startswith("libffi-")},
            {
                "libffi-i686-v143",
                "libffi-aarch64-v143",
                "libffi-x86_64-v143",
                "libffi-x86_64-v145",
            },
        )

        builds = []
        groups = set()
        for name, rows in jobs.items():
            job = graph[name]
            if job["kind"] != "cpython":
                self.assertEqual(len(rows), 1)
                self.assertEqual(job["dependencies"], [])
                continue
            crate, ssl, ffi = job["dependencies"]
            self.assertNotIn((crate, ssl, ffi), groups)
            groups.add((crate, ssl, ffi))
            for row in rows:
                self.assertEqual(crate, row["crate_artifact_name"])
                uplink = build.openssl_with_uplink(f"cpython-{row['python']}")
                self.assertTrue(ssl.endswith("-uplink" if uplink else "-standard"))
                arch = row["target_triple"].removesuffix("-pc-windows-msvc")
                self.assertEqual(ffi, f"libffi-{arch}-{row['platform_toolset']}")
                for key, dep in ((ssl, "openssl"), (ffi, "libffi")):
                    producer = jobs[key][0]
                    self.assertEqual(graph[key]["kind"], dep)
                    field = f"{dep}_artifact_name"
                    self.assertEqual(producer[field], f"windows-dependency-{key}")
                    self.assertEqual(row[field], producer[field])
                    for field in (
                        "target_triple",
                        "runner",
                        "vs_version",
                        "platform_toolset",
                        "vc_tools_version",
                    ):
                        self.assertEqual(producer[field], row[field])
                builds.append(
                    {
                        k: v
                        for k, v in row.items()
                        if k not in ("openssl_artifact_name", "libffi_artifact_name")
                    }
                )
        self.assertCountEqual(
            builds, self.matrix(labels, mode="all")["python-build"]["include"]
        )

    def test_dependency_artifacts(self):
        consumer = astral_yaml.loads(
            (ACTIONS / "windows-cpython/action.yml").read_text()
        )["runs"]["steps"]
        steps = {step.get("name"): step for step in consumer}
        self.assertFalse(
            any("install-cygwin.ps1" in step.get("run", "") for step in consumer)
        )
        for dep, display in (("openssl", "OpenSSL"), ("libffi", "libffi")):
            producer = astral_yaml.loads(
                (ACTIONS / f"windows-{dep}/action.yml").read_text()
            )["runs"]["steps"]
            self.assertFalse(
                any(
                    step.get("uses", "").startswith("actions/cache@")
                    for step in producer + consumer
                )
            )
            commands = [step["run"] for step in producer if "run" in step]
            self.assertEqual(
                any("install-cygwin.ps1" in cmd for cmd in commands), dep == "libffi"
            )
            self.assertEqual(sum(f"--dependency {dep}" in cmd for cmd in commands), 1)
            (upload,) = [
                step
                for step in producer
                if step.get("uses", "").startswith("actions/upload-artifact@")
            ]
            self.assertEqual(upload["with"]["path"], f"build/dependencies/{dep}.tar")
            self.assertTrue(upload["with"]["overwrite"])
            self.assertEqual(upload["with"]["if-no-files-found"], "error")
            step = steps[f"Download {display}"]
            self.assertTrue(step["uses"].startswith("actions/download-artifact@"))
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("pattern", step["with"])
            self.assertEqual(step["with"]["digest-mismatch"], "error")
            self.assertNotIn("run-id", step["with"])
            self.assertNotIn("github-token", step["with"])
            self.assertEqual(step["with"]["path"], "build/dependencies")
            expected = "${{ fromJSON(env.WINDOWS_MATRIX)." + dep + "_artifact_name }}"
            self.assertEqual(upload["with"]["name"], expected)
            self.assertEqual(step["with"]["name"], expected)

    def test_windows_workflow(self):
        dag = astral_yaml.loads(WORKFLOW.read_text())
        self.assertEqual(dag["permissions"], {})
        workflow = dag["jobs"]
        self.assertEqual(
            workflow["openssl-x86_64-v143-standard"]["name"],
            "openssl / x86_64 / v143 / standard",
        )
        self.assertEqual(
            workflow["openssl-i686-v143-uplink"]["name"],
            "openssl / i686 / v143 / uplink",
        )
        self.assertEqual(
            workflow["libffi-aarch64-v143"]["name"], "libffi / aarch64 / v143"
        )
        planner = workflow["generate-matrix"]
        (plan,) = planner["steps"]
        self.assertEqual(plan["uses"], "$/.github/actions/windows-plan")
        self.assertEqual(planner["outputs"]["plan"], "${{ steps.plan.outputs.plan }}")
        self.assertEqual(plan["id"], "plan")
        graph = self.matrix("ci:all-targets")["windows-graph"]
        self.assertEqual(set(workflow), {"generate-matrix", *graph})
        for name, spec in graph.items():
            task = spec["kind"]
            job = workflow[name]
            selector = f"fromJSON(needs.generate-matrix.outputs.plan).{name}"
            self.assertEqual(
                job["strategy"]["matrix"]["include"], "${{ " + selector + " }}"
            )
            # A plain condition preserves Actions' implicit success() check on every need.
            self.assertEqual(job["if"], f"{selector}[0] != null")
            self.assertEqual(job["runs-on"], "${{ matrix.runner }}")
            if task == "cpython":
                self.assertEqual(
                    job["needs"],
                    ["generate-matrix", *spec["dependencies"]],
                )
                self.assertEqual(
                    job["permissions"], {"id-token": "write", "attestations": "write"}
                )
            else:
                self.assertEqual(job["needs"], "generate-matrix")
                self.assertNotIn("permissions", job)
            (execute,) = job["steps"]
            self.assertEqual(execute["uses"], f"$/.github/actions/windows-{task}")
            self.assertEqual(execute["env"]["WINDOWS_MATRIX"], "${{ toJSON(matrix) }}")
            self.assertNotIn("continue-on-error", job)
            if task in ("openssl", "libffi"):
                self.assertEqual(execute["if"], "${{ ! matrix.dry-run }}")
            if task != "crate":
                self.assertFalse(job["strategy"]["fail-fast"])

    def test_windows_actions(self):
        for task in ("plan", "crate", "openssl", "libffi", "cpython"):
            action = astral_yaml.loads(
                (ACTIONS / f"windows-{task}/action.yml").read_text()
            )
            self.assertEqual(action["runs"]["using"], "composite")
            steps = action["runs"]["steps"]
            for step in steps:
                if "run" in step:
                    self.assertIn("shell", step)
            if task == "plan":
                self.assertEqual(
                    action["outputs"]["plan"]["value"],
                    "${{ steps.set-matrix.outputs.plan }}",
                )
                commands = [step["run"] for step in steps if "run" in step]
                self.assertEqual(
                    commands[0], "uv run scripts/generate-windows-workflow.py --check"
                )

    def test_generate_windows_workflow(self):
        # Generate from scratch outside the checkout, then simulate a stale
        # header to ensure --check covers the whole file and never rewrites it.
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for name in (
                "scripts/generate-windows-workflow.py",
                "ci-matrix.py",
                "ci-defaults.yaml",
                "ci-runners.yaml",
                "ci-targets.yaml",
            ):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            target = root / ".github/workflows/windows.yml"
            target.parent.mkdir(parents=True)
            command = ["uv", "run", "scripts/generate-windows-workflow.py"]
            subprocess.run(command, cwd=root, check=True)
            self.assertEqual(target.read_text(), WORKFLOW.read_text())
            subprocess.run([*command, "--check"], cwd=root, check=True)
            stale = "# stale\n" + target.read_text()
            target.write_text(stale)
            result = subprocess.run(
                [*command, "--check"], cwd=root, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("-# stale", result.stderr)
            self.assertEqual(target.read_text(), stale)
