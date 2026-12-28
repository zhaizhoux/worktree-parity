import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from worktree_parity import InputError, git, main, scan


def link_directory(link, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class Worktrees(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.base = Path(sandbox.name)
        self.src, self.dst = self.base / "source", self.base / "other"
        self.src.mkdir()
        git(self.src, "init", "--quiet", "--template=")
        (self.src / ".gitignore").write_bytes(b"cache/\ngenerated*.bin\n")
        (self.src / ".worktreeinclude").write_bytes(
            b"cache/*\n!cache/skip.bin\n*.bin\n!cache/skip.bin\n"
        )
        git(self.src, "add", ".gitignore", ".worktreeinclude")
        self.put(self.src, "tracked.bin", b"tracked")
        git(self.src, "add", "tracked.bin")
        git(
            self.src,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=disabled-test-hooks",
            "commit",
            "--quiet",
            "-m",
            "Fixture",
        )
        git(
            self.src,
            "-c",
            "core.hooksPath=disabled-test-hooks",
            "worktree",
            "add",
            "--quiet",
            "--detach",
            str(self.dst),
        )

    @staticmethod
    def put(root, name, data):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main([*map(str, args), "--source", str(self.src)])
        return status, out.getvalue(), err.getvalue()

    def test_git_selection_and_logical_size(self):
        for name, data in {
            "cache/yes.bin": b"ab",
            "cache/skip.bin": b"skip",
            "else.bin": b"untracked",
            "generated-big.bin": b"big",
        }.items():
            self.put(self.src, name, data)
        result = scan(self.src / "cache", copies=4)
        self.assertEqual(
            result["entries"],
            [{"path": "generated-big.bin", "bytes": 3}, {"path": "cache/yes.bin", "bytes": 2}],
        )
        self.assertEqual((result["bytes"], result["projected_bytes"]), (5, 20))

    def test_missing_short_wrong_and_intact(self):
        for name in ("absent", "short", "wrong", "ok"):
            self.put(self.src, f"cache/{name}", b"test")
        for name, data in (("short", b"x"), ("wrong", b"tess"), ("ok", b"test")):
            self.put(self.dst, f"cache/{name}", data)
        code, output, err = self.cli("check", self.dst, "--json")
        self.assertEqual((code, err), (1, ""))
        report = json.loads(output)
        self.assertEqual(report["matched"], 1)
        self.assertEqual(
            report["issues"],
            [
                {"path": "cache/absent", "status": "missing"},
                {"path": "cache/short", "status": "size", "expected": 4, "actual": 1},
                {"path": "cache/wrong", "status": "content"},
            ],
        )

    def test_quick_mode_accepts_same_size_without_opening_data(self):
        for path, data in ((self.src, b"same"), (self.dst, b"size")):
            self.put(path, "cache/one", data)
        with patch("worktree_parity.same_content", side_effect=AssertionError):
            code, out, _ = self.cli("check", self.dst, "--quick", "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "size"))

    def test_empty_file_and_change_after_first_chunk(self):
        for path in (self.src, self.dst):
            self.put(path, "cache/empty", b"")
        for path, tail in ((self.src, b"x"), (self.dst, b"y")):
            self.put(path, "cache/large", b"a" * (1024 * 1024) + tail)
        report = scan(self.src, self.dst)
        self.assertEqual(report["issues"], [{"path": "cache/large", "status": "content"}])
        self.assertEqual(report["matched"], 1)

    def test_uses_nested_and_info_excludes_and_literal_pathnames(self):
        odd = "build/unicodé [literal] file.bin"
        self.put(self.src, "build/.gitignore", b"*.bin\n")
        self.put(self.src, odd, b"abc")
        self.put(self.src, "info-file.bin", b"abc")
        self.put(self.src, ".git/info/exclude", b"info-file.bin\n")
        result = scan(self.src)
        self.assertEqual({r["path"] for r in result["entries"]}, {odd, "info-file.bin"})

    def test_target_parent_link_is_reported(self):
        self.put(self.src, "cache/file", b"abc")
        link_directory(self.dst / "cache", self.src / "cache")
        self.assertEqual(
            scan(self.src, self.dst)["issues"], [{"path": "cache/file", "status": "link"}]
        )

    def test_directory_and_blocked_parent(self):
        self.put(self.src, "cache/one", b"1")
        self.put(self.src, "cache/sub/two", b"2")
        (self.dst / "cache/one").mkdir(parents=True)
        self.put(self.dst, "cache/sub", b"2")
        self.assertEqual(
            [i["status"] for i in scan(self.src, self.dst)["issues"]], ["directory", "blocked"]
        )

    def test_missing_manifest_and_empty_selection_are_distinct(self):
        status, output, err = self.cli("check", self.dst, "--json")
        self.assertEqual((status, json.loads(output)["files"]), (2, 0))
        self.assertIn("No regular source files", err)
        (self.src / ".worktreeinclude").unlink()
        with self.assertRaisesRegex(InputError, ".worktreeinclude"):
            scan(self.src)

    def test_only_other_linked_worktrees_accepted(self):
        unrelated = self.base / "unrelated"
        unrelated.mkdir()
        git(unrelated, "init", "--quiet", "--template=")
        with self.assertRaisesRegex(InputError, "linked worktree"):
            scan(self.src, unrelated)
        with self.assertRaisesRegex(InputError, "same worktree"):
            scan(self.src, self.src)

    def test_preserves_checkout_and_index(self):
        self.put(self.src, "cache/input", b"data")
        self.put(self.dst, "cache/input", b"data")

        def snapshot():
            return [
                (
                    git(root, "status", "--porcelain", "-z"),
                    git(root, "ls-files", "--stage", "-z"),
                    (root / "cache/input").read_bytes(),
                )
                for root in (self.src, self.dst)
            ]

        before = snapshot()
        self.assertEqual(self.cli("check", self.dst)[0], 0)
        self.assertEqual(snapshot(), before)

    def test_demo_module_entry_point(self):
        exe = Path(__file__).resolve().parents[1] / "worktree_parity.py"
        proc = subprocess.run(
            [sys.executable, exe, "demo"], cwd=self.base, capture_output=True, text=True, check=True
        )
        self.assertIn("1/3 files match", proc.stdout)
        self.assertIn("both intentional differences", proc.stdout)
