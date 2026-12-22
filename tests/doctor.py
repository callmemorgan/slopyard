"""Installation checks must never operate on existing project data."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ("yard", "yard-io", "yard-recover", "yard-run")


class Doctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.tools = self.home / "kit/bin"
        self.tools.mkdir(parents=True)
        self.lab = self.home / "trial parent"
        self.lab.mkdir()
        (self.lab / "keep").write_bytes(b"important")
        for name in (*NATIVE, "dev", "yard_doctor.py", "yard_private.py"):
            shutil.copy2(ROOT / name, self.tools / name)
        shutil.copy2(ROOT / "dev", self.tools / "yard-project")
        sums = "".join(f"{hashlib.sha256((self.tools / p).read_bytes()).hexdigest()}  {p}\n" for p in NATIVE)
        self.identity = hashlib.sha256(sums.encode()).hexdigest()
        self.info = self.tools.parent / "runtime.json"
        self.info.write_text(json.dumps({"type": "runtime.v1", "runner": self.identity,
                                         "platform": "linux-" + platform.machine()}))

    def doctor(self, *args, fail=None, packaged=False):
        tool = self.tools / ("yard-project" if packaged else "dev")
        result = subprocess.run([sys.executable, "-B", tool, "doctor", *args], cwd=self.home,
                                env={"PATH": "", "YARD_CHECK_TIMEOUT_SECONDS": "invalid",
                                     "YARD_INPUT_wanted": "irrelevant", "DOCTOR_SENTINEL": "leaked-sentinel"},
                                capture_output=True, timeout=35)
        self.assertEqual((result.returncode, result.stderr), (2 if fail else 0, b""), result)
        doc = json.loads(result.stdout)
        self.assertEqual((doc["type"], doc["ready"]), ("doctor.v1", not fail))
        self.assertNotIn(b"leaked-sentinel", result.stdout)
        if fail:
            self.assertEqual(doc["failure"]["stage"], fail)
            self.assertTrue(doc["failure"]["reason"])
            self.assertTrue(doc["failure"]["hint"])
        else:
            self.assertNotIn("failure", doc)
        return doc

    def unchanged(self):
        self.assertEqual([p.name for p in self.lab.iterdir()], ["keep"])
        self.assertEqual((self.lab / "keep").read_bytes(), b"important")
        self.assertFalse((self.tools / ".yard").exists())
        self.assertFalse((self.tools / ".yard-runs").exists())

    def test_relocated_runtime_and_checkout_with_no_optional_tools(self):
        report = self.doctor(self.lab, "--expect", self.identity)
        self.assertEqual(report["runner"], self.identity)
        self.assertEqual(report["passed"], ["installation", "directory", "store", "workspace",
                                             "checker", "adoption", "backup", "recovery", "cleanup"])
        self.assertEqual(report["optional"], {key: False for key in ("age", "age-keygen", "git", "ssh-keygen")})
        self.assertEqual(report, self.doctor(self.lab, packaged=True))
        with ThreadPoolExecutor(max_workers=4) as pool:
            checks = list(pool.map(lambda i: self.doctor(self.lab, packaged=bool(i % 2)), range(4)))
        self.assertEqual(checks, [report] * 4)
        self.unchanged()

    def test_invalid_bundle_refused_before_native_execution(self):
        # A mismatched helper must not be executed to report the failure.
        witness = self.home / "invoked"
        (self.tools / "yard").write_text(f'#!/bin/sh\n: > "{witness}"\nexit 1\n')
        self.doctor(self.lab, "--expect", self.identity, fail="installation")
        self.doctor(self.lab, packaged=True, fail="installation")
        self.assertFalse(witness.exists())
        (self.tools / "yard-run").unlink()
        self.doctor(self.lab, fail="installation")
        self.unchanged()

    def test_installed_personal_profiles_have_no_implicit_project(self):
        profile = self.home / "personal.json"
        profile.write_text(json.dumps({"type": "yard.private.v1", "vault": "vault"}))

        def request(*args):
            return subprocess.run([sys.executable, self.tools / "yard-project", *args],
                                  cwd=self.home, env={"PATH": ""}, capture_output=True, timeout=12)

        # No project context may be inferred from the working directory
        # or from the location of the package.
        response = request("private", profile, "restore", "a"*64, self.lab / "out", "--with-current")
        self.assertEqual(response.returncode, 1)
        self.assertIn(b"requires --project", response.stderr)
        self.assertFalse(response.stdout)
        self.assertNotEqual(request("current").returncode, 0)
        self.assertFalse((self.home / "vault").exists())
        self.unchanged()

    def test_missing_metadata_or_wrong_platform(self):
        self.info.write_text('{"type":"runtime.v1","runner":"' + self.identity + '","platform":"other"}')
        self.doctor(self.lab, packaged=True, fail="installation")
        self.info.unlink()
        self.doctor(self.lab, packaged=True, fail="installation")
        self.doctor(self.lab, "--expect", "0"*64, fail="installation")
        self.unchanged()

    def test_unavailable_checker_and_failed_launch_cleanup(self):
        bridge = self.tools / "yard-run"
        bridge.rename(self.tools / "original")
        bridge.write_text('#!/bin/sh\n'
                          'if test "$1" = check; then echo unavailable; exit 0; fi\n'
                          'exec "${0%/*}/original" "$@"\n')
        bridge.chmod(0o755)
        report = self.doctor(self.lab, fail="checker")
        self.assertIn("unavailable", report["failure"]["reason"])
        self.unchanged()
        binary = self.tools / "yard"
        binary.write_text("#!/bin/sh\nif test -n \"${DOCTOR_SENTINEL+x}\"; then exit 8; fi\nexit 9\n")
        report = self.doctor(self.lab, fail="store")
        self.assertIn("exited 9", report["failure"]["reason"])
        self.unchanged()

    def test_never_probe_inside_runner_or_private_vault(self):
        self.doctor(self.home / "missing", fail="directory")
        self.doctor(self.lab / "keep", fail="directory")
        for name in (".yard-runs-v1", ".yard-attempt-v1", ".yard-pool-v1", ".yard-private-v1"):
            marker = self.lab / name
            marker.touch()
            child = self.lab / "child"
            child.mkdir()
            self.doctor(child, fail="directory")
            child.rmdir()
            marker.unlink()
        self.unchanged()


if __name__ == "__main__":
    unittest.main()
