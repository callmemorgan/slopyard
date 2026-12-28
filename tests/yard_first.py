"""A whole project using only the built Yard bundle and the optional local helper."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = b"EXAMPLE=\n"
PIN = hashlib.sha256(TEMPLATE).hexdigest()


# Run the helper unchanged, but report each name it adds and each sync. One
# numbered sync can fail. Native programs do their own syncing elsewhere.
WATCHER = r"""
import errno, json, os, runpy, sys
log, refuse, tool, *args = sys.argv[1:]
events, real, count = open(log, "x"), os.fsync, 0

def report(*event):
    print(json.dumps(event), file=events, flush=True)

def identity(info):
    return [info.st_dev, info.st_ino]

def fsync(fd):
    global count
    count += 1
    if count == int(refuse):
        raise OSError(errno.EIO, "refused by the test")
    real(fd)
    report("sync", identity(os.fstat(fd)))

def watched(call, position):
    def run(*names, **options):
        call(*names, **options)
        path = os.path.abspath(names[position])
        report("name", identity(os.stat(os.path.dirname(path))), identity(os.lstat(path)), path)
    return run

os.fsync = fsync
os.mkdir, os.link, os.rename = watched(os.mkdir, 0), watched(os.link, 1), watched(os.rename, 1)
sys.argv, sys.path[0] = [tool, *args], os.path.dirname(tool)
runpy.run_path(tool, run_name="__main__")
"""


def watch(log, tool, *args, refuse=0, **options):
    """Return a finished command with its names and syncs in order."""
    result = subprocess.run([sys.executable, "-B", "-c", WATCHER, log, str(refuse), str(tool), *map(str, args)],
                            capture_output=True, timeout=60, **options)
    return result, [json.loads(line) for line in Path(log).read_text().splitlines()]


def at_risk(events):
    """List surviving names that a power loss could still remove or leave without their contents."""
    paths = []
    for i, (kind, folder, *rest) in enumerate(events):
        if kind == "name" and os.path.lexists(rest[1]):
            before, after = ([e[1] for e in part if e[0] == "sync"] for part in (events[:i], events[i:]))
            if folder not in after or (os.path.isfile(rest[1]) and rest[0] not in before):
                paths.append(rest[1])
    return paths


class ProjectCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.tools = self.tmp / "trusted tools"
        self.tools.mkdir()
        # Deliberately omit the Git adapter, metadata, and every tool on PATH.
        for name in ("dev", "yard_project.py", "yard", "yard-io", "yard-recover", "yard-run"):
            shutil.copy2(ROOT / name, self.tools / name)
        self.source, self.site = self.tmp / "source tree", self.tmp / "private history"
        self.source.mkdir()
        (self.source / "empty").mkdir()
        (self.source / "links").mkdir()
        (self.source / "links/up").symlink_to("../value")
        (self.source / "value").write_text("old\n")
        (self.source / ".env.example").write_bytes(TEMPLATE)
        self.policy = self.tmp / "rules"
        self.policy.write_text("desired\n")
        self.check = self.tools / "check"
        self.check.write_text(
            "#!/bin/sh\nset -eu\n"
            "test -d empty\ntest ! -e scratch\n"
            'read -r expected < "$YARD_INPUT_goal"\nread -r value < links/up\n'
            'printf "%s\\n" "$value" >> "$WITNESS"\ntest "$value" = "$expected"\n')
        self.check.chmod(0o700)
        self.witness = self.tmp / "executions"
        self.runs = self.site / "runner/runs"
        self.flags = ("--source", self.source.name, "--check", self.check,
                      "--input", "goal=rules", "--template", ".env.example", PIN)

    def cli(self, *args, fail=False, native=False):
        command = [self.tools / "yard"] if native else [sys.executable, "-B", self.tools / "dev"]
        result = subprocess.run([*command, *args], cwd=self.tmp, capture_output=True, timeout=30,
                                env={"PATH": "", "WITNESS": str(self.witness)})
        if fail:
            self.assertGreater(result.returncode, 0, result)
            self.assertNotIn(b"Traceback", result.stderr)
            return result
        self.assertEqual((result.returncode, result.stderr), (0, b""), result)
        return json.loads(result.stdout)

    def dev(self, *args, project=None, fail=False):
        return self.cli("--project", project or self.site.name, *args, fail=fail)

    def create(self):
        return self.cli("create", self.site.name, *self.flags)

    def change(self, name, value="desired"):
        state = self.dev("start", name, "value")
        work = self.runs / state["workspace"]
        (work / "value").write_text(value + "\n")
        (work / "scratch").write_text("scratch")
        self.dev("checkpoint", name)
        return self.dev("finish", name, fail=value != "desired")


class LocalProject(ProjectCase):
    def test_read_changed_entries_and_extract_history_after_cleanup(self):
        seed = self.create()
        raw = os.fsdecode(b"folder/raw-\xff")
        job = self.dev("start", "edit", "--allow", "value", "--allow", "folder",
                       "--allow", raw, "--allow", "links/up")
        work = self.runs / job["workspace"]
        (work / "value").write_text("desired\n")
        (work / "folder").mkdir()
        (work / raw).write_bytes(b"\x00new")
        (work / "folder/scratch").write_text("omit this\n")
        # The checker reads the retained link. Only declared outputs return.
        edit = self.dev("finish", "edit", "ready", "--output", "value",
                        "--output", "folder", "--output", raw)
        self.dev("clean", "edit")
        selected = self.dev("adopt", "edit")
        self.check.unlink()
        self.policy.unlink()
        shutil.rmtree(self.source)
        normal = self.dev("review", "edit")
        self.assertNotIn("extraction", normal)
        for side, snapshot, n in [("before", seed["snapshot"], 1), ("after", edit["candidate"], 3)]:
            info = self.dev("review", "edit", "--changed-" + side, side)
            self.assertEqual(info["changes"], normal["changes"])
            self.assertEqual(info["side"], side)
            self.assertEqual(info["extraction"]["entries"], n)
            self.assertEqual(info["extraction"]["snapshot"], snapshot)
            folder = self.tmp / side
            self.assertFalse((folder / "links").exists())
            self.assertFalse((folder / "folder/scratch").exists())
            self.assertEqual((folder / "value").read_text(), "old\n" if side == "before" else "desired\n")
            self.dev("review", "edit", "--changed-" + side, side, fail=True)
        self.assertEqual((self.tmp / "after" / raw).read_bytes(), b"\x00new")
        now = self.dev("extract", "some", "--tree", "folder", "--entry", "links/up")
        self.assertEqual((now["decision"], now["entries"]), (selected["id"], 4))
        self.assertTrue((self.tmp / "some/links/up").is_symlink())
        self.assertFalse((self.tmp / "some/value").exists())
        old = self.dev("extract", "previous", "--decision", seed["id"], "--entry", "value")
        self.assertEqual(old["snapshot"], seed["snapshot"])
        self.assertEqual((self.tmp / "previous/value").read_text(), "old\n")
        for args in (("--decision", edit["candidate"], "--entry", "value"),
                     ("--decision", selected["id"]), ("--tree", "value")):
            self.dev("extract", "invalid", *args, fail=True)
        self.dev("extract", self.runs / "bad", "--entry", "value", fail=True)
        self.assertFalse((self.tmp / "invalid").exists())
        self.assertFalse((self.runs / "bad").exists())
        self.assertEqual(self.dev("current"), selected)

    def test_deleted_content_only_exists_before_the_change(self):
        self.check.write_text('#!/bin/sh\ntest ! -d empty\n')
        self.create()
        self.dev("start", "drop", "--allow", "empty")
        self.dev("finish", "drop", "ready", "--delete", "empty")
        self.dev("review", "drop", "--changed-after", "after", fail=True)
        self.assertFalse((self.tmp / "after").exists())
        seen = self.dev("review", "drop", "--changed-before", "before")
        self.assertEqual(seen["extraction"]["entries"], 1)
        self.assertTrue((self.tmp / "before/empty").is_dir())

    def test_checkpoint_and_close_while_tools_are_offline(self):
        self.create()
        state = self.dev("start", "paused", "value")
        work = self.runs / state["workspace"]
        (work / "value").write_text("desired\n")
        (work / "scratch").write_text("unfinished\n")
        self.check.rename(self.tmp / "offline")
        self.policy.rename(self.tmp / "gone")
        self.dev("finish", "paused", fail=True)
        self.dev("finish", "paused", "--expect", state["base"], fail=True)
        checkpoint = self.dev("checkpoint", "paused", "--note", "recovery")
        stopped = self.dev("finish", "paused", "interrupted")
        self.assertEqual(stopped["checkpoint"], checkpoint["checkpoint"])
        self.assertIsNone(stopped["candidate"])
        self.assertFalse(self.witness.exists())
        self.assertTrue(self.dev("inspect")["complete"])
        (self.tmp / "offline").rename(self.check)
        (self.tmp / "gone").rename(self.policy)
        resumed = self.dev("resume", "replacement", "paused")
        self.assertEqual((self.runs / resumed["workspace"] / "scratch").read_text(), "unfinished\n")
        self.assertEqual(self.dev("finish", "replacement")["status"], "passed")
        self.assertEqual(self.witness.read_text(), "desired\n")

    def test_changed_checker_location_requires_rebinding_before_execution(self):
        self.create()
        state = self.dev("start", "assigned", "value")
        (self.runs / state["workspace"] / "value").write_text("desired\n")
        replacement = self.tmp / "new-check"
        shutil.copy2(self.check, replacement)
        config = self.site / "project.json"
        profile = json.loads(config.read_text())
        profile["checks"] = [str(replacement)]
        config.write_text(json.dumps(profile))
        proposal = self.dev("preview", "assigned")
        self.dev("finish", "assigned", "--expect", proposal["candidate"], fail=True)
        self.assertFalse(self.witness.exists())
        self.assertEqual(self.dev("status", "assigned"), state)
        self.dev("finish", "assigned", "partial")
        self.check.unlink()
        self.dev("resume", "new", "assigned")
        checked = self.dev("finish", "new", "--expect", proposal["candidate"])
        self.assertEqual(checked["checks"][0]["program"], str(replacement))
        self.assertEqual(self.witness.read_text(), "desired\n")
        self.assertEqual(self.dev("adopt", "new")["snapshot"], proposal["candidate"])

    def test_from_folder_to_restored_decision(self):
        seed = self.create()
        self.assertEqual(self.site.stat().st_mode & 0o777, 0o700)
        profile = self.site / "project.json"
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(seed["profile"]), profile)
        self.assertEqual(self.dev("current", project=profile)["id"], seed["id"])
        self.assertFalse(self.witness.exists())
        self.source.rename(self.tmp / "unavailable")
        self.assertEqual(self.dev("seed")["snapshot"], seed["snapshot"])
        self.dev("review", "missing", fail=True)
        edit = self.change("edit")
        self.assertEqual(self.witness.read_text(), "desired\n")
        self.assertEqual(self.dev("current")["snapshot"], seed["snapshot"])
        self.dev("clean", "edit")
        preview = self.dev("review", "edit", "--restore", "preview")
        self.assertIsNone(preview["offer"])
        self.assertEqual(preview["status"], "passed")
        self.assertEqual(preview["changes"][0]["path"], "value")
        self.assertEqual(preview["candidate"], edit["candidate"])
        self.assertEqual([bytes.fromhex(row["path_hex"]) for row in preview["changes"]], [b"value"])
        self.assertFalse((self.tmp / "preview/scratch").exists())
        (self.tmp / "preview/value").write_text("modified after review\n")
        self.dev("check", "bypass", "edit", "--trust", preview["candidate"], fail=True)
        selected = self.dev("adopt", "edit")
        self.dev("seed", fail=True)
        self.assertEqual(self.dev("restore", "out")["id"], selected["id"])
        self.assertEqual((self.tmp / "out/links/up").read_text(), "desired\n")
        self.assertEqual((self.tmp / "out/.env.example").read_bytes(), TEMPLATE)
        self.assertTrue((self.tmp / "out/empty").is_dir())
        self.assertEqual((self.tmp / "unavailable/value").read_text(), "old\n")
        self.check.unlink()
        self.policy.unlink()
        self.dev("restore", "out", "--decision", seed["id"], fail=True)
        self.assertEqual((self.tmp / "out/value").read_text(), "desired\n")
        self.dev("restore", "absent", "--decision", edit["candidate"], fail=True)
        self.assertFalse((self.tmp / "absent").exists())
        original = self.dev("restore", "original", "--decision", seed["id"])
        self.assertEqual(original["snapshot"], seed["snapshot"])
        self.assertEqual((self.tmp / "original/value").read_text(), "old\n")
        state = self.dev("inspect")
        self.assertTrue(state["complete"])
        self.dev("backup", "vault", "--incremental", "--expect", state["generation"])
        replacement = self.tmp / "recovered"
        self.cli("restore-runner", "vault", state["generation"], replacement, native=True)
        portable = json.loads(profile.read_text())
        portable["runner"] = replacement.name
        path = self.tmp / "moved.json"
        path.write_text(json.dumps(portable))
        shutil.rmtree(self.site)
        self.assertEqual(self.dev("inspect", project=path), state)
        self.assertEqual(self.dev("restore", "again", project=path)["snapshot"], edit["candidate"])
        self.assertEqual((self.tmp / "again/value").read_text(), "desired\n")

    def test_preview_needs_no_checker_and_guarded_finish_requires_the_exact_tree(self):
        self.create()
        started = self.dev("start", "proposed", "value")
        work = self.runs / started["workspace"]
        (work / "value").write_text("desired\n")
        (work / "scratch").write_text("not a result\n")
        self.check.rename(self.tmp / "offline")
        preview = self.dev("preview", "proposed")
        self.assertEqual(preview["changes"][0]["path"], "value")
        self.assertEqual(self.dev("status", "proposed"), started)
        (self.tmp / "offline").rename(self.check)
        (work / "value").write_text("different\n")
        self.dev("finish", "proposed", "--expect", preview["candidate"], fail=True)
        self.assertFalse(self.witness.exists())
        self.assertEqual(self.dev("status", "proposed"), started)
        (work / "value").write_text("desired\n")
        checked = self.dev("finish", "proposed", "--expect", preview["candidate"])
        self.assertEqual(checked["candidate"], preview["candidate"])
        self.assertEqual(self.dev("review", "proposed")["changes"], preview["changes"])
        self.assertEqual(self.witness.read_text(), "desired\n")

    def test_queue_follows_the_decision_when_bytes_repeat(self):
        self.check.write_text('#!/bin/sh\nset -eu\nread -r v < value\n'
                              'echo ran >> "$WITNESS"\ntest "$v" != undesired\n')
        first = self.create()
        self.change("a")
        self.change("b")
        self.change("fail", "undesired")
        self.dev("start", "pending", "value")
        self.dev("checkpoint", "pending")
        self.witness.unlink()
        report = self.dev("queue", "--overlaps")
        self.assertEqual(report["current"], {"passed": ["a", "b"], "open": ["pending"],
                                              "unresolved": ["fail"], "proposals": []})
        self.assertEqual(report["overlaps"][0]["path"], "value")
        self.assertEqual(report["overlaps"][0]["attempts"], ["a", "b"])
        self.assertFalse(self.witness.exists())
        self.dev("adopt", "a")
        self.dev("undo", "undo", "a")
        latest = self.dev("adopt", "undo")
        self.assertEqual(latest["snapshot"], first["snapshot"])
        self.check.unlink()
        self.policy.unlink()
        self.source.rename(self.tmp / "offline")
        info = self.dev("queue", "--overlaps")
        self.assertEqual(info["overlaps"], [])
        self.assertEqual(info["current"]["passed"], [])
        cases = {item["attempt"]: item for item in info["attempts"]}
        self.assertEqual(cases["undo"]["basis"], "selected")
        self.assertTrue(cases["pending"]["checkpointed"])
        self.assertTrue(all(cases[key]["basis"] == "older" for key in ("a", "b", "pending")))
        self.assertNotIn("changes", cases["a"])

    def test_combine_reviews_one_decision_and_can_undo_all_changes(self):
        self.check.write_text('#!/bin/sh\nset -eu\ntest -s value\necho ran >> "$WITNESS"\n')
        seed = self.create()
        self.change("a")
        self.dev("start", "b", "item")
        (self.runs / "b/work/item").write_text("another\n")
        self.dev("finish", "b")
        self.dev("clean", "a")
        self.dev("clean", "b")
        self.witness.unlink()
        proposal = self.dev("combine", "together", "b", "a")
        self.assertEqual(self.dev("queue")["current"]["proposals"], ["together"])
        self.assertEqual(self.dev("combine", "together", "a", "b"), proposal)
        self.assertEqual(proposal["derivation"], "combine")
        self.assertEqual(proposal["status"], "unverified")
        reviewed = self.dev("review", "together", "--restore", "review")
        self.assertEqual([r["path"] for r in reviewed["changes"]], ["item", "value"])
        self.assertEqual([r["attempt"] for r in reviewed["members"]], ["a", "b"])
        self.assertFalse(self.witness.exists())
        self.dev("adopt", "together", fail=True)
        self.dev("recheck", "wrong", "together", "--refresh-inputs", fail=True)
        self.dev("check", "wrong", "together", "--trust", seed["snapshot"], fail=True)
        self.assertFalse(self.witness.exists())
        # Even the same member name and candidate cannot stand in for
        # the exact record the proposal referenced.
        path = self.runs / "a/state"
        previous = path.read_bytes()
        fields = previous[65:].split(b"\0")
        fields[12] = b"replacement note"
        changed = b"\0".join(fields)
        path.write_bytes(hashlib.sha256(changed).hexdigest().encode() + b"\n" + changed)
        self.dev("check", "changed", "together", "--trust", reviewed["candidate"], fail=True)
        self.assertFalse(self.witness.exists())
        path.write_bytes(previous)
        verified = self.dev("check", "all", "together", "--trust", reviewed["candidate"])
        self.assertEqual(self.witness.read_text(), "ran\n")
        self.assertEqual(verified["members"], proposal["members"])
        self.assertEqual(self.dev("current")["id"], seed["id"])
        accepted = self.dev("adopt", "all")
        self.assertEqual(accepted["previous"], seed["id"])
        self.assertEqual(accepted["snapshot"], reviewed["candidate"])
        self.dev("check", "stale", "together", "--trust", reviewed["candidate"], fail=True)
        self.dev("combine", "stale", "a", "b", fail=True)
        self.assertFalse((self.runs / "stale").exists())
        self.assertEqual(self.dev("undo", "remove", "all")["candidate"], seed["snapshot"])
        self.dev("adopt", "remove")
        # The same source bytes now have a different decision ID.
        self.dev("combine", "also-stale", "a", "b", fail=True)
        self.assertTrue(self.dev("inspect")["complete"])

    def test_two_projects_receive_only_the_selected_change(self):
        self.create()
        failed = self.change("wrong", "undesired")
        self.assertEqual(json.loads(failed.stdout)["status"], "failed")
        self.assertEqual(self.dev("review", "wrong")["status"], "failed")
        self.dev("adopt", "wrong", fail=True)
        ready = self.change("send")
        receipt = self.dev("offer", "send", "delivery")
        self.assertNotIn(b"scratch", (self.tmp / "delivery").read_bytes())
        (self.source / "local").write_text("unrelated")
        second = self.tmp / "independent"
        self.cli("create", second, *self.flags)
        shutil.rmtree(self.site)
        shutil.rmtree(self.source)
        self.witness.unlink()
        proposal = self.dev("receive", "inbox", "delivery", "--expect", receipt["id"], project=second)
        self.assertEqual(proposal["status"], "unverified")
        review = self.dev("review", "inbox", "--restore", "review", project=second)
        self.assertEqual((self.tmp / "review/local").read_text(), "unrelated")
        self.assertNotEqual(review["candidate"], ready["candidate"])
        self.dev("check", "verify", "inbox", "--trust", ready["candidate"], project=second, fail=True)
        self.assertFalse(self.witness.exists())
        self.dev("check", "verify", "inbox", "--trust", review["candidate"], project=second)
        self.assertEqual(self.witness.read_text(), "desired\n")
        self.assertEqual(self.dev("adopt", "verify", project=second)["snapshot"], review["candidate"])
        self.assertTrue(self.dev("inspect", project=second)["complete"])

    def test_invalid_or_overlapping_setup_and_no_implicit_git(self):
        keep = self.tmp / "existing"
        keep.mkdir()
        (keep / "keep").write_text("untouched")
        for destination in (keep, self.source / "inside", self.source):
            self.cli("create", destination, *self.flags, fail=True)
        self.assertEqual((keep / "keep").read_text(), "untouched")
        self.assertFalse((self.source / "inside").exists())
        for more in (("--input", "goal=rules"), ("--input", "extra=source tree/value"),
                     ("--input", "bad name=rules"), ("--template", ".env.example", PIN),
                     ("--check", self.check), ("--check-timeout-seconds", "0")):
            self.cli("create", self.site, *self.flags, *more, fail=True)
            self.assertFalse(self.site.exists())
        tool = self.source / "unsafe"
        shutil.copy2(self.check, tool)
        self.cli("create", self.site, *self.flags, "--check", tool, fail=True)
        tool.unlink()
        self.cli("create", self.site, *self.flags[:-1], "0" * 64, fail=True)
        for name in (".env", ".git"):
            (self.source / name).touch()
            self.cli("create", self.site, *self.flags, fail=True)
            self.assertFalse(self.site.exists())
            (self.source / name).unlink()
        self.assertFalse(list(self.tmp.glob(".yard-create-*")))
        seed = self.create()
        self.cli("create", self.site, *self.flags, fail=True)
        for args in (("patch",), ("verify-mirror",), ("github", "publish"),
                     ("release", "forbidden", "--trust", seed["snapshot"]),
                     ("restore", self.source / "nested"), ("restore", self.site / "runner/artifacts"),
                     ("backup", self.source / "backup"), ("backup", self.site / "runner/backups")):
            self.dev(*args, fail=True)
        self.assertFalse((self.source / "backup").exists())
        profile = json.loads((self.site / "project.json").read_text())
        (self.site / "bad.json").write_text(json.dumps({**profile, "mirror": "../source tree"}))
        self.dev("current", project=self.site / "bad.json", fail=True)
        self.assertEqual(self.dev("current")["id"], seed["id"])
        self.assertFalse(self.witness.exists())

    def test_creation_syncs_every_name_before_success(self):
        def create(site, log, **options):
            return watch(self.tmp / log, self.tools / "dev", "create", site, *self.flags,
                         cwd=self.tmp, env={"PATH": ""}, **options)
        result, events = create(self.site, "events")
        self.assertEqual((result.returncode, result.stderr), (0, b""), result)
        runner, profile = str(self.site / "runner"), str(self.site / "project.json")
        names = [event[3] for event in events if event[0] == "name"]
        self.assertLess(names.index(str(self.site)), names.index(runner))
        self.assertEqual(at_risk(events), [])
        # A profile must never outlive the runner that it names.
        last = next(i for i, event in enumerate(events) if event[0] == "name" and event[3] == profile)
        self.assertNotIn(runner, at_risk(events[:last]))
        self.assertEqual(self.dev("current")["id"], json.loads(result.stdout)["id"])
        syncs = sum(event[0] == "sync" for event in events)
        self.assertGreater(syncs, 0)
        for i in range(1, syncs + 1):
            with self.subTest(sync=i):
                result, _ = create(self.tmp / f"refused-{i}", f"events-{i}", refuse=i)
                self.assertEqual((result.returncode, result.stdout), (1, b""), result)
                self.assertIn(b"refused by the test", result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)
        self.assertFalse(list(self.tmp.glob(".yard-create-*")))

    def test_concurrent_creation_never_replaces_a_winner(self):
        def create(_):
            return subprocess.run([sys.executable, "-B", self.tools / "dev", "create", self.site, *self.flags],
                                  cwd=self.tmp, env={"PATH": ""}, capture_output=True, timeout=30)
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(create, range(4)))
        ok = [r for r in results if r.returncode == 0]
        self.assertEqual(len(ok), 1, results)
        self.assertEqual(json.loads(ok[0].stdout)["id"], self.dev("current")["id"])
        self.assertTrue(self.dev("inspect")["complete"])
        self.assertFalse(list(self.tmp.glob(".yard-create-*")))


if __name__ == "__main__":
    unittest.main()
