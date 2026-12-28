"""Compare local ignored files selected by .worktreeinclude across linked Git worktrees."""

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


class InputError(Exception):
    """The check could not establish its source of truth."""


def git(directory, *args):
    # Ignore parent Git command overrides so hooks can pass two independent checkouts.
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX"):
        env.pop(key, None)
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", directory, *args],
        capture_output=True,
        env=env,
    )
    if result.returncode:
        raise InputError(os.fsdecode(result.stderr).strip() or f"git {args[0]} failed")
    return result.stdout


def git_path(directory, arg):
    raw = git(directory, "rev-parse", "--path-format=absolute", arg)
    return Path(os.fsdecode(raw.removesuffix(b"\n"))).resolve(strict=True)


def kind(info):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        return "link"
    if stat.S_ISREG(info.st_mode):
        return "file"
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    return "special"


def inspect(root, relative):
    path = root
    for part in relative.parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return "missing", 0
        entry = kind(info)
        if entry != "directory" and path != root / relative:
            return ("link" if entry == "link" else "blocked"), 0
    return entry, info.st_size


def expected(root):
    manifest = root / ".worktreeinclude"
    if not manifest.exists() or kind(manifest.lstat()) != "file":
        raise InputError("the source checkout needs a regular .worktreeinclude file")
    flags = ("ls-files", "-z", "--others", "--ignored")
    selected = set(git(root, *flags, "--exclude-from=.worktreeinclude").split(b"\0"))
    ignored = set(git(root, *flags, "--exclude-standard").split(b"\0"))
    files = {}
    skipped = []
    for raw in sorted((selected & ignored) - {b""}):
        name = os.fsdecode(raw)
        rel = Path(name)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            raise InputError("Git returned an unexpected path")
        entry, size = inspect(root, rel)
        if entry == "file":
            files[name] = size
        elif entry == "missing":
            raise InputError(f"source changed during scan at {json.dumps(name)}; retry")
        else:
            skipped.append({"path": name, "kind": entry})
    return files, skipped


def same_content(source, target):
    with source.open("rb") as left, target.open("rb") as right:
        while True:
            chunk = left.read(1024 * 1024)
            if chunk != right.read(1024 * 1024):
                return False
            if not chunk:
                return True


def scan(source, target=None, quick=False, copies=1):
    root = git_path(source, "--show-toplevel")
    if target is not None:
        target = git_path(target, "--show-toplevel")
        if target.samefile(root):
            raise InputError("source and target resolve to the same worktree")
        if not git_path(root, "--git-common-dir").samefile(git_path(target, "--git-common-dir")):
            raise InputError("target must be a linked worktree of the source repository")
    files, skipped = expected(root)
    total = sum(files.values())
    report = {"files": len(files), "bytes": total, "skipped": skipped}
    if target is None:
        report.update(
            copies=copies,
            projected_bytes=total * copies,
            entries=[
                {"path": name, "bytes": size}
                for name, size in sorted(files.items(), key=lambda pair: (-pair[1], pair[0]))
            ],
        )
        return report
    issues = []
    for name, size in files.items():
        entry, actual = inspect(target, Path(name))
        if entry != "file":
            issues.append({"path": name, "status": entry})
        elif actual != size:
            issues.append({"path": name, "status": "size", "expected": size, "actual": actual})
        elif not quick and not same_content(root / name, target / name):
            issues.append({"path": name, "status": "content"})
    report.update(
        mode="size" if quick else "content", matched=len(files) - len(issues), issues=issues
    )
    return report


def render(report):
    if "issues" in report:
        print(f"{report['matched']}/{report['files']} files match ({report['mode']} check)")
        for row in report["issues"]:
            extra = (
                f" ({row['expected']} -> {row['actual']} bytes)" if row["status"] == "size" else ""
            )
            print(f"  {row['status']}  {json.dumps(row['path'])}{extra}")
    else:
        print(f"{report['files']} files, {report['bytes']} bytes per worktree")
        print(f"{report['copies']} full copies: {report['projected_bytes']} logical bytes")
        for row in report["entries"]:
            print(f"  {row['bytes']:>10}  {json.dumps(row['path'])}")
    for row in report["skipped"]:
        print(f"  skipped {row['kind']}  {json.dumps(row['path'])}")


def demo():
    with tempfile.TemporaryDirectory(prefix="worktree-parity-") as scratch:
        source, target = Path(scratch) / "source", Path(scratch) / "agent"
        source.mkdir()
        git(source, "init", "--quiet", "--template=")
        (source / ".gitignore").write_bytes(b"fixtures/\n")
        (source / ".worktreeinclude").write_bytes(b"fixtures/*.dat\n")
        git(source, "add", ".gitignore", ".worktreeinclude")
        git(
            source,
            "-c",
            "user.name=Demo",
            "-c",
            "user.email=demo@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=disabled-demo-hooks",
            "commit",
            "--quiet",
            "-m",
            "Prepare sample",
        )
        git(
            source,
            "-c",
            "core.hooksPath=disabled-demo-hooks",
            "worktree",
            "add",
            "--quiet",
            "--detach",
            str(target),
        )
        for root in (source, target):
            (root / "fixtures").mkdir()
        for name in ("ok", "absent", "changed"):
            (source / "fixtures" / f"{name}.dat").write_bytes(b"alpha")
        (target / "fixtures/ok.dat").write_bytes(b"alpha")
        (target / "fixtures/changed.dat").write_bytes(b"bravo")
        report = scan(source, target)
        render(report)
        if [(row["path"], row["status"]) for row in report["issues"]] != [
            ("fixtures/absent.dat", "missing"),
            ("fixtures/changed.dat", "content"),
        ]:
            raise InputError("demo findings differ from the sample")
        print("Demo verified both intentional differences.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    plan = modes.add_parser("plan", help="list expected files and project logical copy size")
    plan.add_argument("--copies", type=int, default=1, help="number of full copies to model")
    check = modes.add_parser("check", help="verify a linked worktree against the source")
    check.add_argument("target", type=Path)
    check.add_argument("--quick", action="store_true", help="compare file types and sizes only")
    for cmd in (plan, check):
        cmd.add_argument(
            "--source", type=Path, default=Path("."), help="source checkout (default: cwd)"
        )
        cmd.add_argument(
            "--json", action="store_true", help="emit the complete machine-readable report"
        )
    modes.add_parser("demo", help="run a self-check in two temporary linked worktrees")
    args = parser.parse_args(argv)
    try:
        if args.mode == "demo":
            demo()
            return 0
        if args.mode == "plan":
            if args.copies < 1:
                parser.error("--copies must be positive")
            report = scan(args.source, copies=args.copies)
        else:
            report = scan(args.source, args.target, quick=args.quick)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            render(report)
        if args.mode == "check" and not report["files"]:
            print(
                "No regular source files selected; check the manifest and ignore rules.",
                file=sys.stderr,
            )
            return 2
        return 1 if report.get("issues") else 0
    except (OSError, InputError) as error:
        print(f"worktree-parity: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
