# Milestone 1.5 — a reliable handoff between agents

**Proposal for the next release.** The [current commands](../README.md) and [v1 snapshot format](format.md) remain the baseline. This document defines work to do before automatic workspaces. It adds no commands today.

A worker finishes a task and disappears. Its replacement must be able to find the exact input tree, verify it and restore it into a fresh directory without the first worker's checkout, compiler or conversation. The handoff must work even if two workers produced identical bytes.

## The handoff

Suppose two jobs capture the same clean Slop source into local store `builds`. They produce one snapshot ID. Each job can report that result independently. Here is the proposed record for the first job, using the [pinned compiler snapshot](../slop.snapshot).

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

The runner assigns the operation key within its own scope and resolves the store alias using local configuration. Neither field enters the manifest. The ID identifies the bytes. It grants no access and promises no particular location. A replacement worker that cannot resolve the store reports it unavailable. It must never substitute a newer snapshot.

For an already populated store, the receiving side works today. Run from the Yard checkout with `STORE` set to a store containing that snapshot and `DEST` set to a new directory under an existing parent.

```sh
set -eu
id=$(cat slop.snapshot)
./yard-recover verify "$STORE" "$id"
./yard-recover restore "$STORE" "$id" "$DEST"
```

Verification checks stored bytes and structure. It says nothing about whether the software passes its tests or whether a consumer adopted it.

## Work to ship

### 1. Isolate the storage operations

Keep one production backend, the existing local directory. Exercise the same contract with a small in-memory test double that can inject failures. Keep traversal, policy, path ordering and manifest construction in Slop. Keep the independent C reader able to recover v1 stores directly.

| Operation | Required behavior |
| --- | --- |
| Store blob | Hash the exact bytes. A repeated write of matching bytes succeeds. Refuse a corrupt existing object. |
| Install manifest | Make the complete manifest visible only after its referenced objects are present. Never overwrite an existing object. |
| Read by kind and ID | Distinguish missing data from invalid data. Verify the bytes used for the result. |
| List snapshot IDs | Return byte-sorted IDs. Listing establishes neither integrity nor chronology. |

The abstraction covers the object store. Reading input files and materializing a restored directory are separate filesystem operations. Do not design a network API around local paths or file descriptors.

### 2. Return one capture receipt

A successful capture returns the versioned record to its caller after the manifest is readable. Keep the existing CLI's one-line ID output. The receipt belongs at the runner boundary, where the operation key is known. The worker need not name an event, create a branch or describe a commit.

| What happens | What the next worker may conclude |
| --- | --- |
| Save stops before manifest installation | No new snapshot is visible. Some blobs may remain. Earlier snapshots are unaffected. |
| Manifest becomes visible, then the reply is lost | The snapshot may exist. Its presence alone cannot identify which job finished. |
| The same receipt arrives twice | The runner can deduplicate by operation key and result. A different ID for the same key is a conflict. |
| Two independent operations report the same ID | Keep both outcomes if needed. Store one copy of the tree. |

Retry capture only from the same frozen input. If the input changed or disappeared and no durable mapping survived, the original outcome is unknown. A repeated save of unchanged bytes is idempotent at the storage layer. It cannot provide exactly-once job completion.

**Scope decision.** Defer a durable journal until a runner needs to remember outcomes across restarts. Restore and verify stay read-only on the store. There is no removal operation in this milestone. No snapshot should require an event database to recover it.

Revisit the journal before a scheduler must answer “did attempt 17 finish?” after the process that issued it has crashed. The two cases to distinguish are a retry of one operation and a second independent operation that happened to produce identical bytes. A store listing cannot answer that question.

### 3. Make unsupported policy requests explicit

Keep these decisions separate at the call boundary. Implement one supported combination, with no policy language. Reject an unsupported requirement before storing payloads. Never silently substitute a weaker choice.

| Decision | Milestone 1.5 behavior |
| --- | --- |
| Tracking | Explicit capture of a quiet tree. Keep the existing reserved-name refusals. |
| Storage | One selected local store. |
| Encryption | Plaintext only. A request requiring encryption fails. |
| Synchronization | No automatic copies or remote recipients. |
| Publication | No external publication. A locally visible manifest is not a release. |
| Access | Existing OS permissions. No managed identities, tenant isolation or grants. |
| Retention | No automatic expiry, pruning or deletion. No guarantee against loss of the store. |

The existing refusal of `.env` and `.env.*` includes `.env.example`. It is a temporary capture rule. It does not find credentials copied into ordinary source. Private versioning needs a later design for keys, recovery and expiry.

### 4. Preserve the recovery contract

Keep the v1 header, canonical path order, byte encoding and ID algorithm unchanged. Version receipts independently. An unknown receipt type stops handoff processing. An unknown manifest version stops decoding before a destination appears. Neither failure changes stored data. A future conversion must preserve the original objects and identify its new output separately.

### 5. Describe Git compatibility at the edge

Keep [Git migration fixtures and expected outcomes](git-endpoints.md#compatibility-fixtures) with the adapter design. The two-commit example there runs now. No Git parser, original commit IDs, author records or parent graph enter the native format. Implementing the adapter is separate work.

## Completion checks

- [ ] Save the same mixed tree through the local backend and test double. Compare exact manifest bytes, IDs, executable bits, symlink targets and empty directories. Copy the local store to another path and recover by the same ID.
- [ ] Inject interruption before and after manifest installation. Check visibility, missing acknowledgments, duplicate results and conflicting operation keys against the table above. Exercise concurrent identical saves.
- [ ] Verify policy rejection leaves no new payloads. Confirm that a local save alone cannot initiate synchronization or publication.
- [ ] Restore with the original v1 reader without a journal, Git or Slop. Test missing objects, malformed manifests, an unknown version and an occupied destination. A killed restore may leave private staging data. Never replace an existing destination.
- [ ] Keep all six CLI output contracts intact. Run `make check` and `make bootstrap` and reproduce the pinned Slop ID. These establish the existing round trip. They do not simulate power loss.
- [ ] Reproduce the [Git boundary example](git-endpoints.md#two-commits-with-one-snapshot) using disposable inputs. Keep this separate from the Git-free restore and rebuild checks.

Milestone 2 can then give each attempt its own restored workspace and a precise way to return its result. Scheduling, candidate acceptance, remote hosting, authentication, encrypted history and Git transport remain outside 1.5.
