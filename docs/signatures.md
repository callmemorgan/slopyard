# Signed offers

An [offer](offers.md) names a set of changes. A detached OpenSSH
signature can also show which trusted key signed those changes for a
particular project. The receiving project chooses its own signer list,
checks and adoption policy. **A signature never approves execution.**

This is optional policy in `./dev --project`. Existing profiles without
an `offers` field continue to accept ordinary ID-pinned offers. A
configured profile requires a signature on every direct incoming offer.
The native commands still assume a trusted local caller.

## Try a round trip

Use a built Yard checkout, Python 3.10+ and OpenSSH with
[`ssh-keygen -Y sign` and `-Y verify`](https://man.openbsd.org/ssh-keygen).
This local trial creates a disposable key. Keep real signing keys under
separate control. Never accept a signing program, project profile,
authorized keys or verifier from the delivered tree.

```sh
set -eu
umask 077
site=$(mktemp -d)
mkdir "$site/source"
echo old > "$site/source/value"
cat > "$site/check" <<'CHECK'
#!/bin/sh
set -eu
read -r value < value
test "$value" = new
CHECK
chmod 700 "$site/check"
ssh-keygen -q -t ed25519 -N '' -f "$site/trial" -C "disposable"
printf 'robot@example.test namespaces="yard-offer-v1@slopyard" ' > "$site/trusted"
cat "$site/trial.pub" >> "$site/trusted"
./dev create "$site/left" --source "$site/source" --check "$site/check"
echo local > "$site/source/extra"
./dev create "$site/right" --source "$site/source" --check "$site/check"
python3 - "$site" <<'PY'
from pathlib import Path
import json, shutil, sys

site = Path(sys.argv[1])
for name, settings in [
    ("left", {"sign_as": "robot@example.test", "signing_key": "../trial"}),
    ("right", {"allowed_signers": "../trusted"}),
]:
    profile = site / name / "project.json"
    project = json.loads(profile.read_text())
    project["offers"] = dict(scope="example/engine", ssh_keygen=shutil.which("ssh-keygen"), **settings)
    profile.write_text(json.dumps(project, indent=2))
PY
left() { ./dev --project "$site/left" "$@"; }
right() { ./dev --project "$site/right" "$@"; }
```

The sender makes a passing change. Exporting an offer never signs it
automatically. Inspect the result and choose which exact ID to sign.

```sh
left start improve value
echo new > "$site/left/runner/runs/improve/work/value"
left finish improve
left review improve
left offer improve "$site/update" > "$site/receipt"
cat "$site/receipt"
offer=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' < "$site/receipt")
left sign improve "$site/update" --expect "$offer"
```

The signer checks that both the local result and the exported file
produce the specified ID. It writes a new `update.sig` beside `update`.
Send both files. Independently decide which ID, scope and signer you
expect. In the example, both runners have access to the same directory.

```sh
right receive contribution "$site/update" --expect "$offer" --from robot@example.test
right verify-offer contribution
right review contribution --restore "$site/view" > "$site/review"
cat "$site/review"
test "$(cat "$site/view/value")" = new
test "$(cat "$site/view/extra")" = local
```

The proposal is still unverified. Only after you trust the resulting
local tree, use its candidate ID to allow checks. The sender's candidate
ID would be wrong because the receiving tree also contains `extra`.

```sh
candidate=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["candidate"])' < "$site/review")
right check reviewed contribution --trust "$candidate"
right adopt reviewed
right inspect
```

## Configure a project

Add an `offers` object to a trusted [project profile](projects.md).
Paths are relative to that profile. Program, key and policy files must
be outside source and runner directories. The sender and receiver can
use different settings and share only the scope and trusted public key.

| Field | Meaning |
| --- | --- |
| `scope` | Required project identifier, up to 128 ASCII characters. Choose a distinct value for each trust domain. |
| `ssh_keygen` | Required path to the trusted OpenSSH executable. |
| `sign_as` | Principal to include in the statement. Required with `signing_key`. |
| `signing_key` | Local private key or public key with its private half in the local SSH agent. Signing is noninteractive. |
| `allowed_signers` | Receiver-owned [allowed signers file](https://man.openbsd.org/ssh-keygen#ALLOWED_SIGNERS). Authenticate keys independently before adding them. |
| `revoked_keys` | Optional OpenSSH revocation file used with `allowed_signers`. |

A project can send, receive or do both. A signing-only configuration
cannot receive contributions. Removing a key from the trusted list or
adding it to the revocation file prevents further authorization with
that key. Rotate policy files only while the runner is stopped.

## What the signature covers

OpenSSH signs the following ASCII statement including the last LF,
under the namespace `yard-offer-v1@slopyard`. Replace the three
uppercase fields with their exact values.

```text
yard-offer-v1
SCOPE
SIGNER
OFFER_ID
```

The signed ID covers the [complete offer bytes](offers.md#file-format).
The signature does not say who wrote the code, what checks ran, when
the change was made or which local tree to adopt. It provides no
confidentiality or automatic freshness. Keep both files private as
needed and track the expected offer ID separately.

The trusted receiver supplies the proof as opaque text in the native
`receive --proof TEXT` option. The ordinary 4096-byte note limit still
applies. The note retains scope, principal and public signature with the
offer ID. A note alone is never proof. `verify-offer` reconstructs the
ID from stored changes and checks the signature against current policy.
This works after removing the delivery files or restoring a backup.
The helper also verifies the origin before checking, rechecking,
replaying or adopting an incoming result. This includes signed results
used in [combined proposals](combination.md) and
[reconciliations](reconciliation.md), which verify them again before
running any check. Local undo remains available
when a signer loses authorization. Undoing that undo would bring their
files back, so it needs the signer again. Existing history stays unchanged.

The project profile and trust files are external to the backup. Keep
them separately. Inspection, ordinary review and recovery of stored
bytes never require the signing key or a live signing service.
