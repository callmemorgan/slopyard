"""Checker paths are rebound by digest when a runner and its tools move."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YARD = ROOT / "yard"
UNIT = "read -r value < file\ntest \"$value\" != bad"
LINT = "test ! -e draft"
OPS = ("resume", "recheck", "replay", "undo")


def executable(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o700)
    return path


def flags(name, paths):
    return [arg for path in paths for arg in (name, path)]


def results(record):
    return [check["result"] for check in record["checks"]]


def programs(record):
    return [check["program"] for check in record["checks"]]


class Portable(unittest.TestCase):
    """One site holds the store, the runner and its checkers. It is renamed
    as a whole, so no recorded checker path survives, and Git is absent."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.place("first site")
        source = self.site / "input"
        source.mkdir(parents=True)
        (source / "file").write_text("base\n")
        self.tools.mkdir()
        # Two of the three pinned programs have the same bytes.
        for name, body in (("unit", UNIT), ("lint", LINT), ("twin", UNIT)):
            executable(self.tools / name, body)
        self.base = self.cli("save", self.store, source).strip().decode()
        self.seed = self.call("seed", self.base)
        checks = flags("--check", self.checkers())
        self.call("start", "a", "edit", self.base, "--fixed", "file", *checks)
        (self.runs / "a/work/file").write_text("new\n")
        self.done = self.call("finish", "a", "ready")
        self.assertEqual(self.done["status"], "passed")
        self.call("start", "w", "draft", self.base, "--allow", "file", "--allow", "note", *checks)
        (self.runs / "w/work/draft").write_text("first\n")
        self.open = self.call("checkpoint", "w", "--note", "halfway")
        self.pins = [check["sha256"] for check in self.done["checks"]]
        self.records = self.states()
        self.original_paths = [str(p) for p in self.checkers()]
        self.before = self.call("inspect")
        self.site.rename(self.root / "second site")
        self.place("second site")

    def place(self, name):
        self.site = self.root / name
        self.store, self.runs, self.tools = (self.site / n for n in ("store", "runs", "tools"))

    def checkers(self):
        return [self.tools / name for name in ("unit", "lint", "twin")]

    def states(self):
        return {key: (self.runs / key / "state").read_bytes() for key in ("a", "w")}

    def cli(self, *args, fail=False, yard=YARD, env=()):
        result = subprocess.run([yard, *args], capture_output=True, cwd=self.root, timeout=20,
                                check=False, env={"PATH": "", **dict(env)})
        if fail:
            self.assertGreater(result.returncode, 0, (args, result.stdout))
            self.assertEqual(result.stdout, b"", args)
            self.assertTrue(result.stderr, args)
        else:
            self.assertEqual((result.returncode, result.stderr), (0, b""), (args, result))
        return result.stdout

    def call(self, op, *args, **kw):
        raw = self.cli(op, self.store, self.runs, *args, **kw)
        return json.loads(raw) if raw else None

    def derive(self, op, key, *paths, base=None, **kw):
        prior = "w" if op == "resume" else "a"
        middle = ("job", base or self.base) if op in ("replay", "undo") else ()
        return self.call(op, key, prior, *middle, *flags("--rebind", paths), **kw)

    def unchanged(self):
        self.assertEqual(self.states(), self.records)
        self.assertEqual(self.call("status", "a"), self.done)
        self.assertEqual(programs(self.done), self.original_paths)

    def test_missing_programs_are_unavailable_without_a_binding(self):
        moved = self.call("inspect", "--expect", self.before["generation"])
        self.assertEqual(moved, self.before)
        stale = self.derive("recheck", "stale")
        self.assertEqual((stale["status"], results(stale)), ("unverified", ["unavailable"] * 3))
        self.assertEqual(stale["checks"], [{**c, "result": "unavailable"}
                                           for c in self.done["checks"]])
        self.call("adopt", "stale", self.seed["id"], fail=True)
        kept = self.derive("resume", "kept")
        self.assertEqual(kept["checks"], self.open["checks"])
        (self.runs / "kept/work/file").write_text("new\n")
        closed = self.call("finish", "kept", "ready", "--output", "file")
        self.assertEqual((closed["status"], results(closed)), ("unverified", ["unavailable"] * 3))
        self.unchanged()

    def test_binding_must_match_every_pin_in_order(self):
        unit, lint, twin = self.checkers()
        spare = shutil.copy2(unit, self.tools / "spare")
        forged = executable(self.tools / "forged", "exit 0")
        plain = shutil.copy2(unit, self.tools / "plain")
        plain.chmod(0o600)
        refused = {
            "too few": (unit, lint),
            "too many": (unit, lint, twin, spare),
            "reordered": (lint, unit, twin),
            "repeated path": (unit, lint, unit),
            "user-supplied bytes": (forged, lint, twin),
            "relative": ("second site/tools/unit", lint, twin),
            "missing": (self.tools / "absent", lint, twin),
            "not executable": (plain, lint, twin),
        }
        for op in OPS:
            for reason, paths in refused.items():
                with self.subTest(op=op, reason=reason):
                    self.derive(op, "bad", *paths, fail=True)
        # A recheck either rebinds the pinned programs or names new ones.
        bound, fresh = flags("--rebind", self.checkers()), ["--check", forged]
        for mixed in (bound + fresh, fresh + bound):
            self.call("recheck", "bad", "a", *mixed, fail=True)
        self.call("recheck", "bad", "a", "--rebind", fail=True)
        self.call("status", "bad", fail=True)
        self.assertFalse((self.runs / "bad").exists())
        self.assertEqual(self.call("inspect"), self.before)
        self.assertEqual(self.call("current"), self.seed)
        self.unchanged()

    def test_ineligible_requests_leave_no_ambiguous_names(self):
        self.call("start", "empty", "edit", self.base, *flags("--check", self.checkers()))
        self.call("propose", "external", "job", self.base, self.base, self.done["candidate"],
                  "--allow", "file")
        before = self.call("inspect")
        bound = flags("--rebind", self.checkers())
        for op, source, rest in (("resume", "empty", bound),
                                 ("recheck", "w", bound),
                                 ("recheck", "external", []),
                                 ("undo", "w", ["job", self.base, *bound]),
                                 ("replay", "a", ["invalid job", self.base, *bound])):
            with self.subTest(operation=op, source=source):
                self.call(op, "bad", source, *rest, fail=True)
                self.assertFalse((self.runs / "bad").exists())
        self.assertEqual(self.call("inspect"), before)

    def test_bound_attempts_verify_and_can_be_adopted(self):
        tools = self.checkers()
        bound = [str(path) for path in tools]
        again = self.derive("recheck", "again", *tools)
        self.assertEqual((again["from"], again["candidate"]), ("a", self.done["candidate"]))
        chosen = self.call("adopt", "again", self.seed["id"])
        # Same bytes at either path satisfy the first and last pins.
        back = self.derive("undo", "back", *reversed(tools), base=chosen["snapshot"])
        self.assertEqual((back["derivation"], back["candidate"]), ("undo", self.base))
        self.assertEqual(programs(back), bound[::-1])
        restored = self.call("adopt", "back", chosen["id"])
        forward = self.derive("replay", "forward", *tools)
        self.assertEqual((forward["derivation"], forward["candidate"]),
                         ("replay", self.done["candidate"]))
        for record in (again, back, forward):
            self.assertEqual((record["status"], results(record)), ("passed", ["passed"] * 3))
            self.assertEqual((record["from"], record["allowed"]), ("a", ["file"]))
            self.assertIsNone(record["workspace"])
        self.assertEqual((programs(again), programs(forward)), (bound, bound))

        resumed = self.derive("resume", "r", *tools)
        self.assertEqual(programs(resumed), bound)
        for field in ("job", "base", "fixed", "allowed", "checkpoint", "checkpoint_note"):
            self.assertEqual(resumed[field], self.open[field], field)
        self.assertEqual((resumed["from"], resumed["resumed_from"]), ("w", self.open["checkpoint"]))
        work = self.runs / "r/work"
        self.assertEqual((work / "draft").read_text(), "first\n")
        (work / "file").write_text("later\n")
        (work / "note").write_text("kept out\n")
        # A program that changes after its binding no longer matches its pin.
        executable(tools[1], "exit 0")
        drifted = self.call("finish", "r", "ready", "--output", "file")
        self.assertEqual((drifted["status"], results(drifted)),
                         ("unverified", ["passed", "unavailable", "passed"]))
        self.call("adopt", "r", restored["id"], fail=True)
        self.derive("recheck", "bad", *tools, fail=True)
        # Naming the changed program is a deliberate new pin.
        fresh = self.call("recheck", "fresh", "r", *flags("--check", tools))
        self.assertEqual((fresh["status"], fresh["candidate"]), ("passed", drifted["candidate"]))
        self.assertEqual(fresh["allowed"], ["file", "note"])
        final = self.call("adopt", "fresh", restored["id"])
        self.assertEqual(final["snapshot"], drifted["candidate"])

        report = self.call("inspect")
        self.assertTrue(report["complete"])
        pins = {a["attempt"]: a["pins"] for a in report["attempts"]}
        replaced = [self.pins[0], fresh["checks"][1]["sha256"], self.pins[2]]
        self.assertNotEqual(replaced, self.pins)
        self.assertEqual(pins.pop("fresh"), replaced)
        self.assertEqual(set(pins), {"a", "w", "again", "back", "forward", "r"})
        self.assertEqual(list(pins.values()), [self.pins] * 6)
        self.assertEqual({a["base"] for a in report["attempts"]}, {self.base, chosen["snapshot"]})
        self.unchanged()

    def test_interrupted_resume_replays_only_its_own_binding(self):
        # Stop between restoring the work directory and releasing it.
        for tool in ("yard", "yard-io", "yard-run"):
            shutil.copy2(ROOT / tool, self.root / tool)
        executable(self.root / "yard-recover",
                   '"$RECOVER" "$@"\nif [ "$1" = restore ]; then kill -KILL $$; fi')
        stop = {"yard": self.root / "yard", "env": {"RECOVER": str(ROOT / "yard-recover")}}
        tools = self.checkers()
        elsewhere = [shutil.copy2(tool, self.site / tool.name) for tool in tools]
        self.derive("resume", "c", fail=True, **stop)
        self.assertEqual(self.call("status", "c")["status"], "preparing")
        self.derive("resume", "b", *tools, fail=True, **stop)
        for key in ("b", "c"):
            self.assertEqual(self.call("status", key)["status"], "preparing")
        # The parent moves on before either preparation is retried.
        (self.runs / "w/work/draft").write_text("second\n")
        later = self.call("checkpoint", "w")["checkpoint"]
        self.assertNotEqual(later, self.open["checkpoint"])
        vault, dest = self.root / "vault", self.root / "recovered"
        saved = self.call("backup", vault)
        receipt = json.loads(self.cli("restore-runner", vault, saved["generation"], dest))
        self.assertEqual({p["attempt"]: p["action"] for p in receipt["pending"]},
                         {"b": "retry", "c": "retry", "w": "resume"})
        self.store, self.runs = dest / "store", dest / "runs"
        self.assertFalse((self.runs / "b/work").exists())
        for paths in ((), elsewhere, tools[:2], reversed(tools)):
            self.derive("resume", "b", *paths, fail=True)
        for paths in (tools, elsewhere):
            self.derive("resume", "c", *paths, fail=True)
        self.call("resume", "b", "a", *flags("--rebind", tools), fail=True)
        for key, paths in (("b", tools), ("c", ())):
            self.assertEqual(self.call("status", key)["status"], "preparing")
            ready = self.derive("resume", key, *paths)
            self.assertEqual((ready["status"], ready["from"]), ("working", "w"))
            self.assertEqual(ready["resumed_from"], self.open["checkpoint"])
            self.assertEqual((self.runs / key / "work/draft").read_text(), "first\n")
            self.derive("resume", key, *paths, fail=True)
        self.assertEqual(programs(self.call("status", "b")), [str(p) for p in tools])
        self.assertEqual(self.call("status", "c")["checks"], self.open["checks"])
        self.assertEqual(self.call("resume", "d", "w")["resumed_from"], later)
        self.assertEqual(self.states()["a"], self.records["a"])


if __name__ == "__main__":
    unittest.main()
