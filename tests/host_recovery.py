"""Exercise recovery on a second host using only synthetic project data.

Run separately on each host. The only handoffs are the named data
directories and their independently communicated receipt IDs.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parents[1]
SIGNER = "worker@example.test"
SCOPE = "recovery/trial"
RULES = b"allow\n"
BINARY = bytes(range(256)) * 17
RAW = os.fsdecode(b"raw-\xff\n")
SCRATCH = b"checkpoint only\n"
CHECK = b"""#!/bin/sh
set -eu
echo ran >> "$DRILL_TRACE"
read -r rule < "$YARD_INPUT_rule"
test "$rule" = allow
test -d empty
test -x run
test ! -e scratch
test ! -e .env
read -r result < links/up
case "$result" in
    selected|reviewed|completed) ;;
    *) exit 1 ;;
esac
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, info):
    data = (json.dumps(info, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with path.open("xb") as out:
        out.write(data)
    return sha(data)


def read_pinned(path, identifier, kind):
    require(stat.S_ISREG(path.lstat().st_mode), "expected a regular receipt")
    data = path.read_bytes()
    require(sha(data) == identifier, f"{kind} receipt ID mismatch")
    obj = json.loads(data)
    require(obj["type"] == kind, "unexpected receipt type")
    return obj


def program(name):
    path = shutil.which(name)
    require(path is not None, f"missing {name}")
    return Path(path).absolute()


def run(*args, code=0):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    name = Path(args[0]).name
    if result.returncode != code:
        reason = result.stderr.decode(errors="replace").strip()[-1024:]
        raise ValueError(f"{name} returned {result.returncode}, expected {code}. {reason}")
    if code == 1:
        require(not result.stdout and result.stderr and b"Traceback" not in result.stderr,
                f"expected a clean refusal from {name}")
        return result.stderr
    return result.stdout


def inventory(root):
    """Independent oracle. Include empty directories and never follow a link."""
    result = {}
    for name in root.iterdir():
        mode = name.lstat().st_mode
        if stat.S_ISLNK(mode):
            result[name.name] = ("link", os.readlink(name))
        elif stat.S_ISDIR(mode):
            result[name.name] = ("dir", inventory(name))
        else:
            require(stat.S_ISREG(mode), "unexpected file kind")
            result[name.name] = ("x" if mode & 0o111 else "f", name.read_bytes())
    return result


def model(answer, *, checkpoint=False, continued=False):
    items = {"answer": ("f", answer + b"\n"), "binary": ("f", BINARY),
             RAW: ("f", b"raw name\n"), "empty": ("dir", {}),
             "run": ("x", b"#!/bin/sh\nexit 0\n"),
             "links": ("dir", {"up": ("link", "../answer")})}
    if checkpoint:
        items["scratch"] = ("f", SCRATCH)
    if continued:
        items["receipt"] = ("f", b"new work\n")
    return items


def check_files(root, answer, **flags):
    require(inventory(root) == model(answer, **flags), "file bytes, names, links or modes differ")


def source(root):
    root.mkdir()
    (root / "empty").mkdir()
    (root / "links").mkdir()
    (root / "links/up").symlink_to("../answer")
    (root / "answer").write_bytes(b"initial\n")
    (root / RAW).write_bytes(b"raw name\n")
    (root / "binary").write_bytes(BINARY)
    (root / "run").write_bytes(b"#!/bin/sh\nexit 0\n")
    (root / "run").chmod(0o700)
    check_files(root, b"initial")


def scan(private, *areas):
    """The random synthetic value must never occur in an ordinary artifact."""
    for area in areas:
        paths = area.rglob("*") if area.is_dir() else [area]
        for path in paths:
            if stat.S_ISREG(path.lstat().st_mode):
                require(private not in path.read_bytes(), "synthetic value escaped encrypted history")


class Trial:
    def __init__(self, tools, work):
        self.yard = tools / "yard"
        self.reader = tools / "yard-recover"
        self.dev = tools / ("dev" if (tools / "dev").exists() else "yard-project")
        self.root = work
        self.runner = work / "runner"
        self.store = self.runner / "store"
        self.runs = self.runner / "runs"
        self.profile = work / "project.json"
        self.checker = work / "trusted"
        self.checker.write_bytes(CHECK)
        self.checker.chmod(0o700)
        self.rules = work / "rule"
        self.rules.write_bytes(RULES)
        self.witness = work / "executions"
        os.environ["DRILL_TRACE"] = str(self.witness)
        self.ssh = program("ssh-keygen")

    def native(self, *args):
        return json.loads(run(self.yard, *args))

    def project(self, *args, code=0):
        reply = run(self.dev, "--project", self.profile, *args, code=code)
        return reply if code == 1 else json.loads(reply)

    def configure(self, **policy):
        # Configuration is supplied by this installation. Stored paths
        # cannot select executable code on the receiving machine.
        config = {"type": "yard.project.v1", "source": "input", "runner": "runner",
                  "checks": ["trusted"], "inputs": {"rule": "rule"}}
        if policy:
            config["offers"] = {"scope": SCOPE, "ssh_keygen": str(self.ssh), **policy}
        self.profile.write_text(json.dumps(config))

    def edit(self, name, answer):
        task = self.project("start", name, "answer")
        work = self.runs / task["workspace"]
        (work / "answer").write_bytes(answer + b"\n")
        (work / "scratch").write_bytes(SCRATCH)
        return work

    def finish(self, name):
        proposed = self.project("preview", name)["candidate"]
        result = self.project("finish", name, "--expect", proposed)
        require(result["status"] == "passed" and result["candidate"] == proposed,
                f"unexpected verdict for {name}")
        self.project("clean", name)
        return proposed

    def inspect(self, compiler, *args):
        return self.native("inspect", self.store, self.runs, "--require", compiler, *args)

    def check_snapshot(self, snapshot, answer, **flags):
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            dest = Path(temp) / "files"
            run(self.reader, "restore", self.store, snapshot, dest)
            check_files(dest, answer, **flags)

    def trust(self, key):
        (self.root / "allowed").write_text(f"{SIGNER} namespaces=\"yard-offer-v1@slopyard\" {key}\n")
        self.configure(allowed_signers="allowed")

    def sign(self, media, name):
        path = media / name
        key = self.root / name
        run(self.ssh, "-q", "-t", "ed25519", "-N", "", "-C", "trial", "-f", key)
        self.configure(sign_as=SIGNER, signing_key=name)
        offer = self.project("offer", "ready", path)["id"]
        self.project("sign", "ready", path, "--expect", offer)
        return offer, key.with_suffix(".pub").read_text().strip()


    def prepare(self, media, compiler, expected, recipients):
        """Discard the original runner before the receiver is allowed to start."""
        source(self.root / "input")
        self.runner.mkdir()
        self.configure()
        seed = self.project("seed")
        actual = run(self.yard, "save", self.store, compiler).decode().strip()
        require(actual == expected, "compiler source differs from the trusted snapshot")
        self.edit("first", b"selected")
        selected = self.finish("first")
        adopted = self.project("adopt", "first")
        require(selected == adopted["snapshot"], "incorrect initial selection")
        self.check_snapshot(selected, b"selected")
        self.edit("ready", b"reviewed")
        ready = self.finish("ready")
        self.check_snapshot(ready, b"reviewed")
        work = self.edit("paused", b"checkpoint")
        checkpoint = self.project("checkpoint", "paused")["checkpoint"]
        (work / "answer").write_bytes(b"never checkpointed\n")
        (work / "scratch").unlink()

        offer, key = self.sign(media, "trusted-offer")
        other, foreign = self.sign(media, "other-offer")
        require(other == offer and key != foreign, "expected two signers for the same offer")
        inspection = self.inspect(expected)
        generation = inspection["generation"]
        backup = self.native("backup", self.store, self.runs, media / "vault", "--incremental",
                             "--expect", generation, "--require", expected)
        require(backup["generation"] == generation, "wrong backup generation")

        # Use random, high-entropy test data. Never pass a real credential
        # or a private key to this command on the sending machine.
        secret = secrets.token_hex(32).encode()
        personal = self.root / "personal"
        personal.mkdir()
        value = b"YARD_TEST=" + secret + b"\n"
        (personal / ".env").write_bytes(value)
        saved = self.native("private", "save", media / "encrypted", personal, "--file", ".env",
                            "--recipients", recipients, "--age", program("age"), "--expect", "empty")
        receipt = {"type": "drill.input.v1", "compiler": expected, "generation": generation,
                   "seed": seed["id"], "decision": adopted["id"], "snapshot": selected,
                   "ready": ready, "checkpoint": checkpoint, "offer": offer, "trusted_key": key,
                   "private_version": saved["version"], "private_digest": sha(value),
                   "inspection": inspection, "sender": platform.machine()}
        identifier = write_json(media / "input.json", receipt)
        scan(secret, self.runner, media)
        return {"input": identifier, "generation": generation, "snapshot": selected,
                "decision": adopted["id"], "compiler": expected,
                "payload_bytes": backup["copied_bytes"], "index_bytes": backup["index_bytes"]}

    def restore(self, vault, generation, compiler):
        self.native("verify-backup", vault, generation, "--require", compiler)
        self.native("restore-runner", vault, generation, self.runner, "--require", compiler)
        return self.inspect(compiler, "--expect", generation)

    def check_policy(self, media, expected):
        """The recorded verdict cannot make a moved path or a new signer trustworthy."""
        before = self.project("current")
        require(self.project("status", "ready")["status"] == "passed", "lost passing verdict")
        require(not (self.runs / "paused/work").exists(), "unexpected live work directory")
        drift = self.project("evidence", "ready", code=2)
        require(all(row["status"] == "relocated" for row in drift["inputs"] + drift["checks"]),
                "expected reinstalled programs and policy at new paths")
        self.rules.write_bytes(b"changed\n")
        changed = self.project("evidence", "ready", code=2)
        require(changed["inputs"][0]["status"] == "changed", "input drift not reported")
        self.project("recheck", "bad-input", "ready", code=1)
        self.rules.write_bytes(RULES)
        flags = ("--expect", expected["offer"], "--from", SIGNER)
        error = self.project("receive", "bad-signer", media / "other-offer", *flags, code=1)
        require(b"could not verify" in error, "unrecognized signer was not rejected by verification")
        for name in ("bad-input", "bad-signer"):
            require(not (self.runs / name).exists(), "refusal reserved an attempt")
        require(self.inspect(expected["compiler"]) == expected["inspection"],
                "a rejected operation changed the runner")
        proposal = self.project("receive", "inbox", media / "trusted-offer", *flags)
        require(proposal["status"] == "unverified" and proposal["candidate"] == expected["ready"],
                "unexpected signed proposal")
        self.project("verify-offer", "inbox")
        self.project("adopt", "inbox", code=1)
        require(not self.witness.exists(), "a read or rejected operation executed a checker")
        self.check_snapshot(proposal["candidate"], b"reviewed")
        verified = self.project("check", "verified", "inbox", "--trust", expected["ready"])
        require(verified["status"] == "passed", "rechecking the signed proposal failed")
        fresh = self.project("recheck", "rebound", "ready")
        require(fresh["candidate"] == expected["ready"] and fresh["status"] == "passed"
                and self.project("evidence", "rebound")["match"], "checker rebind failed")
        require(self.project("current") == before, "a check silently adopted a result")

    def continue_work(self, expected):
        resumed = self.project("resume", "replacement", "paused")
        require(resumed["resumed_from"] == expected["checkpoint"], "wrong recovery point")
        work = self.runs / resumed["workspace"]
        check_files(work, b"checkpoint", checkpoint=True)
        (work / "answer").write_bytes(b"completed\n")
        completed = self.finish("replacement")
        self.check_snapshot(completed, b"completed")
        middle = self.project("adopt", "replacement")
        require(middle["previous"] == expected["decision"], "wrong previous decision")
        job = self.project("start", "new-task", "receipt")
        require(job["base"] == completed, "new work did not use the recovered result")
        (self.runs / job["workspace"] / "receipt").write_bytes(b"new work\n")
        current = self.finish("new-task")
        self.check_snapshot(current, b"completed", continued=True)
        final = self.project("adopt", "new-task")
        require(final["snapshot"] == current and final["previous"] == middle["id"], "wrong final result")
        require(self.witness.read_bytes() == b"ran\n" * 4, "unexpected checker invocation count")
        return final

    def recover(self, media, expected, identifier, identity, output):
        vault = media / "vault"
        compiler, base = expected["compiler"], expected["generation"]
        status = json.loads(run(self.dev, "doctor", self.root))
        require(status["ready"], "installation check failed")
        self.trust(expected["trusted_key"])
        # Never walk an unverified directory and follow its links. Transfer
        # only the verified generation to a disposable vault for the fault.
        broken = self.root / "damaged"
        self.native("transfer", vault, base, broken, "--require", compiler)
        victim = broken / ".yard-pool-v1/checkpoints/blobs" / sha(SCRATCH)
        require(victim.read_bytes() == SCRATCH, "unexpected checkpoint test object")
        victim.unlink()
        run(self.yard, "restore-runner", broken, base, self.root / "rejected", code=1)
        require(not (self.root / "rejected").exists(), "published a partial restore")
        report = self.restore(vault, base, compiler)
        require(report == expected["inspection"], "recovered history differs from the sender")
        require(report["decision"] == expected["decision"] and report["snapshot"] == expected["snapshot"],
                "lost the selected decision")
        recovered = self.root / "compiler"
        run(self.reader, "restore", self.store, compiler, recovered)
        actual = run(self.yard, "save", self.root / "isolated", recovered).decode().strip()
        require(actual == compiler, "restored compiler source changed")
        self.check_snapshot(expected["snapshot"], b"selected")
        self.check_policy(media, expected)
        decision = self.continue_work(expected)

        private = self.root / "private-output"
        wrong = self.root / "other-device"
        run(program("age-keygen"), "-o", wrong)
        restore = ("private", "restore", media / "encrypted", expected["private_version"], private,
                   "--age", program("age"), "--identity")
        run(self.yard, *restore, wrong, code=1)
        require(not os.path.lexists(private), "wrong recipient published output")
        self.native(*restore, identity)
        value = (private / ".env").read_bytes()
        require(sha(value) == expected["private_digest"], "wrong private trial value")
        require(stat.S_IMODE((private / ".env").stat().st_mode) == 0o600, "insecure recovered file mode")

        final = self.inspect(compiler)
        target = final["generation"]
        copy = self.root / "outgoing"
        self.native("transfer", vault, base, copy)
        self.native("backup", self.store, self.runs, copy, "--incremental", "--expect", target,
                    "--require", compiler)
        packed = self.native("pack", copy, base, target, output / "changes.pack", "--require", compiler)
        result = {"type": "drill.result.v1", "input": identifier, "generation": target,
                  "snapshot": decision["snapshot"], "decision": decision["id"], "inspection": final,
                  "receiver": platform.machine(), "runner": status["runner"], "pack_bytes": packed["pack_bytes"]}
        digest = write_json(output / "result.json", result)
        scan(value.strip().split(b"=", 1)[1], media, self.runner, copy, output)
        return {"result": digest, "receiver": result["receiver"], "generation": target,
                "decision": result["decision"], "snapshot": result["snapshot"],
                "pack_bytes": result["pack_bytes"], "private_restored": True,
                "refused": ["missing-blob", "changed-input", "unknown-signer", "unchecked-offer",
                            "wrong-identity"]}


    def confirm(self, media, expected, identifier, delivery, result_id):
        result = read_pinned(delivery / "result.json", result_id, "drill.result.v1")
        require(result["input"] == identifier, "return belongs to another input")
        base, compiler = expected["generation"], expected["compiler"]
        target = result["generation"]
        require((delivery / "changes.pack").stat().st_size == result["pack_bytes"], "wrong pack size")
        vault = self.root / "received"
        self.native("transfer", media / "vault", base, vault)
        self.native("unpack", delivery / "changes.pack", target, vault, "--require", compiler)
        verified = self.restore(vault, target, compiler)
        require(verified == result["inspection"] and verified["decisions"] == 4
                and len(verified["attempts"]) == 8,
                "returned history differs from the receiver")
        self.trust(expected["trusted_key"])
        self.project("verify-offer", "inbox")
        current = self.project("current")
        require(current["snapshot"] == result["snapshot"] and current["id"] == result["decision"],
                "lost the returned decision")
        self.check_snapshot(current["snapshot"], b"completed", continued=True)
        for name in ("first", "ready", "verified", "rebound", "replacement", "new-task"):
            task = self.project("status", name)
            require(task["status"] == "passed" and len(task["checks"]) == 1
                    and task["checks"][0]["sha256"] == sha(CHECK)
                    and task["checks"][0]["result"] == "passed"
                    and [(r["name"], r["sha256"]) for r in task["inputs"]] == [("rule", sha(RULES))],
                    f"unexpected checker evidence for {name}")
        self.project("restore", self.root / "old", "--decision", expected["seed"])
        check_files(self.root / "old", b"initial")
        self.project("restore", self.root / "prior", "--decision", expected["decision"])
        check_files(self.root / "prior", b"selected")
        require(self.project("current") == current and not self.witness.exists(),
                "history lookup executed code or moved the selection")
        return {"confirmed": target, "snapshot": current["snapshot"], "decisions": verified["decisions"],
                "receiver": result["receiver"], "reader": platform.machine()}


def rehearse(opts, root):
    """Exercise each phase in a fresh process on one installation."""
    key = root / "device"
    run(program("age-keygen"), "-o", key)
    recipients = root / "recipients"
    recipients.write_bytes(run(program("age-keygen"), "-y", key))
    media, delivery = root / "media", root / "delivery"
    trial = (sys.executable, "-B", Path(__file__).resolve(), "--tools", opts.tools)
    sent = json.loads(run(*trial, "prepare", media, "--compiler", opts.compiler,
                          "--compiler-id", opts.compiler_id, "--recipients", recipients))
    recover = (*trial, "recover", media, delivery, "--identity", key)
    run(*recover, "--expect", "0" * 64, code=1)
    require(not delivery.exists(), "wrong input ID created output")
    result = json.loads(run(*recover, "--expect", sent["input"]))
    key.unlink()
    confirm = (*trial, "confirm", media, delivery, "--expect", sent["input"])
    run(*confirm, "--result", "0" * 64, code=1)
    accepted = json.loads(run(*confirm, "--result", result["result"]))
    require(accepted["confirmed"] == result["generation"] and accepted["snapshot"] == result["snapshot"],
            "return did not confirm")
    return {"rehearsal": "passed", **accepted}


def separate(first, second):
    a, b = first.resolve(), second.resolve()
    require(not a.is_relative_to(b) and not b.is_relative_to(a), "use separate, non-nested directories")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, default=HERE,
                        help="trusted built checkout or installed bin directory")
    sub = parser.add_subparsers(dest="action", required=True)
    prepare = sub.add_parser("prepare", help="create synthetic inputs and retire the sender")
    prepare.add_argument("media", type=Path)
    prepare.add_argument("--recipients", type=Path, required=True, help="public age recipients file")
    local = sub.add_parser("rehearse", help="exercise the complete protocol on one host")
    for mode in (prepare, local):
        mode.add_argument("--compiler", type=Path, required=True, help="clean pinned Slop source")
        mode.add_argument("--compiler-id", required=True)
    restore = sub.add_parser("recover", help="restore independently and return only a delta")
    restore.add_argument("--identity", type=Path, required=True, help="disposable local age identity")
    confirm = sub.add_parser("confirm", help="verify returned data independently")
    confirm.add_argument("--result", required=True, help="trusted result receipt ID")
    for mode in (restore, confirm):
        mode.add_argument("media", type=Path)
        mode.add_argument("delivery", type=Path)
        mode.add_argument("--expect", required=True, help="trusted input receipt ID")
    opts = parser.parse_args()
    os.umask(0o077)
    os.environ.pop("SSH_AUTH_SOCK", None)
    with tempfile.TemporaryDirectory(prefix="yard-drill-") as temp:
        root = Path(temp).resolve()
        if opts.action == "rehearse":
            print(json.dumps(rehearse(opts, root), separators=(",", ":")))
            return
        trial = Trial(opts.tools.resolve(strict=True), root)
        media = opts.media.absolute()
        separate(media, root)
        if opts.action == "prepare":
            separate(media, opts.compiler)
            media.mkdir(mode=0o700)
            result = trial.prepare(media, opts.compiler.resolve(strict=True), opts.compiler_id,
                                   opts.recipients.resolve(strict=True))
        else:
            expected = read_pinned(media / "input.json", opts.expect, "drill.input.v1")
            delivery = opts.delivery.absolute()
            separate(media, delivery)
            separate(delivery, root)
            if opts.action == "recover":
                separate(media, opts.identity)
                delivery.mkdir(mode=0o700)
                result = trial.recover(media, expected, opts.expect, opts.identity.resolve(strict=True),
                                       delivery)
            else:
                result = trial.confirm(media, expected, opts.expect, delivery, opts.result)
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"host recovery trial failed. {exc}") from exc
