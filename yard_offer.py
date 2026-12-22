"""Optional project policy for detached OpenSSH signatures on Yard offers."""

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path


NAMESPACE = "yard-offer-v1@slopyard"
PRINCIPAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9.@_+-]{0,127}")
SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_-]{0,127}")
ARMOR = re.compile(rb"-----BEGIN SSH SIGNATURE-----\n[A-Za-z0-9+/=\n]+\n-----END SSH SIGNATURE-----\n")


def policy(values, local, source, runner):
    """Resolve only trusted local configuration. Offline inspection needs no files."""
    required = {"scope", "ssh_keygen"}
    files = {"ssh_keygen", "signing_key", "allowed_signers", "revoked_keys"}
    if (not isinstance(values, dict) or not required <= values.keys()
            or values.keys() - files - {"scope", "sign_as"}
            or not isinstance(values["scope"], str) or not SCOPE.fullmatch(values["scope"])
            or ("signing_key" in values) != ("sign_as" in values)
            or ("signing_key" not in values and "allowed_signers" not in values)
            or ("revoked_keys" in values and "allowed_signers" not in values)):
        raise ValueError("expected an offers scope, ssh_keygen and a signing or verification configuration")
    if "sign_as" in values and not principal(values["sign_as"]):
        raise ValueError("invalid offer signer")
    result = values.copy()
    for key in files & values.keys():
        path = local(values[key])
        if path.is_relative_to(source) or path.is_relative_to(runner):
            raise ValueError("keep the signature program, keys and trust files outside source and runner")
        result[key] = path
    return result


def principal(value):
    return isinstance(value, str) and PRINCIPAL.fullmatch(value)


def statement(scope, signer, offer):
    if not principal(signer) or not re.fullmatch("[a-f0-9]{64}", offer):
        raise ValueError("expected a signer and full offer ID")
    return f"yard-offer-v1\n{scope}\n{signer}\n{offer}\n".encode("ascii")


def invoke(program, action, arguments, message):
    # The profile fixes the executable and key paths. Never discover them
    # through PATH, the untrusted offer, or the code under review.
    env = {"PATH": "", "LC_ALL": "C", "SSH_ASKPASS_REQUIRE": "never"}
    if action == "sign" and os.environ.get("SSH_AUTH_SOCK"):
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    try:
        result = subprocess.run(
            [program, "-Y", action, "-n", NAMESPACE, *arguments], input=message, env=env,
            capture_output=True, cwd="/", start_new_session=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("offer signature operation timed out") from exc
    if result.returncode:
        raise ValueError(f"ssh-keygen could not {action} this offer under the current project policy")
    return result.stdout


def read(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError("expected a bounded regular offer or signature file")
        data = handle.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("offer or signature length changed during read")
        return data


def check_armor(signature):
    if len(signature) > 3072 or not ARMOR.fullmatch(signature):
        raise ValueError("expected one armored OpenSSH signature up to 3072 bytes")


def sign(rules, offer, path, writer, store):
    """Sign the ID recomputed from a local result. Publish without overwriting."""
    if "signing_key" not in rules:
        raise ValueError("no signing identity configured")
    dest = Path(str(path) + ".sig")
    if os.path.lexists(dest):
        raise ValueError("signature destination exists")
    if hashlib.sha256(read(path, 64 * 1024 * 1024)).hexdigest() != offer:
        raise ValueError("file differs from the reviewed offer ID")
    signer = rules["sign_as"]
    message = statement(rules["scope"], signer, offer)
    signature = invoke(rules["ssh_keygen"], "sign", ["-f", rules["signing_key"]], message)
    check_armor(signature)
    checksum = hashlib.sha256(signature).hexdigest()
    result = subprocess.run([writer, "pack-write", store, dest, checksum], input=signature,
                            capture_output=True)
    if result.returncode or result.stdout != b"ok\n":
        raise ValueError("could not publish the detached signature")
    return {"type": "signature.v1", "status": "signed", "offer": offer,
            "scope": rules["scope"], "signer": signer, "signature": str(dest)}


def verify(rules, offer, proof):
    """Check the exact signed bytes using today's trusted signer and revocation files."""
    if "allowed_signers" not in rules:
        raise ValueError("no trusted signers configured for incoming offers")
    if not isinstance(proof, str):
        raise ValueError("missing signature proof")
    data = json.loads(proof)
    if (not isinstance(data, dict) or set(data) != {"scope", "signer", "signature"}
            or rules["scope"] != data["scope"] or not isinstance(data["signature"], str)):
        raise ValueError("invalid offer proof or different project scope")
    signer = data["signer"]
    message = statement(rules["scope"], signer, offer)
    signature = data["signature"].encode("ascii")
    check_armor(signature)
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "offer.sig"
        path.write_bytes(signature)
        args = ["-f", rules["allowed_signers"], "-I", signer, "-s", path]
        if "revoked_keys" in rules:
            args.extend(["-r", rules["revoked_keys"]])
        invoke(rules["ssh_keygen"], "verify", args, message)
    return {"type": "signature.v1", "status": "verified", "offer": offer,
            "scope": rules["scope"], "signer": signer}


def incoming(rules, offer, signer, path):
    if not principal(signer):
        raise ValueError("this project requires --from SIGNER")
    signature = read(Path(str(path) + ".sig"), 3072)
    check_armor(signature)
    proof = json.dumps({"scope": rules["scope"], "signer": signer, "signature": signature.decode("ascii")},
                       separators=(",", ":"))
    verify(rules, offer, proof)
    return proof
