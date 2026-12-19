# Milestone 1.5 — a reliable handoff between agents

**Implemented for local stores.** A runner can hand off the exact source tree after a worker disappears. The replacement needs a trusted receipt, the expected job and store names, and access to the stored bytes. It can restore into a new directory without the original checkout, compiler or conversation.

A [snapshot](format.md) identifies a tree. A receipt associates an operation with that tree. Two workers can produce different receipts for identical bytes. Their snapshot ID stays the same.

## Run a handoff

Run from a built Yard checkout. The runner chooses a store alias and operation key. Each worker gets the local store path from the runner, independently of the receipt. Use real directories for source, store and destination parents. Yard refuses symlinks in these paths, including intermediate components.

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/source"
printf 'hello\n' > "$d/source/message"
./yard capture "$d/store" "$d/source" builds build-17/attempt-1 > "$d/receipt.json"

# Another worker has access only to the receipt and a copy of the store.
cp -R "$d/store" "$d/copy"
id=$(./yard resolve "$d/copy" builds build-17/attempt-1 < "$d/receipt.json")
./yard-recover restore "$d/copy" "$id" "$d/next"
cat "$d/next/message"

# On redelivery the runner supplies the ID it has already accepted.
./yard resolve "$d/copy" builds build-17/attempt-1 "$id" < "$d/receipt.json"
```

`capture` saves the tree and verifies the installed snapshot before writing a single compact JSON object and LF. For example, a capture of the [pinned compiler source](../slop.snapshot) would produce this record, shown expanded.

```json
{
  "type": "capture.completed.v1",
  "operation": "build-17/attempt-1",
  "snapshot": {
    "store": "builds",
    "format": "yard-snapshot-v1",
    "id": "89d84ec9e2e60dfe73332bf5a3d34a50c202243856b048807c0630ab22a21545"
  }
}
```

`resolve STORE ALIAS OPERATION [PRIOR_ID]` reads a single JSON object from stdin through EOF, up to 4096 bytes including whitespace. It accepts reordered fields and JSON string escapes. Unknown, duplicate or missing fields, unsupported versions, extra input and mismatched labels fail. Store aliases and operation keys are case-sensitive ASCII tokens of 1–128 bytes. Both start with a letter or digit. The remaining characters can also include `.`, `_` and `-`. Operation keys can include `/` after the first character. Yard never interprets either token as a path.

The runner assigns operation keys within its own scope. It must reject an alias it cannot resolve. Supply the expected labels independently of the incoming message. A successful `resolve` verifies the manifest and every referenced blob in the selected store and prints the ID plus LF. A missing store or object during verification returns status 3. Invalid input, corrupt data and other errors also fail with nonzero status and diagnostics on stderr. Never substitute a newer snapshot.

**Trust boundary.** A receipt is unsigned. Verifying the bytes authenticates neither the sender nor their choice of ID. Use a trusted handoff channel. A successful capture also says nothing about tests, approval or adoption.

## Delivery and retry

| What happens | What the runner can conclude |
| --- | --- |
| Capture stops before manifest installation | No new snapshot is visible. Some blobs may remain. Earlier snapshots are unaffected. |
| The manifest becomes visible, then verification or delivery fails | The snapshot may exist. Its presence alone cannot identify which job finished. |
| The same receipt arrives twice | Compare the operation, expected store and ID with the first result. `resolve` with that prior ID rechecks the bytes and accepts a match. |
| A different ID arrives for the same operation | `resolve` with the prior ID rejects the conflict. Without a supplied ID it cannot know about the earlier receipt. |
| Two operations report the same ID | The runner can retain both outcomes. The store holds one copy of the tree. |

Retry only from the same frozen input. If it changed or disappeared and no durable mapping survived, the original outcome is unknown. Repeated saves of unchanged bytes are idempotent. Exactly-once job completion would require coordination outside the store. A runner accepting simultaneous deliveries must record its first result atomically.

The store contains only blobs and manifests. It has no mutable head, journal or removal operation. Revisit a durable journal when a scheduler needs to answer whether an attempt finished after a restart.

## Policy at capture

`capture` accepts zero or more `KEY=VALUE` arguments after the operation. Each row below is the default and the sole supported value. Unsupported values, unknown keys and repeated keys fail before storage initialization. The original `save` command uses the same defaults and still prints only the ID.

| Requirement | Effect |
| --- | --- |
| `tracking=explicit` | Capture a quiet directory on request. No automatic monitoring. |
| `storage=local` | Use one selected local store. |
| `encryption=none` | Store plaintext. Requests requiring encryption fail. |
| `sync=none` | Never initiate synchronization or make remote copies. |
| `publication=none` | Keep the manifest in the local store. No external release. |
| `access=os` | Use filesystem permissions. No managed identities or grants. |
| `retention=keep` | No automatic expiration or pruning. Loss of the store is still possible. |

The `capture` input scan refuses `.git`, `.yard`, `.env` and `.env.*`, including `.env.example`, before copying payloads. Only `save` takes [explicit template pins](projects.md#templates-are-explicit-inputs). The rule checks names. It cannot find credentials pasted into ordinary source. Encrypted private history still needs key management, recovery and expiry.

## Storage and recovery

The [Slop store](../src/store.slop) isolates four object operations. The [file bridge](../src/files.slop) handles input and restore separately. It can stream a file directly into the native blob installer. [Workspace traversal](../src/workspace.slop), policy, path order and [manifest construction](../src/history.slop) stay in Slop.

| Operation | Behavior |
| --- | --- |
| Store blob | Hash the exact bytes. Accept an identical existing object. Refuse a corrupt one. |
| Install manifest | Validate the still-private manifest and its dependencies, then link the complete object into place without overwriting. |
| Read by kind and ID | Distinguish absent and invalid data. Check the digest of the bytes returned to the caller. |
| List snapshots | Return IDs in byte order. Listing establishes neither integrity nor chronology. |

Normal use assumes immutable stored objects and a quiet source. A local save cannot freeze another process editing a directory. A restore builds a private staging tree beside the destination. A killed restore may leave a private `.yard-recover-*` directory. It never replaces an occupied destination. Retrying into a still-absent destination is safe.

Receipts and manifests have independent versions. A `capture.completed.v1` receipt names either `yard-snapshot-v1` or `yard-snapshot-v2` according to the verified manifest header. Resolution rejects a mismatched format even with a valid ID. The [standalone reader](../native/recover.c) needs only the store and a trusted ID. Verify and restore leave stored bytes untouched. An unsupported manifest version fails before a destination appears. Future conversions must retain the original objects and name new output separately.

## Completion checks

| Command | Coverage |
| --- | --- |
| `make check` | Exercise the same Slop capture code with the local store and a test-only [memory store](../tests/memory.slop). Compare mixed-tree manifests, IDs and bytes. Test interruption on both sides of visibility, concurrent retries, invalid receipts, policies, relocation, corruption and all six original commands. |
| `make check-v1` | Compile the original reader from commit `961e0f1` in a checkout containing that history. Take tools off PATH, then test it against new saves, malformed inputs, missing data and occupied destinations. |
| `make bootstrap` | Restore and rebuild both projects without Git or Python on the build path. Reproduce both IDs. CI compares the compiler snapshot with the pin. |
| `make check-git` | Reproduce the [two-commit example](git-endpoints.md#two-commits-with-one-snapshot) with disposable inputs and a changed-content control. |

The memory store tests visibility and byte identity with small fixtures. The native reader checks the full v1 path rules. The failure tests interrupt processes. They do not simulate power loss. The [Git endpoint design](git-endpoints.md) remains a proposal. Git transport, hosting, encrypted history, automatic workspaces and acceptance decisions stay outside this milestone.
