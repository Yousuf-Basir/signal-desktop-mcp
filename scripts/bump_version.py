#!/usr/bin/env python3
"""Keep the Signal Desktop MCP version in sync everywhere it appears.

`VERSION` at the repo root is the single source of truth. Every other
occurrence is derived from it and must never be edited by hand.

Why this exists: plugin hosts cache an installed plugin by version. If the
version does not change, edits to the skill, runtime, or MCP server will not
reach an already-installed copy — the host keeps serving the cached one. So a
release is only real once the version moves, in every manifest at once.

Usage:

    python scripts/bump_version.py                 # bump patch, sync everywhere
    python scripts/bump_version.py --part minor    # bump minor
    python scripts/bump_version.py --set 1.0.0     # set an exact version
    python scripts/bump_version.py --sync          # rewrite targets from VERSION
    python scripts/bump_version.py --check         # verify agreement, change nothing

`--check` exits non-zero when anything disagrees. CI and the pre-commit hook
both rely on that.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = REPO_ROOT / "VERSION"

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class Target:
    """One place a version string is mirrored into."""

    path: Path
    pattern: re.Pattern[str]
    label: str

    def read(self) -> str | None:
        if not self.path.exists():
            return None
        match = self.pattern.search(self.path.read_text(encoding="utf-8"))
        return match.group("version") if match else None

    def write(self, version: str) -> bool:
        """Rewrite the version in place. Returns True if the file changed."""
        original = self.path.read_text(encoding="utf-8")
        updated, count = self.pattern.subn(
            lambda m: m.group(0).replace(m.group("version"), version), original, count=1
        )
        if count != 1:
            raise SystemExit(f"error: no version match in {self.rel} — pattern is stale")
        if updated == original:
            return False
        self.path.write_text(updated, encoding="utf-8", newline="")
        if self.path.suffix == ".json":
            # A bad regex edit must never leave broken JSON behind.
            try:
                json.loads(updated)
            except json.JSONDecodeError as exc:
                self.path.write_text(original, encoding="utf-8", newline="")
                raise SystemExit(f"error: edit broke JSON in {self.rel} ({exc}); reverted")
        return True

    @property
    def rel(self) -> str:
        return self.path.relative_to(REPO_ROOT).as_posix()


# Every mirror of the version. Add a line here when a new host manifest lands.
TARGETS: tuple[Target, ...] = (
    Target(
        REPO_ROOT / ".claude-plugin" / "marketplace.json",
        re.compile(r'"version"\s*:\s*"(?P<version>\d+\.\d+\.\d+)"'),
        "Claude marketplace entry",
    ),
    Target(
        REPO_ROOT / "plugins" / "signal-desktop-mcp" / ".claude-plugin" / "plugin.json",
        re.compile(r'"version"\s*:\s*"(?P<version>\d+\.\d+\.\d+)"'),
        "Claude plugin manifest",
    ),
    Target(
        REPO_ROOT / "plugins" / "signal-desktop-mcp" / ".codex-plugin" / "plugin.json",
        re.compile(r'"version"\s*:\s*"(?P<version>\d+\.\d+\.\d+)"'),
        "Codex plugin manifest",
    ),
    Target(
        REPO_ROOT / "plugins" / "signal-desktop-mcp" / "mcp" / "server.py",
        re.compile(r'"serverInfo".*?"version"\s*:\s*"(?P<version>\d+\.\d+\.\d+)"'),
        "MCP serverInfo",
    ),
)


def read_version() -> str:
    if not VERSION_FILE.exists():
        raise SystemExit("error: VERSION file is missing at the repo root")
    version = VERSION_FILE.read_text(encoding="utf-8").strip()
    if not SEMVER.match(version):
        raise SystemExit(f"error: VERSION contains {version!r}, expected MAJOR.MINOR.PATCH")
    return version


def write_version(version: str) -> None:
    VERSION_FILE.write_text(version + "\n", encoding="utf-8", newline="")


def bump(version: str, part: str) -> str:
    major, minor, patch = (int(n) for n in SEMVER.match(version).groups())
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def check() -> int:
    version = read_version()
    problems = []
    for target in TARGETS:
        found = target.read()
        if found is None:
            problems.append(f"  {target.rel}: no version found ({target.label})")
        elif found != version:
            problems.append(f"  {target.rel}: {found} != {version} ({target.label})")

    if problems:
        print(f"Version drift against VERSION ({version}):", file=sys.stderr)
        print("\n".join(problems), file=sys.stderr)
        print("\nRun: python scripts/bump_version.py --sync", file=sys.stderr)
        return 1

    print(f"All {len(TARGETS)} version references agree: {version}")
    return 0


def sync(version: str) -> list[str]:
    return [target.rel for target in TARGETS if target.write(version)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--part", choices=("major", "minor", "patch"), help="which component to bump (default: patch)")
    group.add_argument("--set", dest="exact", metavar="X.Y.Z", help="set an exact version")
    group.add_argument("--sync", action="store_true", help="rewrite targets from VERSION without bumping")
    group.add_argument("--check", action="store_true", help="verify every reference agrees; change nothing")
    parser.add_argument("--quiet", action="store_true", help="print only the resulting version")
    args = parser.parse_args()

    if args.check:
        return check()

    current = read_version()

    if args.sync:
        new_version = current
    elif args.exact:
        if not SEMVER.match(args.exact):
            raise SystemExit(f"error: {args.exact!r} is not MAJOR.MINOR.PATCH")
        new_version = args.exact
    else:
        new_version = bump(current, args.part or "patch")

    if new_version != current:
        write_version(new_version)

    changed = sync(new_version)

    if args.quiet:
        print(new_version)
        return 0

    if new_version == current and not changed:
        print(f"Already consistent at {new_version}; nothing to do.")
        return 0

    verb = "Synced" if new_version == current else f"Bumped {current} ->"
    print(f"{verb} {new_version}")
    for rel in changed:
        print(f"  updated {rel}")
    if new_version != current:
        print("  updated VERSION")
    return 0


if __name__ == "__main__":
    sys.exit(main())
