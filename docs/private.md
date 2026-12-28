# Private configuration history

A private version remembers a selected set of configuration files. It has
its own encrypted vault, recipients and history. A project snapshot never
points into that history. Rolling the source back, moving a runner and
publishing to GitHub leave private versions alone.

Use one vault per audience. Use [age](https://github.com/FiloSottile/age)
and `age-keygen` on trusted machines. The four ordinary Yard executables
remain sufficient to transfer a history or verify its stored bytes.
`make check-private` exercises the full workflow with disposable keys and
a local Git remote.

## Try a private version

This example uses synthetic data. Keep real identity files outside source
trees, checkouts, runners and vaults. Keep an independent, protected
recovery identity. Losing every matching identity loses access to those
versions.

```sh
set -eu
umask 077
site=$(mktemp -d)
mkdir "$site/app"
age_bin=$(command -v age)
age-keygen -o "$site/device.key"
age-keygen -y "$site/device.key" > "$site/recipients"

printf 'public source\n' > "$site/app/main"
source_id=$(./yard save "$site/store" "$site/app")
printf 'EXAMPLE=one\n' > "$site/app/.env"
./yard private save "$site/personal" "$site/app" --file .env \
    --age "$age_bin" --recipients "$site/recipients" --expect empty
```

Keep the returned `version` ID somewhere you trust independently of the
vault. The ID names the encrypted version, even when several versions
have identical file contents. Neither the configuration values nor their
plaintext hashes appear in the receipt. The following commands use a
shell variable `first` containing the initial ID.

```sh
first=$(./yard private current "$site/personal" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
printf 'EXAMPLE=two\n' > "$site/app/.env"
./yard private save "$site/personal" "$site/app" --file .env \
    --age "$age_bin" --recipients "$site/recipients" --expect "$first"
./yard private history "$site/personal"
```

Only the example's JSON extraction needs Python. A runner can read the
single response line directly. Supply `--expect empty` for first use or
`--expect VERSION` to guard against a stale assignment. Without it, Yard
uses the current version it read at the start of the command. A second
writer cannot replace a more recent selection silently.

Each save records **the complete selected set**. Repeat `--file` for every
file to include, such as `--file .env --file service/.env.local`. A missing
file fails the save. Omit a file from a later selection to leave it out
of that version. Earlier versions remain available.

- Select 1–64 non-executable, single-link regular files. Keep the tree
  quiet. Only relative paths ending in `.env` or `.env.*` are accepted.
  `.env.example` remains governed by [template pins](projects.md#templates-are-explicit-inputs).
  Symlinks, reserved parents, traversal and duplicates fail.
- The encoded plaintext including paths and headers must fit in 512 KiB.
  File contents are opaque bytes. Yard never interprets shell syntax.
- Use an absent vault under an existing directory or a separate, empty,
  owner-only directory. Keep it outside the source and all other stores.
  Supply absolute paths to a trusted age executable and recipients file.
  Use native age keys. A recipients file lists public keys, one per line.
  Every listed recipient can decrypt the new version.

## Remember the selection outside the project

The optional Python helper can keep the approved file set, vault and
local key locations in a personal profile. Continuing the example above,
run from a Yard checkout and keep the profile outside the checkout.
With an [installed runtime](installation.md#use-a-personal-profile),
replace `./dev private` with `yard-project private` and `./yard` with
`yard`. The standalone profile needs no project. Use an explicit
`--project` when adding the adopted source to a restore.

```sh
cat > "$site/personal.json" <<JSON
{
  "type": "yard.private.v1",
  "vault": "personal",
  "root": "app",
  "files": [".env"],
  "age": "$age_bin",
  "recipients": "recipients",
  "identity": "device.key"
}
JSON
personal() { ./dev private "$site/personal.json" "$@"; }
personal current
personal history
personal verify "$first" --decrypt
```

After editing a selected file, `personal save` records a new version.
Use `personal save --expect VERSION` to guard a particular update.
An agent can keep using the same approved selection without a list of
command-line paths. Ordinary tasks receive no private files.

| Operation | Additional profile fields beyond `type` and `vault` |
| --- | --- |
| `current`, `history`, `verify VERSION`, `transfer VERSION DEST` | None |
| `save [--expect empty or VERSION]` | `root`, `files`, `age`, `recipients` |
| `verify VERSION --decrypt`, `restore VERSION DEST [--with-current]` | `age`, `identity` |
| [`rekey CURRENT`, `export VERSION NEW_VAULT`](rotation.md) | `age`, `identity`, `recipients` and optional `check_identity` |

All settings are local and trusted. The file is a JSON object up to
64 KiB. Use literal paths, with each entry in `files` relative to
`root` and all other relative settings anchored at the profile's directory.
Explicit command-line destinations are relative to the caller. Keep the
profile, age installation, keys, vault and restored views outside the
project, source and runner trees. Never accept these settings from a
candidate. A device that only carries encrypted history can use a
two-field profile and hold no key.

For a [configured project](projects.md), use
`./dev --project CONFIG private PROFILE restore VERSION DEST --with-current`
to combine a private version with the currently adopted source. The
response includes the selected public snapshot ID. The project never
records the private ID. You can also use `--runner DIR` to take the source
from a recovered runner. Omit `--with-current` to restore configuration
alone. No command changes an existing work tree or selects a different
source revision.

## Move encrypted history

```sh
latest=$(./yard private current "$site/personal" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
./yard private transfer "$site/personal" "$latest" "$site/second"
./yard private verify "$site/second" "$latest"
./yard private verify "$site/second" "$latest" \
    --age "$age_bin" --identity "$site/device.key"
```

`transfer` checks the named chain and supplies all versions missing from
the receiver's selected history. The destination must be empty, identical
or a predecessor. Divergent histories and attempts to roll an existing
vault back are refused. An interrupted transfer can be repeated. A lost
reply can be reconciled with `current` and the independently recorded ID.
After a lost save reply, inspect the history before starting a new save.

Verification without a key checks the envelope digests and the entire
parent chain. With an identity it also decrypts and validates the selected
version. Earlier versions may have different recipients. An identity
file must be private to its owner. A keyless transfer never needs the
identity file, recipients file, compiler or project store.

To enroll another device, generate its identity there. Authenticate the
public key separately, add it to the trusted recipients file and
[rekey the current configuration](rotation.md). To give a device just
one version, export a new encrypted root. Removing a recipient affects
**future versions only**. Previously
authorized parties can still read the old copies. Rotate credentials at
their issuer when access changes. No operation revokes an issued
credential, erases historical ciphertext or synchronizes a secret by
publishing the project.

## Choose source and configuration independently

```sh
./yard private restore "$site/second" "$first" "$site/old-config" \
    --age "$age_bin" --identity "$site/device.key"
./yard private restore "$site/second" "$latest" "$site/trusted-app" \
    --age "$age_bin" --identity "$site/device.key" \
    --with "$site/store" "$source_id"
```

The first command restores only the chosen files. The second combines
the chosen configuration with a verified source snapshot. Both install
one new directory with mode 0700. Private files have mode 0600. A
conflicting file, symlink parent, missing source or decryption failure
prevents publication. Nothing is executed from the snapshot. Trust the
selected source before giving it access to real credentials.

On a new machine, these commands need no profile. A project check that
rejects extra files can fail in the combined directory. Run checks on
the source alone.

Each version stands alone for restore. With a trusted version ID you can
recover an intact file set even if the selection pointer or a predecessor
is damaged. `history` and `verify` still require the complete chain they
report. Every command emits one `private.v1` JSON line on success.
`count` gives the number of versions covered by the operation, one for
restore. `history` returns `versions` newest first. `transfer` reports
`added` relative to the prior selected history. `verify` says whether it
also decrypted the selected version.

## Boundaries

The ordinary `save` and `checkpoint` rules stay strict. If a work tree
contains a private `.env`, version it separately and keep it outside a
plaintext checkpoint. Finishing selected public outputs ignores
unselected scratch files. Prefer keeping private configuration outside
workers and combining it with source only for a trusted consumer.
There is no secret scanner. A value copied into ordinary source, a
template, a log or a note can still travel with that data.

To look for exact copies of the values in a restored `.env`, run this on
the stores, vaults and logs. It prints only the names of matching files.
A very short value can match by chance.

```text
sed -n 's/^[^=]*=//p' RESTORED/.env | grep . | grep -rlaFf - STORE RUNS VAULT LOGS
```

Yard passes private file data to and from age through Linux memory files.
Only the encrypted envelope enters the ordinary subprocess input path.
This does not protect a compromised machine, process memory, swap,
plaintext originals or restored files. Restore stages on the destination
filesystem. An abrupt stop can leave a private `.yard-restore-*` directory
with plaintext. Inspect it privately. The protection assumes trusted
tools, a trusted local filesystem and no interfering processes.

Vault observers can see ciphertext sizes, age headers, timestamps, the
number of versions and parent relationships. File names and contents
are encrypted. The age recipient list determines who can read a save.
Anyone with a recipient's public key can create new ciphertext, so verify
a version ID from a trusted source before using an external copy. A
matching digest alone does not establish authorship or freshness.

## Storage format

`VAULT/.yard-private-v1` holds a private `blobs/` directory, an empty
`snapshots/` directory and a `state` file with a version ID and LF
(`-\n` when empty). A version is a blob whose ID is the SHA-256 of the
entire envelope. The first two lines are `yard-private-v1` and the
parent ID or `-`. Both end in LF. The remaining bytes are one binary
[age v1 file](https://age-encryption.org/v1).

Its decrypted payload starts with `yard-config-v1\n` followed by that same
parent line. Each file contributes its raw relative path, a NUL, its
decimal byte length without leading zeros, another NUL and exactly that
many bytes. Entries are strictly ordered by raw path. A restore checks
the entire payload before staging. Writers sync the new object before
atomically replacing the selected ID under a lock and syncing the
directory. Interrupted writers can leave unselected encrypted objects.
Normal transfer follows only the explicitly named history.
