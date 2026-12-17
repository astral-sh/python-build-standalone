# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Regenerate the Windows jobs below the hand-written jobs in windows.yml."""

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

import astral_yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/windows.yml"
MARKER = "  # BEGIN GENERATED JOBS\n"


def render_job(name: str, needs: list[str]) -> str:
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*", name):
        raise ValueError(f"Invalid Actions job ID: {name}")
    rows = f"fromJSON(needs.generate-matrix.outputs.plan).{name}"
    lines = [f"  {name}:"]
    if needs:
        crate = needs[0]
        worker = "build"
        lines.extend(
            [
                f"    needs: [generate-matrix, {', '.join(needs)}]",
                "    if: >-",
                f"      ${{{{ !cancelled() && needs.{crate}.result == 'success' &&",
                f"          {rows}[0] != null }}}}",
            ]
        )
    else:
        worker = "crate" if name.startswith("crate-") else "dependency"
        lines.extend(["    needs: generate-matrix", f"    if: {rows}[0] != null"])
    lines.extend([f"    name: *{worker}-name", "    runs-on: ${{ matrix.runner }}"])
    if worker == "build":
        lines.extend(["    timeout-minutes: 90", "    permissions: *build-permissions"])
    elif worker == "dependency":
        lines.append("    continue-on-error: true")
    lines.append("    strategy:")
    if worker != "crate":
        lines.append("      fail-fast: false")
    lines.extend(["      matrix:", f"        include: ${{{{ {rows} }}}}"])
    if worker != "crate":
        lines.append(f"    env: *{worker}-env")
    lines.append(f"    steps: *{worker}-steps")
    return "\n".join(lines) + "\n"


def render_workflow(original: str, graph: dict[str, list[str]]) -> str:
    # Check the hand-written jobs' edges, but preserve the source verbatim,
    # including action SHAs, version comments and YAML anchors.
    header, marker, _ = original.partition(MARKER)
    if not marker:
        raise ValueError(f"Missing {MARKER.strip()} in {WORKFLOW.name}")
    jobs = astral_yaml.loads(header)["jobs"]
    for name, job in jobs.items():
        if name == "generate-matrix":
            continue
        if name not in graph:
            raise ValueError(
                f"Hand-written job {name} is no longer in the Windows graph"
            )
        needs = ["generate-matrix", *graph[name]] if graph[name] else "generate-matrix"
        if job["needs"] != needs:
            raise ValueError(f"Hand-written job {name} should have needs: {needs}")

    generated = "\n".join(
        render_job(name, needs) for name, needs in graph.items() if name not in jobs
    )
    return (
        header
        + marker
        + "  # Do not edit below this line. Run uv run scripts/generate-windows-workflow.py\n\n"
        + generated
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Show stale YAML without writing"
    )
    args = parser.parse_args()
    # No event or labels: declare every supported Windows configuration, even if
    # a particular PR selects only a single CPython row or a forced crate build.
    matrix = subprocess.check_output(
        [
            "uv",
            "run",
            "ci-matrix.py",
            "--platform",
            "windows",
            "--matrix-type",
            "windows-jobs",
            "--force-crate-build",
        ],
        cwd=ROOT,
    )
    graph = json.loads(matrix)["windows-graph"]
    original = WORKFLOW.read_text()
    updated = render_workflow(original, graph)
    if updated == original:
        return 0
    if args.check:
        sys.stderr.writelines(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=f"checked-in {WORKFLOW.name}",
                tofile=f"generated {WORKFLOW.name}",
            )
        )
        return 1
    WORKFLOW.write_text(updated)
    return 0


if __name__ == "__main__":
    sys.exit(main())
