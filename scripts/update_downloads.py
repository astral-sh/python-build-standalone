# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "packaging>=24",
# ]
#
# [tool.uv]
# require-build-hashes = true
# preview-features = ["build-dependency-hashes"]
# ///

"""Find and optionally apply updates to pythonbuild/downloads.json.

From the repository root, run ``uv run scripts/update_downloads.py`` to list
possible updates. Pass one or more package names and ``--write`` to download
those artifacts, calculate their metadata, and update the download table.

Version discovery is intentionally configured per package. Many dependencies
have a release-series constraint or an artifact URL that cannot be inferred
safely from the URL currently recorded in the download table.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import csv
import dataclasses
import hashlib
import html.parser
import io
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Protocol, cast

from packaging.version import InvalidVersion, Version

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOWNLOADS_PATH = ROOT / "pythonbuild" / "downloads.json"
DISTTESTS_PATH = ROOT / "pythonbuild" / "disttests" / "__init__.py"
DEFAULT_STAGING_DIR = ROOT / "build" / "download-updates"
MIRROR_BASE_URL = "https://astral-sh.github.io/mirror/files/"
USER_AGENT = "python-build-standalone update-downloads"


@dataclasses.dataclass(frozen=True)
class Release:
    version: str
    url: str


class Discovery(Protocol):
    def releases(self, client: HttpClient) -> Iterable[Release]: ...


@dataclasses.dataclass(frozen=True)
class Policy:
    discovery: Discovery
    series_components: int = 0
    allow_prereleases: bool = False
    mirrored: bool = False
    note: str | None = None
    version_parser: Callable[[str], Version] = Version

    def accepts(self, candidate: Version, current: Version) -> bool:
        if candidate <= current:
            return False
        if candidate.is_prerelease and not self.allow_prereleases:
            return False
        if self.series_components:
            count = self.series_components
            return candidate.release[:count] == current.release[:count]
        return True


@dataclasses.dataclass(frozen=True)
class CheckResult:
    package: str
    current_version: str
    release: Release | None = None
    error: str | None = None


def resolve_github_token() -> str | None:
    """Use an explicit token or the CLI's credentials for public GitHub."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    try:
        token = subprocess.check_output(
            ["gh", "auth", "token", "--hostname", "github.com"],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return token.strip() or None


class HttpClient:
    def __init__(self, github_token: str | None = None) -> None:
        self.github_token = github_token

    def open(self, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        if self.github_token and urllib.parse.urlparse(url).netloc == "api.github.com":
            headers["Authorization"] = f"Bearer {self.github_token}"
        request = urllib.request.Request(url, headers=headers)
        return urllib.request.urlopen(request, timeout=60)

    def text(self, url: str) -> str:
        with self.open(url) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return cast(str, response.read().decode(charset, errors="replace"))

    def json(self, url: str) -> Any:
        return json.loads(self.text(url))


class _LinkParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href:
            self.links.append(href)


@dataclasses.dataclass(frozen=True)
class HtmlDiscovery:
    """Discover versions from links in a directory or release page."""

    index_url: str
    link_pattern: str
    artifact_url: str | None = None
    version_transform: Callable[[str], str] = lambda value: value

    def releases(self, client: HttpClient) -> Iterable[Release]:
        parser = _LinkParser()
        parser.feed(client.text(self.index_url))
        pattern = re.compile(self.link_pattern)
        for href in parser.links:
            match = pattern.search(urllib.parse.unquote(href))
            if not match:
                continue
            version = self.version_transform(match.group("version"))
            url = (
                self.artifact_url.format(version=version)
                if self.artifact_url
                else urllib.parse.urljoin(self.index_url, href)
            )
            yield Release(version, url)


@dataclasses.dataclass(frozen=True)
class GitHubReleaseDiscovery:
    """Discover release artifacts using the GitHub releases API."""

    repository: str
    tag_pattern: str
    artifact_name: str | None = None
    artifact_url: str | None = None
    version_transform: Callable[[str], str] = lambda value: value

    def releases(self, client: HttpClient) -> Iterable[Release]:
        url = f"https://api.github.com/repos/{self.repository}/releases?per_page=100"
        pattern = re.compile(self.tag_pattern)
        for item in client.json(url):
            if item.get("draft"):
                continue
            match = pattern.fullmatch(item["tag_name"])
            if not match:
                continue
            version = self.version_transform(match.group("version"))
            if self.artifact_name:
                expected = self.artifact_name.format(version=version)
                asset_url = next(
                    (
                        asset["browser_download_url"]
                        for asset in item.get("assets", [])
                        if asset["name"] == expected
                    ),
                    None,
                )
                if not asset_url:
                    continue
            elif self.artifact_url:
                asset_url = self.artifact_url.format(
                    version=version, tag=item["tag_name"]
                )
            else:
                raise ValueError("GitHub discovery needs an artifact name or URL")
            yield Release(version, asset_url)


@dataclasses.dataclass(frozen=True)
class GitLabReleaseDiscovery:
    """Discover named release assets from a GitLab project."""

    project_id: int
    artifact_name: str

    def releases(self, client: HttpClient) -> Iterable[Release]:
        url = (
            f"https://gitlab.freedesktop.org/api/v4/projects/{self.project_id}"
            "/releases?per_page=100"
        )
        for item in client.json(url):
            version = item["tag_name"]
            expected = self.artifact_name.format(version=version)
            for link in item["assets"]["links"]:
                if link["name"] == expected:
                    yield Release(version, link["direct_asset_url"])
                    break


@dataclasses.dataclass(frozen=True)
class PyPIDiscovery:
    project: str
    filename_pattern: str

    def releases(self, client: HttpClient) -> Iterable[Release]:
        data = client.json(f"https://pypi.org/pypi/{self.project}/json")
        pattern = re.compile(self.filename_pattern)
        for version, files in data["releases"].items():
            for file_data in files:
                if pattern.fullmatch(file_data["filename"]):
                    yield Release(version, file_data["url"])
                    break


def sqlite_actual_version(version: str) -> str:
    """Decode SQLite's 3XXYYZZ artifact version into a dotted version."""
    if not re.fullmatch(r"3[0-9]{6}", version):
        raise ValueError(f"invalid SQLite artifact version: {version!r}")
    return f"3.{int(version[1:3])}.{int(version[3:5])}.{int(version[5:7])}"


class _SQLiteProductParser(html.parser.HTMLParser):
    def __init__(self, index_url: str) -> None:
        super().__init__()
        self.index_url = index_url
        self.releases: list[Release] = []

    def handle_comment(self, data: str) -> None:
        if not data.startswith(" Download product data for scripts to read"):
            return
        for row in csv.reader(io.StringIO(data)):
            if len(row) < 3 or row[0] != "PRODUCT" or row[1] == "VERSION":
                continue
            version = row[1]
            match = re.fullmatch(
                r"[0-9]{4}/sqlite-autoconf-(?P<version>3[0-9]{6})\.tar\.gz",
                row[2],
            )
            if not match:
                continue
            encoded_version = match.group("version")
            actual_version = sqlite_actual_version(encoded_version)
            # SQLite omits the trailing zero in its human-readable version.
            try:
                matches_version = Version(version) == Version(actual_version)
            except InvalidVersion:
                continue
            if not matches_version:
                continue
            self.releases.append(
                Release(encoded_version, urllib.parse.urljoin(self.index_url, row[2]))
            )


@dataclasses.dataclass(frozen=True)
class SQLiteDiscovery:
    """Discover the autoconf archive from SQLite's download product data."""

    index_url: str = "https://www.sqlite.org/download.html"

    def releases(self, client: HttpClient) -> Iterable[Release]:
        parser = _SQLiteProductParser(self.index_url)
        parser.feed(client.text(self.index_url))
        parser.close()
        return parser.releases


def html_policy(
    index_url: str,
    link_pattern: str,
    *,
    artifact_url: str | None = None,
    series: int = 0,
    mirrored: bool = False,
    allow_prereleases: bool = False,
    version_transform: Callable[[str], str] = lambda value: value,
    version_parser: Callable[[str], Version] = Version,
) -> Policy:
    return Policy(
        HtmlDiscovery(index_url, link_pattern, artifact_url, version_transform),
        series_components=series,
        allow_prereleases=allow_prereleases,
        mirrored=mirrored,
        version_parser=version_parser,
    )


def github_policy(
    repository: str,
    tag_pattern: str,
    *,
    artifact_name: str | None = None,
    artifact_url: str | None = None,
    series: int = 0,
    mirrored: bool = False,
    version_transform: Callable[[str], str] = lambda value: value,
) -> Policy:
    return Policy(
        GitHubReleaseDiscovery(
            repository,
            tag_pattern,
            artifact_name,
            artifact_url,
            version_transform,
        ),
        series_components=series,
        mirrored=mirrored,
    )


def gnu_policy(name: str, extension: str, *, series: int = 0) -> Policy:
    return html_policy(
        f"https://ftp.gnu.org/gnu/{name}/",
        rf"(?:^|/){re.escape(name)}-(?P<version>[0-9]+(?:\.[0-9]+)*)"
        rf"\.{re.escape(extension)}$",
        series=series,
        mirrored=True,
    )


def cpython_policy(series: str, allow_prereleases: bool = False) -> Policy:
    escaped = re.escape(series)
    if allow_prereleases:
        return html_policy(
            f"https://www.python.org/ftp/python/{series}.0/",
            rf"^Python-(?P<version>{escaped}\.0"
            rf"(?:a[0-9]+|b[0-9]+|rc[0-9]+)?)\.tar\.xz$",
            series=2,
            allow_prereleases=True,
        )
    return html_policy(
        "https://www.python.org/ftp/python/",
        rf"^(?P<version>{escaped}\.[0-9]+)/$",
        artifact_url="https://www.python.org/ftp/python/{version}/Python-{version}.tar.xz",
        series=2,
    )


def xorg_policy(category: str, name: str, extension: str = "tar.gz") -> Policy:
    return html_policy(
        f"https://www.x.org/releases/individual/{category}/",
        rf"(?:^|/){re.escape(name)}-(?P<version>[0-9][0-9A-Za-z.+-]*)"
        rf"\.{re.escape(extension)}$",
    )


POLICIES: dict[str, Policy] = {
    "autoconf": gnu_policy("autoconf", "tar.gz"),
    "bzip2": html_policy(
        "https://sourceware.org/pub/bzip2/",
        r"(?:^|/)bzip2-(?P<version>[0-9][0-9A-Za-z.+-]*)\.tar\.gz$",
        mirrored=True,
    ),
    "cpython-3.11": cpython_policy("3.11"),
    "cpython-3.12": cpython_policy("3.12"),
    "cpython-3.13": cpython_policy("3.13"),
    "cpython-3.14": cpython_policy("3.14"),
    "cpython-3.15": cpython_policy("3.15", allow_prereleases=True),
    "cpython-3.16": cpython_policy("3.16", allow_prereleases=True),
    "expat": github_policy(
        "libexpat/libexpat",
        r"R_(?P<version>[0-9_]+)",
        artifact_name="expat-{version}.tar.xz",
        version_transform=lambda value: value.replace("_", "."),
    ),
    "fontconfig": Policy(GitLabReleaseDiscovery(890, "fontconfig-{version}.tar.xz")),
    "freetype": html_policy(
        "https://download.savannah.gnu.org/releases/freetype/",
        r"(?:^|/)freetype-(?P<version>[0-9]+(?:\.[0-9]+)*)\.tar\.xz$",
    ),
    "gperf": gnu_policy("gperf", "tar.gz"),
    "libedit": html_policy(
        "https://thrysoee.dk/editline/",
        r"(?:^|/)libedit-(?P<version>[0-9][0-9A-Za-z.+-]*)\.tar\.gz$",
        version_parser=lambda value: Version(value.replace("-", ".")),
    ),
    "libffi": github_policy(
        "libffi/libffi",
        r"v(?P<version>[0-9.]+)",
        artifact_name="libffi-{version}.tar.gz",
    ),
    "libpthread-stubs": xorg_policy("lib", "libpthread-stubs"),
    "libX11": xorg_policy("lib", "libX11"),
    "libXau": xorg_policy("lib", "libXau"),
    "libXft": xorg_policy("lib", "libXft", "tar.xz"),
    "libXrender": xorg_policy("lib", "libXrender", "tar.xz"),
    "libxcb": html_policy(
        "https://xcb.freedesktop.org/dist/",
        r"(?:^|/)libxcb-(?P<version>[0-9][0-9A-Za-z.+-]*)\.tar\.gz$",
    ),
    "m4": gnu_policy("m4", "tar.xz"),
    "mpdecimal": html_policy(
        "https://www.bytereef.org/mpdecimal/changelog.html",
        r"^#version-(?P<version>[0-9-]+)$",
        artifact_url=(
            "https://www.bytereef.org/software/mpdecimal/releases/"
            "mpdecimal-{version}.tar.gz"
        ),
        mirrored=True,
        version_transform=lambda value: value.replace("-", "."),
    ),
    "musl-static": html_policy(
        "https://musl.libc.org/",
        r"(?:^|/)musl-(?P<version>[0-9]+\.[0-9]+\.[0-9]+)\.tar\.gz$",
    ),
    "ncurses": gnu_policy("ncurses", "tar.gz"),
    "openssl-3.5": github_policy(
        "openssl/openssl",
        r"openssl-(?P<version>3\.5\.[0-9]+)",
        artifact_name="openssl-{version}.tar.gz",
        series=2,
    ),
    "nasm-windows-bin": html_policy(
        "https://www.nasm.us/pub/nasm/releasebuilds/",
        r"^(?P<version>[0-9][0-9.]*)/$",
        artifact_url=(
            "https://www.nasm.us/pub/nasm/releasebuilds/{version}/win64/"
            "nasm-{version}-win64.zip"
        ),
        mirrored=True,
    ),
    "patchelf": github_policy(
        "NixOS/patchelf",
        r"(?P<version>[0-9.]+)",
        artifact_name="patchelf-{version}.tar.bz2",
    ),
    "pkgconf": github_policy(
        "pkgconf/pkgconf",
        r"pkgconf-(?P<version>[0-9.]+)",
        artifact_name="pkgconf-{version}.tar.xz",
    ),
    "pip": Policy(PyPIDiscovery("pip", r"pip-[0-9A-Za-z.+-]+-py3-none-any\.whl")),
    "setuptools": Policy(
        PyPIDiscovery("setuptools", r"setuptools-[0-9A-Za-z.+-]+-py3-none-any\.whl")
    ),
    "sqlite": Policy(SQLiteDiscovery()),
    "tcl": html_policy(
        "https://www.tcl-lang.org/software/tcltk/download.html",
        r"(?:^|/)tcl(?P<version>[0-9]+(?:\.[0-9]+)+(?:a[0-9]+|b[0-9]+|rc[0-9]+)?)-src\.tar\.gz$",
        artifact_url="https://prdownloads.sourceforge.net/tcl/tcl{version}-src.tar.gz",
        series=2,
    ),
    "tk": html_policy(
        "https://www.tcl-lang.org/software/tcltk/download.html",
        r"(?:^|/)tk(?P<version>[0-9]+(?:\.[0-9]+)+(?:a[0-9]+|b[0-9]+|rc[0-9]+)?)-src\.tar\.gz$",
        artifact_url="https://prdownloads.sourceforge.net/tcl/tk{version}-src.tar.gz",
        series=2,
    ),
    "x11-util-macros": xorg_policy("util", "util-macros"),
    "xcb-proto": html_policy(
        "https://xcb.freedesktop.org/dist/",
        r"(?:^|/)xcb-proto-(?P<version>[0-9][0-9A-Za-z.+-]*)\.tar\.xz$",
    ),
    "xorgproto": xorg_policy("proto", "xorgproto"),
    "xtrans": xorg_policy("lib", "xtrans"),
    "xz": github_policy(
        "tukaani-project/xz",
        r"v(?P<version>[0-9.]+)",
        artifact_name="xz-{version}.tar.gz",
    ),
    "zlib": github_policy(
        "madler/zlib",
        r"v(?P<version>[0-9.]+)",
        artifact_name="zlib-{version}.tar.gz",
    ),
    "zlib-ng": github_policy(
        "zlib-ng/zlib-ng",
        r"(?P<version>[0-9.]+)",
        artifact_url="https://github.com/zlib-ng/zlib-ng/archive/refs/tags/{tag}.tar.gz",
    ),
    "zstd": github_policy(
        "meta/zstd",
        r"v(?P<version>[0-9.]+)",
        artifact_name="zstd-{version}.tar.gz",
    ),
}


UNSUPPORTED: dict[str, str] = {
    "bdb": "pinned to the last Sleepycat-licensed release",
    "jom-windows-bin": "Qt's release layout needs a dedicated policy",
    "llvm-aarch64-linux": "toolchain bootstrap requires coordinated updates",
    "llvm-x86_64-linux": "toolchain bootstrap requires coordinated updates",
    "llvm-aarch64-macos": "toolchain bootstrap requires coordinated updates",
    "musl": "intentionally pinned build toolchain",
    "strawberryperl": "Windows toolchain update requires manual validation",
    "tix": "source dependency snapshot",
    "tk-windows-bin-904": "commit-pinned CPython binary dependency",
    "tk-windows-bin-8615": "commit-pinned CPython binary dependency",
    "uuid": "inactive upstream project",
    "zlib-ng-windows": "Windows dependency requires CPython project compatibility",
}


def load_downloads(path: pathlib.Path = DOWNLOADS_PATH) -> dict[str, dict[str, Any]]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"download metadata must be a dictionary in {path}")
    return value


def find_update(
    package: str,
    entry: dict[str, Any],
    policy: Policy,
    client: HttpClient,
) -> CheckResult:
    current_text = entry["version"]
    if not isinstance(current_text, str):
        return CheckResult(package, str(current_text), error="version is not a string")
    try:
        current = policy.version_parser(current_text)
        candidates: list[tuple[Version, Release]] = []
        for release in policy.discovery.releases(client):
            try:
                candidates.append((policy.version_parser(release.version), release))
            except InvalidVersion:
                continue
        if not candidates:
            raise ValueError("no parseable releases discovered")
        accepted = [item for item in candidates if policy.accepts(item[0], current)]
        selected_release = (
            max(accepted, key=lambda item: item[0])[1] if accepted else None
        )
        return CheckResult(package, current_text, selected_release)
    except Exception as exc:
        return CheckResult(package, current_text, error=str(exc))


def find_updates(
    downloads: dict[str, dict[str, Any]],
    packages: Sequence[str],
    client: HttpClient,
    workers: int,
) -> list[CheckResult]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                find_update, package, downloads[package], POLICIES[package], client
            ): package
            for package in packages
        }
        results = [
            future.result() for future in concurrent.futures.as_completed(futures)
        ]
    return sorted(results, key=lambda result: result.package.lower())


def artifact_metadata(client: HttpClient, url: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with client.open(url) as response:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def artifact_filename(url: str) -> str:
    filename = pathlib.PurePosixPath(urllib.parse.urlparse(url).path).name
    if not filename:
        raise ValueError(f"could not determine artifact filename from {url}")
    return filename


def stage_artifact(
    client: HttpClient, url: str, staging_dir: pathlib.Path
) -> tuple[pathlib.Path, int, str]:
    staging_dir.mkdir(parents=True, exist_ok=True)
    path = staging_dir / artifact_filename(url)
    temporary_path = path.with_name(f".{path.name}.part")
    digest = hashlib.sha256()
    size = 0
    try:
        with client.open(url) as response, temporary_path.open("wb") as destination:
            while chunk := response.read(1024 * 1024):
                destination.write(chunk)
                size += len(chunk)
                digest.update(chunk)
        os.replace(temporary_path, path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    return path, size, digest.hexdigest()


def stored_url(release: Release, policy: Policy, upstream_urls: bool) -> str:
    if not policy.mirrored or upstream_urls:
        return release.url
    return urllib.parse.urljoin(MIRROR_BASE_URL, artifact_filename(release.url))


def print_mirror_instructions(
    staged: dict[str, tuple[pathlib.Path, Release, str]],
) -> None:
    if not staged:
        return

    print("\nMirrored artifacts staged:", file=sys.stderr)
    for package, (path, release, sha256) in sorted(staged.items()):
        print(f"  {package}: {path}", file=sys.stderr)
        print(f"    upstream: {release.url}", file=sys.stderr)
        print(f"    sha256:   {sha256}", file=sys.stderr)

    print("\nBefore committing this update:", file=sys.stderr)
    print("1. Confirm each version and upstream URL are legitimate.", file=sys.stderr)
    print("2. Verify upstream signatures or checksums when available.", file=sys.stderr)
    print(
        "3. Copy each artifact into files/ in a checkout of "
        "https://github.com/astral-sh/mirror:",
        file=sys.stderr,
    )
    for path, release, _sha256 in sorted(staged.values()):
        filename = artifact_filename(release.url)
        print(
            f"   cp {shlex.quote(str(path))} "
            f"/path/to/mirror/files/{shlex.quote(filename)}",
            file=sys.stderr,
        )
    print("4. Commit and push the mirror change.", file=sys.stderr)
    print("5. Wait for GitHub Pages deployment, then verify:", file=sys.stderr)
    for _path, release, sha256 in sorted(staged.values()):
        mirror_url = urllib.parse.urljoin(
            MIRROR_BASE_URL, artifact_filename(release.url)
        )
        print(f"   {mirror_url}  sha256={sha256}", file=sys.stderr)


def _line_offsets(source: str) -> list[int]:
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def update_downloads(
    path: pathlib.Path,
    changes: dict[str, dict[str, Any]],
) -> None:
    downloads = load_downloads(path)
    for package, fields in changes.items():
        downloads[package].update(fields)
    path.write_text(json.dumps(downloads, indent=4) + "\n")


def update_openssl_disttest_version(
    version: str, path: pathlib.Path = DISTTESTS_PATH
) -> None:
    release = Version(version).release
    if len(release) != 3 or release[0] < 3:
        raise ValueError(f"cannot derive OpenSSL 3.x version info from {version!r}")
    wanted_version = (release[0], release[1], 0, release[2], 0)

    source = path.read_text()
    tree = ast.parse(source, filename=str(path))
    offsets = _line_offsets(source)
    matches: list[ast.expr] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not any(
            isinstance(target, ast.Name) and target.id == "wanted_version"
            for target in node.targets
        ):
            continue
        try:
            current_value = ast.literal_eval(node.value)
        except SyntaxError, ValueError:
            continue
        if (
            isinstance(current_value, tuple)
            and len(current_value) == 5
            and current_value[0] == 3
        ):
            matches.append(node.value)

    if len(matches) != 1:
        raise ValueError(
            f"expected one OpenSSL 3.x wanted_version assignment in {path}; "
            f"found {len(matches)}"
        )
    node = matches[0]
    if node.end_lineno is None or node.end_col_offset is None:
        raise ValueError(f"could not locate OpenSSL version tuple in {path}")
    start = offsets[node.lineno - 1] + node.col_offset
    end = offsets[node.end_lineno - 1] + node.end_col_offset
    path.write_text(source[:start] + repr(wanted_version) + source[end:])


def update_sqlite_disttest_version(
    version: str, path: pathlib.Path = DISTTESTS_PATH
) -> None:
    actual_version = sqlite_actual_version(version)
    wanted_version = tuple(int(part) for part in actual_version.split("."))
    if wanted_version[-1] == 0:
        wanted_version = wanted_version[:-1]

    source = path.read_text()
    tree = ast.parse(source, filename=str(path))
    matches: list[ast.expr] = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef) or function.name != "test_sqlite":
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "assertEqual"
                and len(node.args) == 2
                and isinstance(node.args[0], ast.Attribute)
                and node.args[0].attr == "sqlite_version_info"
                and isinstance(node.args[1], ast.Tuple)
            ):
                matches.append(node.args[1])

    if len(matches) != 1:
        raise ValueError(
            f"expected one SQLite version assertion in {path}; found {len(matches)}"
        )
    node = matches[0]
    if node.end_lineno is None or node.end_col_offset is None:
        raise ValueError(f"could not locate SQLite version tuple in {path}")
    offsets = _line_offsets(source)
    start = offsets[node.lineno - 1] + node.col_offset
    end = offsets[node.end_lineno - 1] + node.end_col_offset
    path.write_text(source[:start] + repr(wanted_version) + source[end:])


def validate_package_names(
    parser: argparse.ArgumentParser,
    requested: Sequence[str],
    downloads: dict[str, dict[str, Any]],
) -> list[str]:
    unknown = sorted(set(requested) - downloads.keys())
    if unknown:
        parser.error(f"unknown package(s): {', '.join(unknown)}")
    unsupported = sorted(set(requested) - POLICIES.keys())
    if unsupported:
        details = "; ".join(
            f"{name}: {UNSUPPORTED.get(name, 'no update policy')}"
            for name in unsupported
        )
        parser.error(f"cannot check package(s): {details}")
    return list(dict.fromkeys(requested))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "packages",
        nargs="*",
        metavar="PACKAGE",
        help="packages to check (default: every package with an update policy)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="download updates and modify pythonbuild/downloads.json",
    )
    parser.add_argument(
        "--upstream-urls",
        action="store_true",
        help="write upstream URLs instead of mirror URLs for mirrored packages",
    )
    parser.add_argument(
        "--staging-dir",
        type=pathlib.Path,
        default=DEFAULT_STAGING_DIR,
        help=(
            "directory for newly downloaded mirrored artifacts "
            f"(default: {DEFAULT_STAGING_DIR})"
        ),
    )
    parser.add_argument(
        "--show-unsupported",
        action="store_true",
        help="list packages that are pinned or do not yet have an update policy",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument(
        "--workers", type=int, default=8, help="concurrent update checks (default: 8)"
    )
    parser.add_argument(
        "--downloads-file",
        type=pathlib.Path,
        default=DOWNLOADS_PATH,
        help=argparse.SUPPRESS,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    downloads = load_downloads(args.downloads_file)
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.write and not args.packages:
        parser.error("--write requires at least one PACKAGE")
    if args.write:
        requested = set(args.packages)
        tcl_tk = {"tcl", "tk"}
        if requested & tcl_tk and not tcl_tk <= requested:
            parser.error("--write must select tcl and tk together")

    packages = (
        validate_package_names(parser, args.packages, downloads)
        if args.packages
        else sorted(downloads.keys() & POLICIES.keys())
    )
    client = HttpClient(resolve_github_token())
    results = find_updates(downloads, packages, client, args.workers)

    if args.json:
        output: dict[str, Any] = {
            "results": [dataclasses.asdict(result) for result in results]
        }
        if args.show_unsupported:
            output["unsupported"] = {
                name: UNSUPPORTED.get(name, "no update policy")
                for name in sorted(downloads.keys() - POLICIES.keys())
            }
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        for result in results:
            if result.error:
                print(f"{result.package}: error: {result.error}", file=sys.stderr)
            elif result.release:
                marker = " (mirrored)" if POLICIES[result.package].mirrored else ""
                print(
                    f"{result.package}: {result.current_version} -> "
                    f"{result.release.version}{marker}\n  {result.release.url}"
                )
            else:
                print(f"{result.package}: {result.current_version} (current)")
        if args.show_unsupported:
            for name in sorted(downloads.keys() - POLICIES.keys()):
                reason = UNSUPPORTED.get(name, "no update policy")
                print(f"{name}: not checked ({reason})")

    changes: dict[str, dict[str, Any]] = {}
    staged: dict[str, tuple[pathlib.Path, Release, str]] = {}
    if args.write:
        for result in results:
            if not result.release or result.error:
                continue
            print(
                f"downloading {result.package} {result.release.version}",
                file=sys.stderr,
            )
            if POLICIES[result.package].mirrored:
                path, size, sha256 = stage_artifact(
                    client, result.release.url, args.staging_dir
                )
                staged[result.package] = (path, result.release, sha256)
            else:
                size, sha256 = artifact_metadata(client, result.release.url)
            changes[result.package] = {
                "url": stored_url(
                    result.release,
                    POLICIES[result.package],
                    args.upstream_urls,
                ),
                "size": size,
                "sha256": sha256,
                "version": result.release.version,
            }
            if POLICIES[result.package].mirrored:
                changes[result.package]["upstream_url"] = result.release.url
            if result.package == "sqlite":
                changes[result.package]["actual_version"] = sqlite_actual_version(
                    result.release.version
                )
        if changes:
            update_downloads(args.downloads_file, changes)
            if "openssl-3.5" in changes:
                update_openssl_disttest_version(changes["openssl-3.5"]["version"])
            if "sqlite" in changes:
                update_sqlite_disttest_version(changes["sqlite"]["version"])
            print(
                f"updated {args.downloads_file}: {', '.join(sorted(changes))}",
                file=sys.stderr,
            )
            if "openssl-3.5" in changes:
                print(f"updated {DISTTESTS_PATH}", file=sys.stderr)
            if "sqlite" in changes:
                print(f"updated {DISTTESTS_PATH}", file=sys.stderr)
            print_mirror_instructions(staged)

    return 1 if any(result.error for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
