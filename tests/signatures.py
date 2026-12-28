"""Signed exchanges between two local projects, without Git or an SSH agent."""

import hashlib
import json
import shutil
import subprocess
import unittest

from yard_first import ROOT, ProjectCase

KEYGEN = shutil.which("ssh-keygen")
NAME = "robot@example.test"
SCOPE = "alpha/builds"
NAMESPACE = "yard-offer-v1@slopyard"


@unittest.skipUnless(KEYGEN, "requires ssh-keygen")
class Signed(ProjectCase):
    def setUp(self):
        super().setUp()
        shutil.copy2(ROOT / "yard_offer.py", self.tools / "yard_offer.py")
        self.key = self.tmp / "disposable"
        self.public = self.tmp / "disposable.pub"
        self.allowed = self.tmp / "trusted"
        self.revoked = self.tmp / "removed"
        self.revoked.touch()
        subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", self.key],
                       check=True, env={"PATH": ""}, timeout=10)
        # The receiver accepts two principals for the same key. The
        # statement must still bind the exact expected principal.
        self.allowed.write_text(f"{NAME},another {self.public.read_text()}")
        self.sender_id = self.create()["id"]
        self.receiver = self.tmp / "second"
        (self.source / "local").write_text("unrelated\n")
        self.original = self.cli("create", self.receiver, *self.flags)
        self.incoming = self.receiver / "runner/runs"
        self.configure_signers(self.site, sign_as=NAME, signing_key="../disposable")
        self.trust = dict(allowed_signers="../trusted", revoked_keys="../removed")
        self.configure_signers(self.receiver, **self.trust)
        self.sender_result = self.change("send")
        self.offer = self.tmp / "message"
        self.sig = self.tmp / "message.sig"
        self.oid = self.dev("offer", "send", self.offer)["id"]
        self.sign = ("sign", "send", self.offer, "--expect", self.oid)
        self.delivery = ("receive", "inbox", self.offer, "--expect", self.oid, "--from", NAME)
        self.witness.unlink()

    def configure_signers(self, project, **values):
        path = project / "project.json"
        profile = json.loads(path.read_text())
        profile["offers"] = {"scope": SCOPE, "ssh_keygen": KEYGEN, **values}
        path.write_text(json.dumps(profile))

    def peer(self, *args, **kw):
        return self.dev(*args, project=self.receiver, **kw)

    def send(self):
        signed = self.dev(*self.sign)
        self.assertEqual(signed["signature"], str(self.sig))
        self.assertEqual((signed["signer"], signed["scope"]), (NAME, SCOPE))
        self.assertEqual(self.sig.stat().st_mode & 0o777, 0o400)
        self.assertEqual(self.oid, hashlib.sha256(self.offer.read_bytes()).hexdigest())
        return signed

    def test_openssh_round_trip_and_recovery_without_sender_or_files(self):
        self.send()
        statement = f"yard-offer-v1\n{SCOPE}\n{NAME}\n{self.oid}\n".encode()
        subprocess.run([KEYGEN, "-Y", "verify", "-I", NAME, "-f", self.allowed, "-n", NAMESPACE,
                        "-s", self.sig], input=statement, check=True, capture_output=True, env={"PATH": ""})
        incoming = self.peer(*self.delivery)
        self.assertEqual(incoming, self.peer(*self.delivery))
        self.assertEqual(incoming["status"], "unverified")
        self.assertFalse(self.witness.exists())
        self.assertNotIn(str(self.allowed), incoming["note"])
        self.assertNotIn(str(self.key), incoming["note"])
        self.assertNotIn(NAME.encode(), self.offer.read_bytes())
        self.offer.unlink()
        self.sig.unlink()
        self.key.unlink()
        shutil.rmtree(self.site)
        self.public.unlink()
        # Copy only the receiving history and its separately trusted policy.
        backup = self.peer("backup", "vault", "--incremental")
        self.cli("restore-runner", "vault", backup["generation"], "moved", native=True)
        config = self.receiver / "project.json"
        settings = json.loads(config.read_text())
        config.write_text(json.dumps({**settings, "runner": "../moved"}))
        shutil.rmtree(self.receiver / "runner")
        proof = self.peer("verify-offer", "inbox")
        self.assertEqual((proof["signer"], proof["scope"], proof["offer"]), (NAME, SCOPE, self.oid))
        review = self.peer("review", "inbox", "--restore", "review")
        self.assertTrue(review["has_proof"])
        self.assertNotEqual(review["candidate"], self.sender_result["candidate"])
        self.assertFalse(self.witness.exists())
        checked = self.peer("check", "approved", "inbox", "--trust", review["candidate"])
        self.assertEqual(checked["status"], "passed")
        self.assertEqual(self.witness.read_text(), "desired\n")
        self.assertEqual(self.peer("adopt", "approved")["snapshot"], review["candidate"])
        self.assertTrue(self.peer("inspect")["complete"])

    def test_refuse_wrong_scope_principal_id_and_changed_bytes_before_reservation(self):
        self.peer(*self.delivery, fail=True)
        self.send()
        expected = self.peer("inspect")
        self.peer(*self.delivery[:-2], fail=True)
        self.peer(*self.delivery[:-1], "another", fail=True)
        self.peer(*self.delivery[:-1], "*", fail=True)
        self.peer(*self.delivery[:4], "0"*64, "--from", NAME, fail=True)
        self.configure_signers(self.receiver, scope="another", **self.trust)
        self.peer(*self.delivery, fail=True)
        self.configure_signers(self.receiver, **self.trust)
        original = self.offer.read_bytes()
        self.offer.chmod(0o600)
        self.offer.write_bytes(original + b"changed")
        self.peer(*self.delivery, fail=True)
        self.offer.write_bytes(original)
        detached = self.sig.read_bytes()
        self.sig.chmod(0o600)
        for invalid in (b"unrelated", detached[:30], detached + b"\n", b"A" * 4096):
            self.sig.write_bytes(invalid)
            self.peer(*self.delivery, fail=True)
        self.sig.unlink()
        outside = self.tmp / "other"
        outside.write_bytes(detached)
        self.sig.symlink_to(outside)
        self.peer(*self.delivery, fail=True)
        self.assertFalse((self.incoming / "inbox").exists())
        self.assertEqual(self.peer("inspect"), expected)
        self.assertFalse(self.witness.exists())

    def test_changed_authorization_blocks_pending_work_and_leaves_verdict_intact(self):
        self.send()
        proposal = self.peer(*self.delivery)
        check = ("check", "verified", "inbox", "--trust", proposal["candidate"])
        self.revoked.write_bytes(self.public.read_bytes())
        self.peer("verify-offer", "inbox", fail=True)
        self.peer(*check, fail=True)
        self.assertFalse(self.witness.exists())
        self.assertFalse((self.incoming / "verified").exists())
        self.revoked.write_bytes(b"")
        verdict = self.peer(*check)
        again = self.peer("recheck", "again", "verified")
        replay = self.peer("replay", "moved", "again")
        self.assertEqual(replay["candidate"], again["candidate"])
        self.witness.unlink()
        self.allowed.write_bytes(b"")
        for name in ("verified", "again", "moved"):
            self.peer("adopt", name, fail=True)
            self.peer("recheck", "bypass", name, "--refresh-inputs", fail=True)
            self.peer("replay", "bypass", name, fail=True)
        self.assertFalse(self.witness.exists())
        self.assertFalse((self.incoming / "bypass").exists())
        self.assertEqual(self.peer("status", "verified"), {k: v for k, v in verdict.items() if k != "offer"})
        self.assertEqual(self.peer("current")["id"], self.original["id"])
        self.assertTrue(self.peer("inspect")["complete"])
        self.assertTrue(self.peer("review", "inbox")["has_proof"])
        self.allowed.write_text(f"{NAME} {self.public.read_text()}")
        self.peer("adopt", "verified")
        self.revoked.write_bytes(self.public.read_bytes())
        # A local reversal can still be checked. This checker requires
        # the new value, so the inverse runs and receives a real failure.
        reverse = self.peer("undo", "reverse", "verified", fail=True)
        self.assertEqual(json.loads(reverse.stdout)["status"], "failed")
        self.assertEqual(self.witness.read_text(), "old\n")

    def test_combining_cannot_discard_a_signer_requirement(self):
        self.send()
        self.check.write_text('#!/bin/sh\nset -eu\ntest -s value\necho ran >> "$WITNESS"\n')
        imported = self.peer(*self.delivery)
        self.peer("check", "accepted", "inbox", "--trust", imported["candidate"])
        self.peer("start", "own", "extra")
        (self.incoming / "own/work/extra").touch()
        self.peer("finish", "own")
        combined = self.peer("combine", "together", "own", "accepted")
        self.witness.unlink()
        self.revoked.write_bytes(self.public.read_bytes())
        verify = ("check", "all", "together", "--trust", combined["candidate"])
        self.peer(*verify, fail=True)
        self.assertFalse(self.witness.exists())
        self.assertFalse((self.incoming / "all").exists())
        self.revoked.write_bytes(b"")
        self.peer(*verify)
        self.revoked.write_bytes(self.public.read_bytes())
        self.peer("adopt", "all", fail=True)
        self.assertEqual(self.peer("current")["id"], self.original["id"])
        self.assertTrue(self.peer("inspect")["complete"])

    def test_a_revoked_signer_cannot_run_through_a_reconciliation(self):
        self.send()
        self.check.write_text('#!/bin/sh\nset -eu\ntest -s value\necho ran >> "$WITNESS"\n')
        imported = self.peer(*self.delivery)
        self.peer("check", "accepted", "inbox", "--trust", imported["candidate"])
        self.peer("start", "own", "value")
        (self.incoming / "own/work/value").write_text("own\n")
        self.peer("finish", "own")
        self.peer("reconcile", "merge", "own", "accepted")
        self.peer("reconcile", "open", "own", "accepted")
        self.peer("checkpoint", "open")
        answer = ("ready", "--output", "value", "--note", "both")
        self.peer("finish", "merge", *answer)
        self.witness.unlink()
        self.revoked.write_bytes(self.public.read_bytes())
        # The signer's file is already in the workspace. Nothing may run it.
        for args in (("finish", "open", *answer), ("resume", "next", "open"), ("recheck", "next", "merge"),
                     ("replay", "next", "merge"), ("reconcile", "next", "own", "accepted"), ("adopt", "merge")):
            with self.subTest(args=args):
                self.peer(*args, fail=True)
        self.assertFalse(self.witness.exists())
        self.assertFalse((self.incoming / "next").exists())
        self.assertEqual(self.peer("status", "open")["status"], "working")
        # Closing without running anything still works.
        self.assertEqual(self.peer("finish", "open", "infeasible", "--note", "revoked")["status"], "infeasible")
        self.revoked.write_bytes(b"")
        self.peer("adopt", "merge")
        self.assertTrue(self.peer("inspect")["complete"])

    def test_undoing_an_undo_needs_the_signer_again(self):
        self.send()
        self.check.write_text('#!/bin/sh\nset -eu\ntest -s value\necho ran >> "$WITNESS"\n')
        imported = self.peer(*self.delivery)
        self.peer("check", "accepted", "inbox", "--trust", imported["candidate"])
        self.peer("adopt", "accepted")
        self.revoked.write_bytes(self.public.read_bytes())
        self.peer("undo", "removed", "accepted")
        self.peer("adopt", "removed")
        self.witness.unlink()
        # This would run and return the files their signer lost the right to send.
        self.peer("undo", "returned", "removed", fail=True)
        self.assertFalse(self.witness.exists())
        self.assertFalse((self.incoming / "returned").exists())
        self.revoked.write_bytes(b"")
        self.assertEqual(self.peer("undo", "returned", "removed")["candidate"], imported["candidate"])
        self.revoked.write_bytes(self.public.read_bytes())
        self.peer("adopt", "returned", fail=True)

    def test_no_automatic_signing_no_overwrite_and_no_key_in_source(self):
        self.assertFalse(self.sig.exists())
        self.dev(*self.sign[:-1], "0"*64, fail=True)
        self.assertFalse(self.sig.exists())
        self.configure_signers(self.site, signing_key="../source tree/value", sign_as=NAME)
        self.dev(*self.sign, fail=True)
        self.configure_signers(self.site, signing_key="../disposable", sign_as=NAME)
        self.offer.chmod(0o600)
        raw = self.offer.read_bytes()
        self.offer.write_bytes(raw + b"more")
        self.dev(*self.sign, fail=True)
        self.assertFalse(self.sig.exists())
        self.offer.write_bytes(raw)
        self.send()
        signed = self.sig.read_bytes()
        self.dev(*self.sign, fail=True)
        self.assertEqual(signed, self.sig.read_bytes())
        for bad in ({"scope": ""}, {"scope": "unsafe\nscope"}, {"unknown": "x"},
                    {"allowed_signers": "runner/malicious"}, {"sign_as": NAME},
                    {"ssh_keygen": "../source tree/value"}, {"sign_as": "*", "signing_key": "../disposable"}):
            self.configure_signers(self.receiver, **{**self.trust, **bad})
            self.peer("inspect", fail=True)
        self.assertFalse(self.witness.exists())

    def test_untrusted_note_cannot_attach_a_valid_signature_to_another_result(self):
        self.send()
        imported = self.peer(*self.delivery)
        note = json.loads(imported["note"])
        self.assertIn("proof", note)
        other = self.tmp / "other"
        shutil.copytree(self.source, other, symlinks=True)
        (other / "value").write_text("unrelated proposal\n")
        store = self.receiver / "runner/store"
        base = self.original["snapshot"]
        settings = json.loads((self.receiver / "project.json").read_text())
        template = settings["templates"][".env.example"]
        replacement = subprocess.check_output([self.tools / "yard", "save", store, other,
                                               "--template", ".env.example", template]).decode().strip()
        fake = self.cli("propose", store, self.incoming, "unrelated", "yard/" + self.original["id"],
                        base, base, replacement, "--allow", "value", "--note", imported["note"], native=True)
        self.peer("verify-offer", "unrelated", fail=True)
        self.peer("check", "bypass", "unrelated", "--trust", fake["candidate"], fail=True)
        self.assertFalse((self.incoming / "bypass").exists())
        self.assertFalse(self.witness.exists())


if __name__ == "__main__":
    unittest.main()
