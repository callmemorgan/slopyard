"""Storage accounting: every stored object once, on a live runner and over time."""

import fcntl
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from backup import ROOT, YARD, record, run, tree
from yard_first import at_risk, watch

LIST = ("objects", "bytes")


def files(*folders):
    """Lengths of every file directly inside the given directories."""
    return {path: path.stat().st_size for folder in folders if folder.exists() for path in folder.iterdir()}


def amount(sizes):
    return {"objects": len(sizes), "bytes": sum(sizes)}


def wait_for_waiters(path, count):
    """Return once this many processes wait for the lock on a file or directory."""
    inode = f":{path.stat().st_ino} "
    deadline = time.monotonic() + 60
    while sum("->" in line and inode in line for line in Path("/proc/locks").read_text().splitlines()) < count:
        if time.monotonic() > deadline:
            raise AssertionError(f"fewer than {count} processes waited for {path}")
        time.sleep(0.01)


class Usage(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store, self.runs = self.root / "store", self.root / "runs"
        self.points = self.runs / ".checkpoints"
        self.base = self.save("base", value="base\n", same="shared\n")
        self.seed = self.call("seed", self.base)

    def call(self, op, *args):
        return record(op, self.store, self.runs, *args)

    def save(self, name, **contents):
        folder = self.root / name
        folder.mkdir()
        for leaf, text in contents.items():
            (folder / leaf).write_text(text)
        return run(YARD, "save", self.store, folder).decode().strip()

    def edit(self, key, text, base=None, checker="/bin/true"):
        self.call("start", key, "task", base or self.base, "--fixed", "value", "--check", checker)
        (self.runs / key / "work/value").write_text(text)
        return self.call("finish", key, "ready")

    def rivals(self):
        """Two passing answers with different values that also add one file each."""
        for key in ("left", "right"):
            self.call("start", key, "task", self.base, "--allow", "value", "--allow", key, "--check", "/bin/true")
            for leaf in ("value", key):
                (self.runs / key / "work" / leaf).write_text(f"{key} {leaf}\n")
            yield self.call("finish", key, "ready", "--output", "value", "--output", key)["candidate"]

    def named(self, area, ids, held):
        """Independently expand manifests, leaving out what an earlier class holds."""
        names = {area / "snapshots" / oid for oid in ids}
        for path in tuple(names):
            for line in path.read_bytes().splitlines()[1:]:
                kind, blob, _ = line.split()
                if kind != b"d":
                    names.add(area / "blobs" / blob.decode())
        fresh = names - held
        held |= fresh
        return amount([path.stat().st_size for path in fresh])

    def check(self, group, folders, classes):
        """Compare each class and require that together they equal the directory."""
        self.assertEqual(group["total"], amount(files(*folders).values()))
        for field in LIST:
            self.assertEqual(sum(group[name][field] for name in classes), group["total"][field])

    def test_each_object_counts_once_in_the_first_class_that_names_it(self):
        used = self.call("usage")
        self.assertEqual(used["seed"], used["decision"])
        self.assertEqual(used["source"]["selected"], used["source"]["total"])
        empty = {"objects": 0, "bytes": 0}
        self.assertEqual(used["checkpoints"], {"snapshots": 0, "total": empty, "open": empty,
                                               "closed": empty, "unreferenced": empty})
        first = self.edit("first", "first\n")
        middle = self.call("adopt", "first", self.seed["id"])
        # This one shares a file with the base, and is adopted twice over by a recheck.
        second = self.edit("second", "second\n", base=middle["snapshot"])
        self.call("recheck", "again", "second", "--rebind", "/bin/true")
        now = self.call("adopt", "again", middle["id"])
        rejected = self.edit("rejected", "rejected\n", base=now["snapshot"], checker="/bin/false")
        other = self.save("other", value="elsewhere\n", same="shared\n")
        stray = self.edit("stray", "stray\n", base=other)
        saved = self.save("compiler", tool="compiler source\n", value="base\n")
        loose = self.store / "blobs" / ("a" * 64)
        loose.write_bytes(b"loose")
        # Parent and child name three checkpoints. A fourth was superseded.
        self.call("start", "parent", "long", now["snapshot"], "--allow", "value", "--check", "/bin/true")
        superseded = self.call("checkpoint", "parent")["checkpoint"]
        (self.runs / "parent/work/value").write_text("draft one\n")
        origin = self.call("checkpoint", "parent")["checkpoint"]
        self.call("resume", "child", "parent")
        (self.runs / "child/work/value").write_text("draft two\n")
        child = self.call("checkpoint", "child")["checkpoint"]
        (self.runs / "parent/work/value").write_text("draft three\n")
        parent = self.call("checkpoint", "parent")["checkpoint"]
        self.call("finish", "parent", "interrupted")
        for key in ("first", "parent"):
            self.call("clean", key)
        (self.runs / ".adoptions/blobs" / ("b" * 64)).write_bytes(b"orphan decision")
        marker = self.runs / "unknown"
        marker.mkdir(mode=0o700)
        (marker / ".yard-attempt-v1").touch(mode=0o600)
        # Neither an unreadable workspace nor its contents matter here.
        os.mkfifo(self.runs / "child/work/no-scan")
        (self.runs / "child/work").chmod(0)
        self.addCleanup((self.runs / "child/work").chmod, 0o700)

        original = {name: tree(self.root / name) for name in ("store", "runs/.checkpoints", "runs/.adoptions")}
        raw = run(YARD, "usage", self.store, self.runs)
        used = json.loads(raw)
        for name, before in original.items():
            self.assertEqual(tree(self.root / name), before)
        for private in (b"draft", b"/bin/", b"rejected", b"parent", str(self.root).encode()):
            self.assertNotIn(private, raw)
        self.assertEqual((used["type"], used["decision"], used["seed"], used["snapshot"]),
                         ("usage.v1", now["id"], self.seed["id"], now["snapshot"]))
        source, held = used["source"], set()
        for name, ids in (("selected", [now["snapshot"]]), ("history", [first["candidate"], self.base]),
                          ("candidates", [rejected["candidate"], other, stray["candidate"]]),
                          ("saved", [saved])):
            with self.subTest(source=name):
                self.assertEqual(source[name], self.named(self.store, ids, held))
                self.assertGreater(source[name]["objects"], 0)
        self.assertEqual(source["unreferenced"], amount([5]))
        self.assertEqual(source["snapshots"], len(files(self.store / "snapshots")))
        self.check(source, (self.store / "blobs", self.store / "snapshots"),
                   ("selected", "history", "candidates", "saved", "unreferenced"))
        private, held = used["checkpoints"], set()
        for name, ids in (("open", [origin, child]), ("closed", [parent])):
            with self.subTest(checkpoints=name):
                self.assertEqual(private[name], self.named(self.points, ids, held))
                self.assertGreater(private[name]["objects"], 0)
        self.assertGreater(private["unreferenced"]["objects"], 0)
        self.assertNotIn(superseded, (origin, child, parent))
        self.check(private, (self.points / "blobs", self.points / "snapshots"),
                   ("open", "closed", "unreferenced"))
        self.assertEqual(used["decisions"]["unreferenced"], amount([15]))
        self.assertEqual(used["decisions"]["history"]["objects"], 3)
        self.check(used["decisions"], (self.runs / ".adoptions/blobs",), ("history", "unreferenced"))
        records = {p.parent.name: p.stat().st_size for p in self.runs.glob("[!.]*/state")}
        self.assertEqual(used["attempts"]["open"], amount([records.pop("child")]))
        self.assertEqual(used["attempts"]["closed"], amount(records.values()))
        self.assertEqual(used["attempts"]["unknown"], 1)
        self.assertEqual(used["workspaces"], 4)
        self.assertEqual(second["candidate"], now["snapshot"])

    def test_the_starting_tree_of_a_reconciliation_belongs_to_its_attempt(self):
        rivals = list(self.rivals())
        start = self.call("reconcile", "merge", "task", self.base, "left", "right")["start"]
        self.assertNotIn(start, (self.base, *rivals))
        for status in ("working", "infeasible"):
            if status != "working":
                self.call("finish", "merge", status)
            source, held = self.call("usage")["source"], set()
            self.assertEqual(source["selected"], self.named(self.store, [self.base], held))
            self.assertEqual(source["candidates"], self.named(self.store, [*rivals, start], held))
            self.assertEqual(source["saved"], {"objects": 0, "bytes": 0})
            self.check(source, (self.store / "blobs", self.store / "snapshots"),
                       ("selected", "candidates", "unreferenced"))

    def test_report_while_a_checker_holds_the_attempt_lock(self):
        program = self.root / "check"
        program.write_text(f"#!{Path(sys.executable).resolve()}\n"
                           "import os, socket\n"
                           "with socket.socket(socket.AF_UNIX) as s:\n"
                           "    s.settimeout(12)\n"
                           "    s.connect(os.environ['USAGE_SOCKET'])\n"
                           "    assert s.recv(1) == b'1'\n")
        program.chmod(0o700)
        self.call("start", "wait", "task", self.base, "--fixed", "value", "--check", program)
        (self.runs / "wait/work/value").write_text("checking\n")
        with socket.socket(socket.AF_UNIX) as ready:
            ready.settimeout(10)
            ready.bind(str(self.root / "ready"))
            ready.listen(1)
            child = subprocess.Popen([YARD, "finish", self.store, self.runs, "wait", "ready"],
                                     env={"PATH": "", "USAGE_SOCKET": str(self.root / "ready")},
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                channel, _ = ready.accept()
                with channel:
                    used = json.loads(subprocess.check_output([YARD, "usage", self.store, self.runs],
                                                              env={"PATH": ""}, timeout=8))
                    channel.sendall(b"1")
            finally:
                out, err = child.communicate(timeout=15)
        self.assertEqual((child.returncode, err, json.loads(out)["status"]), (0, b"", "passed"))
        self.assertEqual((used["attempts"]["open"]["objects"], used["workspaces"]), (1, 1))
        self.assertEqual(used["source"]["candidates"]["objects"], 2)

    def test_refuse_a_report_spanning_two_decisions_or_missing_an_object(self):
        done = self.edit("one", "new\n")
        for name in ("yard", "yard-io", "yard-recover"):
            shutil.copy2(ROOT / name, self.root / name)
        helper = self.root / "yard-run"
        helper.write_text("""#!/bin/sh
set -eu
if test "$1" = read; then
    "$REAL" adopt "$STORE" "$RUNS" one "$DECISION" > /dev/null
fi
exec "$RUN" "$@"
""")
        helper.chmod(0o700)
        env = {"PATH": "", "REAL": YARD, "STORE": self.store, "RUNS": self.runs,
               "DECISION": self.seed["id"], "RUN": ROOT / "yard-run"}
        change = subprocess.run([self.root / "yard", "usage", self.store, self.runs], capture_output=True,
                                timeout=8, env=env)
        self.assertEqual((change.returncode, change.stdout), (1, b""), change)
        self.assertIn(b"decision changed", change.stderr)
        self.assertEqual(self.call("usage")["snapshot"], done["candidate"])
        # Sizes say nothing about contents. A missing name cannot be counted.
        value = next(p for p in (self.store / "blobs").iterdir() if p.read_bytes() == b"new\n")
        value.chmod(0o600)
        value.write_bytes(b"bad\n")
        self.call("usage")
        run(YARD, "inspect", self.store, self.runs, code=1)
        value.unlink()
        run(YARD, "usage", self.store, self.runs, code=1)
        for wrong in ((), ("--log", "x")):
            run(YARD, "usage", self.store, *wrong, code=1)


    def starting(self, key, limit=None, op="start"):
        """Start one attempt. A file size limit stops its first record on any disk."""
        def limited():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        request = {"start": ("task", self.base, "--fixed", "value"),
                   "reconcile": ("task", self.base, "left", "right")}.get(op, ())
        child = subprocess.Popen([YARD, op, self.store, self.runs, key, *request], env={"PATH": ""},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 preexec_fn=limited if limit else None)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def ended(self, child):
        out, err = child.communicate(timeout=60)
        self.assertEqual(bool(out), child.returncode == 0, (child.returncode, out, err))
        return child.returncode, err

    def test_a_name_that_was_never_recorded_is_withdrawn(self):
        """disk_full.py needs a namespace. A file size limit stops the same write anywhere."""
        list(self.rivals())
        for op in ("start", "reconcile"):
            with self.subTest(op=op):
                one, two = op + "-1", op + "-2"
                self.assertEqual(self.ended(self.starting(one, op=op)), (0, b""))
                before = self.call("inspect")
                # The request fits. The first record names a longer status.
                size = (self.runs / one / "state").stat().st_size
                code, refusal = self.ended(self.starting(two, size, op=op))
                self.assertEqual(code, 1)
                self.assertIn(b"helper for write", refusal)
                self.assertFalse((self.runs / two).exists())
                self.assertEqual(self.call("inspect"), before)
                self.assertEqual(self.ended(self.starting(two, op=op)), (0, b""))

    def withdrawn_under_three(self, key, **request):
        """Fail the creator of a name while three other commands wait for it."""
        tools = self.root / "tools"
        if not tools.exists():
            tools.mkdir()
            shutil.copy2(ROOT / "yard-run", tools)
            (tools / "yard").write_text("#!/bin/sh\necho locked\nread go\nexit 1\n")
            (tools / "yard").chmod(0o700)
        with subprocess.Popen([tools / "yard-run", "lock", self.store, self.runs, key, "start"], env={"PATH": ""},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as creator:
            self.assertEqual(creator.stdout.readline(), b"locked\n")
            children = [self.starting(key, **request) for _ in range(3)]
            wait_for_waiters(self.runs / key, 3)
            creator.stdin.write(b"go\n")
        self.assertEqual(creator.returncode, 1)
        return sorted(self.ended(child) for child in children)

    def test_commands_waiting_for_a_withdrawn_name_start_over(self):
        self.assertEqual(self.ended(self.starting("two")), (0, b""))
        size = (self.runs / "two/state").stat().st_size
        before = self.call("inspect")
        # Every waiter meets the same full disk. The last one takes the name back.
        for code, refusal in self.withdrawn_under_three("six", limit=size):
            self.assertEqual(code, 1)
            self.assertIn(b"helper for write", refusal)
        # A command that cannot create the name finds none.
        for code, refusal in self.withdrawn_under_three("six", op="retry"):
            self.assertEqual(code, 1)
            self.assertIn(b"six: No such file", refusal)
        self.assertFalse((self.runs / "six").exists())
        self.assertEqual(self.call("inspect"), before)
        # There is room again. One waiter gets the name and the others see its attempt.
        won, *lost = self.withdrawn_under_three("six")
        self.assertEqual(won, (0, b""))
        for code, refusal in lost:
            self.assertEqual(code, 1)
            self.assertIn(b"attempt exists", refusal)
        self.assertEqual(self.call("status", "six")["status"], "working")
        self.assertTrue(self.call("inspect")["complete"])


class Log(unittest.TestCase):
    """The project helper compares reports without touching the project."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.log = self.root / "usage.jsonl"
        self.site = self.create("site", "old\n")

    def create(self, name, value):
        source = self.root / (name + "-source")
        source.mkdir()
        (source / "value").write_text(value)
        self.dev("create", name, "--source", source, "--check", "/bin/true")
        return self.root / name

    def dev(self, *args, fail=False, tool=ROOT / "dev"):
        done = subprocess.run([sys.executable, "-B", tool, *args], cwd=self.root, capture_output=True,
                              env={"PATH": "", "SLOP_DIR": "/"}, timeout=60, check=False)
        if fail:
            self.assertEqual((done.returncode, done.stdout), (1, b""), done)
            self.assertNotIn(b"Traceback", done.stderr)
            return done.stderr
        self.assertEqual((done.returncode, done.stderr), (0, b""), done)
        return json.loads(done.stdout)

    def usage(self, *args, site=None, **options):
        return self.dev("--project", site or self.site, "usage", *args, **options)

    def test_growth_since_the_first_and_previous_entries(self):
        plain = self.usage()
        self.assertFalse(self.log.exists())
        first = self.usage("--log", self.log.name)
        self.assertEqual((first["log"]["entries"], first["log"]["since_first"], first["log"]["since_previous"]),
                         (1, None, None))
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertRegex(first["log"]["at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
        self.assertEqual(json.loads(self.log.read_text()), {"at": first["log"]["at"], **plain})
        reports = [plain]
        for name in ("one", "two"):
            self.dev("--project", self.site, "start", name, "value")
            (self.site / "runner/runs" / name / "work/value").write_text(name)
            self.dev("--project", self.site, "checkpoint", name)
            reports.append(self.usage("--log", self.log))
        last = reports[-1]
        times = [last["log"]["since_first"]["at"], last["log"]["since_previous"]["at"], last["log"]["at"]]
        self.assertEqual([json.loads(line)["at"] for line in self.log.read_text().splitlines()], times)
        for name, past in (("since_first", reports[0]), ("since_previous", reports[1])):
            growth = last["log"][name]["growth"]
            for group in ("source", "checkpoints", "decisions", "attempts"):
                for field in LIST:
                    self.assertEqual(growth[group]["total"][field],
                                     last[group]["total"][field] - past[group]["total"][field])
            self.assertEqual(growth["workspaces"], last["workspaces"] - past["workspaces"])
        self.assertEqual(last["log"]["since_first"]["growth"]["workspaces"], 2)
        # Accounting works while the source folder and checker are away.
        (self.root / "site-source").rename(self.root / "away")
        self.assertEqual(self.usage()["source"], last["source"])

    def test_a_log_and_its_name_are_synced_before_success(self):
        def log(events, **options):
            return watch(self.root / events, ROOT / "dev", "--project", self.site, "usage", "--log", self.log,
                         cwd=self.root, env={"PATH": "", "SLOP_DIR": "/"}, **options)
        folder = self.root.stat()
        for i in (1, 2):
            result, events = log(f"events-{i}")
            self.assertEqual((result.returncode, result.stderr), (0, b""), result)
            self.assertEqual(json.loads(result.stdout)["log"]["entries"], i)
            self.assertEqual([e[3] for e in events if e[0] == "name"], [str(self.log)] if i == 1 else [])
            self.assertEqual(at_risk(events), [])
            # The writer of the first entry may have stopped before this step.
            self.assertEqual(events[-1], ["sync", [folder.st_dev, folder.st_ino]])
        # A refused directory sync is an error. The whole entry stays usable.
        result, _ = log("refused", refuse=2)
        self.assertEqual((result.returncode, result.stdout), (1, b""), result)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertEqual(self.usage("--log", self.log)["log"]["entries"], 4)

    def test_refuse_unsafe_foreign_and_damaged_logs(self):
        self.usage("--log", self.log)
        good = self.log.read_bytes()
        other = self.create("another", "different\n")
        self.assertIn(b"different seed", self.usage("--log", self.log, site=other, fail=True))
        for place in (self.site / "runner/log", self.site / "runner/store/log", self.root / "site-source/log"):
            self.assertIn(b"separate", self.usage("--log", place, fail=True))
            self.assertFalse(place.exists())
        link = self.root / "link"
        link.symlink_to(self.log)
        self.usage("--log", link, fail=True)
        self.usage("--log", self.root, fail=True)
        self.usage("--log", "", fail=True)
        self.log.chmod(0o640)
        self.assertIn(b"0600", self.usage("--log", self.log, fail=True))
        self.log.chmod(0o600)
        self.assertEqual(self.log.read_bytes(), good)
        entry = json.loads(good)
        middle = [{"seed": entry["seed"]}, {**entry, "type": "other.v9"}, {**entry, "workspaces": True},
                  {**entry, "at": "yesterday"}, {**entry, "source": {**entry["source"], "junk": 0}}]
        for damage in (good + good[:40], b"[1]\n", b"not json\n",
                       *(good + json.dumps(item).encode() + b"\n" + good for item in middle)):
            with self.subTest(damage=damage):
                self.log.write_bytes(damage)
                self.assertIn(b"damaged usage log", self.usage("--log", self.log, fail=True))
                self.assertEqual(self.log.read_bytes(), damage)
        # A foreign entry in the middle is as wrong as a foreign first one.
        self.log.write_bytes(good + good.replace(entry["seed"].encode(), b"0" * 64) + good)
        self.assertIn(b"different seed", self.usage("--log", self.log, fail=True))

    def test_an_empty_file_is_not_a_log(self):
        """Yard's own markers are empty private files."""
        other = self.create("another", "different\n")
        marker = other / "runner/runs/.yard-runs-v1"
        self.assertEqual((marker.stat().st_size, marker.stat().st_mode & 0o777), (0, 0o600))
        for path in (marker, self.log):
            path.touch(mode=0o600)
            self.assertIn(b"is empty", self.usage("--log", path, fail=True))
            self.assertEqual(path.read_bytes(), b"")
        self.dev("--project", other, "current")

    def begin(self, *command):
        child = subprocess.Popen([sys.executable, "-B", *command, "--project", self.site, "usage", "--log", self.log],
                                 cwd=self.root, env={"PATH": ""}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def entries(self, child):
        out, err = child.communicate(b"go\n", timeout=60)
        self.assertEqual((child.returncode, err), (0, b""))
        return json.loads(out)["log"]["entries"]

    def test_two_commands_can_create_one_log(self):
        """Hold back both first entries until each command has found no log."""
        script = self.root / "together"
        script.write_text(f"""import os, runpy, sys
sys.path.insert(0, {str(ROOT)!r})
link = os.link
def wait(*args, **options):
    print("ready", file=sys.stderr, flush=True)
    sys.stdin.readline()
    link(*args, **options)
os.link = wait
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
""")
        commands = [self.begin(script, ROOT / "dev") for _ in range(2)]
        for command in commands:
            self.assertEqual(command.stderr.readline(), b"ready\n")
        self.assertFalse(self.log.exists())
        self.assertEqual([self.entries(command) for command in commands], [1, 2])

    def test_an_append_waits_for_the_one_before_it(self):
        self.usage("--log", self.log)
        with self.log.open("ab") as log:
            fcntl.flock(log, fcntl.LOCK_EX)
            command = self.begin(ROOT / "dev")
            wait_for_waiters(self.log, 1)
            log.write(self.log.read_bytes())
        self.assertEqual(self.entries(command), 3)

    def limited(self, size):
        """Append to the log with no room for more than size bytes in any file."""
        script = (f"import resource, runpy, signal, sys; sys.path.insert(0, {str(ROOT)!r}); "
                  "signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
                  f"resource.setrlimit(resource.RLIMIT_FSIZE, ({size}, {size})); "
                  "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")
        done = subprocess.run([sys.executable, "-B", "-c", script, ROOT / "dev", "--project", self.site,
                               "usage", "--log", self.log], cwd=self.root, capture_output=True, timeout=60,
                              env={"PATH": ""}, check=False)
        self.assertEqual((done.returncode, done.stdout, done.stderr),
                         (1, b"", b"dev: no space for a whole usage log entry\n"))

    def test_a_failed_append_restores_the_log(self):
        self.usage("--log", self.log)
        good = self.log.read_bytes()
        # The limit cuts the new entry short and leaves part of it behind.
        self.limited(len(good) + 50)
        self.assertEqual(self.log.read_bytes(), good)
        self.assertEqual(self.usage("--log", self.log)["log"]["entries"], 2)

    def test_a_failed_first_entry_creates_no_log(self):
        self.usage("--log", self.log)
        size = self.log.stat().st_size
        self.log.unlink()
        before = sorted(self.root.iterdir())
        self.limited(size - 1)
        self.assertEqual(sorted(self.root.iterdir()), before)
        self.assertEqual(self.usage("--log", self.log)["log"]["entries"], 1)


if __name__ == "__main__":
    unittest.main()
