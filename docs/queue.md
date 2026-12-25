# Watch work on a running project

Use `queue` when workers can still be editing or checks are running.
Use [inspection](inspection.md) on a stopped runner to verify recovery.
A queue report never opens workspaces, runs checks or changes a decision.

```text
./dev queue
./dev queue --overlaps
./dev --project PROJECT queue --overlaps
yard queue STORE RUNS [--overlaps]
```

## Read the report

A seeded runner returns one `queue.v1` object with the observed
`decision`, `snapshot`, `selected` attempt and an array of `attempts`
ordered by raw name. Each row names the job and contains the status,
base, candidate and record digest in `evidence`. `checkpointed` reports
whether an attempt has a recovery point. The output omits checker
paths, goals, worker notes, file contents and checkpoint IDs. Treat it as local
operational data. Even a job name or changed path can be sensitive.

The project helper also gives each row a `basis`. `selected` names the
last adopted result. `current` means that both the snapshot and exact
starting decision match. Earlier project tasks remain visible as
`older`, including after an undo that returned to the same file bytes.
GitHub jobs use `github`, and unrelated jobs use `external`. A marker
with no record is `unknown`. It could be the start of a new attempt
or evidence of a loss. Inspect a stopped runner if it persists.

The helper summarizes the exact current decision in four lists.

| List | What to look at |
| --- | --- |
| `current.open` | Attempts still preparing, working or checking. The process may have stopped. Check the worker before retrying or cleaning anything. |
| `current.proposals` | Direct offers and combinations awaiting a separate decision. A checked observation has its own name. The original proposal stays unverified. |
| `current.passed` | Passing attempts to review. Check the actual candidate and its [evidence](evidence.md) before adoption. |
| `current.unresolved` | Failed checks, other unverified results, partial answers and interruptions. Read the individual status for details. |

Reports and infeasible outcomes remain in the full list. A recorded pass
says nothing about a missing object, a signer that lost access or a
toolchain that changed since verification.

## Compare candidate paths

By default `overlaps` is null. With `--overlaps`, the native command
compares the manifest of each passing candidate on the selected snapshot
with its base. The project helper narrows the report to current local
passes. Each compared row has a `changes` count. An overlap lists a
`path_hex` and all attempts that changed that path. The helper includes
a UTF-8 `path` when available. Two identical replacements still conflict.
A passed [reconciliation](reconciliation.md) stands in for its own
contributors, so the helper lists only its conflicts with other results.
A selected but unchanged file contributes no change.

This is a preview of file conflicts. A parent directory removed by one
candidate and a child added by another can still make the combined tree
invalid. Even structurally valid changes can interact. Use
[combine](combination.md) and check the actual result before selecting it.
Hand a real conflict to a worker with [reconcile](reconciliation.md).

## Concurrent reads

Yard reads each published record independently without taking the
worker's lock. Other attempts can change between reads. A change of
the selected decision during the scan aborts the report. Retry if a
name is just being initialized. An attempt can advance immediately
after a report. Re-read the exact observation before acting on it.

```text
./dev status NAME --expect EVIDENCE
yard status STORE RUNS NAME --expect EVIDENCE
```

The digest refers to the attempt record. A mismatch means the requested
observation is no longer current. Reconsider the new status. Adoption,
backup and [recovery](recovery.md) still enforce their own conditions.
