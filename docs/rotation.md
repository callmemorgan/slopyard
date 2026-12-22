# Change private recipients

Use `rekey` when the current configuration needs a new set of recipients.
Use `export` when another device or team should receive **one version
only**. Both commands work from stored ciphertext. They never read a
workspace or create a decrypted source directory. The original private
versions stay unchanged.

Removing a key cannot take back an old copy or invalidate a credential.
**Rotate actual credentials at their issuer** if a former recipient
must lose access. Then save the replacement values with the new
recipients. A rekey by itself preserves the old values exactly.

## Choose the operation

| Command | Input | Result |
| --- | --- | --- |
| `private transfer` | A private tip and its complete chain | Missing ciphertext copied with original IDs. No decryption or key change. |
| `private rekey` | The exact current ID, a working identity and new recipients | A new child with the same file set and bytes. Predecessors remain available to their previous recipients. |
| `private export` | Any trusted private ID, a working identity and new recipients | A new, separate vault with a single encrypted root. No predecessor or older ciphertext. |

Keep the new ID in a trusted place independent of the vault.
Authenticate all new public keys before writing the recipients file.
Use native [age](https://github.com/FiloSottile/age) keys and a trusted
local `age` program. Meet the [private file limits](private.md) including
the encoded parent ID.

## Try a change with disposable keys

The example creates both keys locally for testing. In real use, generate
each device's identity on that device. Exchange authenticated public
keys. Keep private keys outside the project, source tree and vault.

```sh
set -eu
umask 077
site=$(mktemp -d)
age_bin=$(command -v age)
age-keygen -o "$site/first.key"
age-keygen -o "$site/second.key"
age-keygen -y "$site/first.key" > "$site/old-recipients"
age-keygen -y "$site/second.key" > "$site/new-recipients"
mkdir "$site/app"
printf 'EXAMPLE=synthetic\n' > "$site/app/.env"
./yard private save "$site/vault" "$site/app" --file .env \
    --recipients "$site/old-recipients" --age "$age_bin" --expect empty
first=$(./yard private current "$site/vault" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
mv "$site/app" "$site/offline"
```

Select the current version by ID. The first key reads it. The new
recipients file controls who can read the replacement.

```sh
./yard private rekey "$site/vault" "$first" --age "$age_bin" \
    --identity "$site/first.key" --recipients "$site/new-recipients" \
    --check-identity "$site/second.key"
./yard private history "$site/vault"
```

`--check-identity` is optional. With it, Yard tests the new ciphertext
using that identity and compares the complete reopened archive before
publication. A failure leaves the selection unchanged. This tests access
for the specified identity only. Omit the flag when you hold only the
recipient's public key. Have the recipient verify the new version with
their key before relying on it. The JSON receipt reports
`access_checked` along with `version` and `count`.

The previous ID is still available. Exporting it now creates an
independent history with the same configuration and a different ID.

```sh
./yard private export "$site/vault" "$first" "$site/independent" \
    --identity "$site/first.key" --recipients "$site/new-recipients" \
    --age "$age_bin" --check-identity "$site/second.key"
id=$(./yard private current "$site/independent" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])')
./yard private verify "$site/independent" "$id" --age "$age_bin" --identity "$site/second.key"
./yard private restore "$site/independent" "$id" "$site/view" \
    --age "$age_bin" --identity "$site/second.key"
cmp "$site/offline/.env" "$site/view/.env"
```

## Recovery and failure

- A rekey checks the complete history and compares the current pointer
  again before selecting its new version. A losing writer can leave
  unselected ciphertext. After a lost reply, read `current` and
  `history` before trying again.
- An export needs the selected envelope and its matching identity.
  A lost pointer or missing ancestor does not prevent recovery. Use a
  trusted ID. The command prepares a private sibling directory and
  atomically installs it at a new destination. Existing paths, even
  empty directories, are refused. Export does not advance the source.
- The native bridge keeps plaintext in memory during these operations.
  As with [private saves](private.md), protect the host, process memory,
  swap, keys and any later restores. The export contains the chosen
  version's complete file set. It does no filtering or redaction.

## With a personal profile

For `./dev private PROFILE rekey CURRENT` and
`./dev private PROFILE export VERSION NEW_VAULT`, configure
`age`, `vault`, `identity` and `recipients`. Optionally set
`check_identity` to a local recovery key. The [profile](private.md#remember-the-selection-outside-the-project)
can omit `root` and `files` for either operation. Update its `identity`
for future restores and keep its `recipients` consistent for future saves.
Neither command sends any data over the network.
