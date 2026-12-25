# Milestone 2 — isolated agent workspaces

**Implemented for trusted local runners on Linux.** A runner gives each attempt an ordinary directory and a pinned input snapshot. A coding agent works with its existing editor, compiler and task response. The runner owns the grant, the checkpoint policy, the check programs and the final record.

The central distinction is between **recovery** and **delivery**. A checkpoint can include experiments. A candidate starts from the original base and includes only declared outputs and explicit deletions. A report, an interrupted worker and a successful submission can all leave identical files on disk.

## A worker disappears

Run this example from a built Yard checkout. The first worker edits a file and relaxes a setting for a local experiment. A replacement needs the in-progress file and the original setting in its final result.

```sh
set -eu
d=$(mktemp -d)
store=$d/store
runs=$d/runs
mkdir "$d/source"
printf 'original\n' > "$d/source/code"
printf 'strict\n' > "$d/source/mode"
base=$(./yard save "$store" "$d/source")
cat > "$d/check" <<'CHECK'
#!/bin/sh
set -eu
test "$(cat code)" = "started done"
test "$(cat mode)" = strict
test ! -e scratch
CHECK
chmod +x "$d/check"

./yard start "$store" "$runs" a build/17 "$base" --fixed code --check "$d/check"
printf 'started' > "$runs/a/work/code"
printf 'relaxed\n' > "$runs/a/work/mode"
touch "$runs/a/work/scratch"
./yard checkpoint "$store" "$runs" a --note 'append done to code'

# The worker dies after another write. Only the completed checkpoint is safe.
printf 'half written' > "$runs/a/work/code"
./yard finish "$store" "$runs" a interrupted --note 'worker exited'
./yard clean "$store" "$runs" a

./yard resume "$store" "$runs" b a
test "$(cat "$runs/b/work/code")" = started
test "$(cat "$runs/b/work/mode")" = relaxed
printf ' done\n' >> "$runs/b/work/code"
./yard finish "$store" "$runs" b ready
./yard clean "$store" "$runs" b
./yard status "$store" "$runs" b
```

The final record has `"status":"passed"`. The checker required the original strict setting, despite the relaxed copy in the replacement's workspace. Reconstruct the result using `yard-recover restore STORE CANDIDATE NEW_DIRECTORY` with the returned candidate ID. Neither worker's directory is needed.

## Runner interface

All commands below take `STORE RUNS ATTEMPT` immediately after the verb. Use the same local store and runner root throughout a job. Start with an existing [snapshot store](format.md) and an absent or empty runner directory. They must be separate, with real directory components and existing parents. The runner claims its directory with owner-only permissions.

| Verb | Remaining arguments | What it does |
| --- | --- | --- |
| `start` | `JOB BASE [--goal TEXT] [--allow PATH]... [--check PROGRAM]... [--input NAME=/FILE]...` | Restore the verified base into a new attempt. Substitute repeated `--fixed PATH` for the entire selectable grant to predetermine the outputs. A goal records the assignment in the runner's words. |
| `checkpoint` | `[--note TEXT]` | Capture the whole quiet workspace in the recovery store and remember the last completed checkpoint. |
| `preview` | `[--output PATH or --delete PATH]...` | Read the [proposed snapshot](preview.md) without storing outputs or running checks. Insert `--expect SNAPSHOT` after `finish ... ready` to guard submission. |
| `resume` | `FROM_ATTEMPT [--rebind PROGRAM]...` | Give a **new** attempt the previous attempt's last checkpoint, original base, job, grant and checker pins. Refuse a missing checkpoint. |
| `finish` | one JSON answer on stdin, or the arguments below | Record an answer, reconstruct any candidate and run its checks. |
| `status` | `[--expect EVIDENCE]` | Read the latest complete attempt record without waiting for an in-progress check. Optionally require an exact record digest. This reads historical evidence in RUNS without reverifying the store. |
| `combine` | `JOB BASE MEMBER MEMBER ...` | Propose the [combined changes](combination.md) of 2 to 64 passing members on the same base. |
| `reconcile` | `JOB BASE MEMBER... [--goal TEXT] [--allow PATH]... [--check PROGRAM]...` | Open a workspace for [competing results](reconciliation.md). Every contested path needs an outcome at `finish`. |
| `retry` | none | Retry preparation or run the entire suite again on the frozen candidate. Return an existing working or terminal record unchanged. |
| `abandon` | none | End a stranded preparation as interrupted, or record outstanding checks as interrupted. Preserve any frozen candidate. |
| `recheck` | `FROM_ATTEMPT [--rebind PROGRAM]...` or `FROM_ATTEMPT --check PROGRAM ...` | Verify a completed candidate in a **new** attempt. Reuse the previous pins, or explicitly supply a new complete set of checks. |
| `clean` | `[--discard]` | Remove a terminal attempt's work and check directories. An interrupted attempt with no checkpoint requires `--discard`. |

Use a unique attempt key within RUNS. It has 1–128 ASCII characters, starts with a letter or digit and can also contain `.`, `_` and `-`. A job name follows the same rules and also permits slash after the first character. Many attempts can serve one job. Starting or resuming over an issued attempt fails. A new attempt never takes over the original directory or changes the original outcome.

### Worker answers

The [quick start](../README.md#try-an-agent-workspace) uses a JSON task result. With the runner's job and attempt supplied separately, a worker can return just this object.

```json
{"kind":"ready","outputs":["src/parser.slop","tests/parser.slop"],"deletions":["obsolete.txt"]}
```

| Kind | Equivalent arguments after `finish STORE RUNS ATTEMPT` | Effect |
| --- | --- | --- |
| `ready` | `ready [--output PATH]... [--delete PATH]... [--note TEXT]` | Return a candidate. A selectable task must name at least one granted output or deletion. A fixed task can omit the list. |
| `partial` | `partial [--note TEXT]` | Checkpoint unfinished work with remaining obligations. No candidate. |
| `report` | `report [--note TEXT]` | Record findings only. Exploratory edits stay in the workspace. |
| `infeasible` | `infeasible [--note TEXT]` | Record the worker's conclusion. This is a claim, without a proof of impossibility. |
| `interrupted` | `interrupted [--note TEXT]` | End the working attempt. Keep its previous checkpoint. Never infer a safe recovery point from partially written files. |

The runner can submit `ready` on normal completion of a fixed-output job. An arbitrary command exit, absence of edits, a model timeout or a directory becoming quiet never issues a result by itself. The runner must stop or pause writers before checkpointing or finishing.

JSON input is a single UTF-8 object through EOF, at most 32 KiB. Only `kind`, `outputs`, `deletions` and `note` are recognized, plus `kept` when finishing a [reconciliation](reconciliation.md). Only a ready answer may include path arrays. Duplicate keys, duplicate paths, NULs and invalid escapes are rejected. Notes allow up to 4096 UTF-8 bytes. Use literal arguments for POSIX filenames that cannot be expressed in UTF-8. Such paths appear as `{"path_hex":"..."}` in results.

### Projection rules

- Grants cover exact relative paths. No globs, recursion or inferred deletes. A selected directory contributes its own entry. Explicitly name new parents and any descendants being removed.
- An output replaces the entire entry at that path. Omit a changed path to keep the original bytes. For a mixed scratch and deliverable edit in one file, prepare a clean file before submission.
- A deletion applies to an existing base path, regardless of its workspace contents. A fixed task must return the complete fixed set without deletions. A no-op answer may have the same ID as its base.
- Yard rejects reserved path components, missing selections, links with unsafe targets, links used as parent directories and invalid resulting trees. The installer verifies the complete manifest before visibility. An interrupted projection can leave unreferenced blobs or a snapshot without a recorded attempt result.
- `save`, `checkpoint` and `partial` scan the whole input. By default they refuse `.git`, `.yard`, `.env`, `.env.*`, `.yard-runs-v1` and `.yard-attempt-v1`. An [approved template](projects.md#templates-are-explicit-inputs) can be saved and checkpointed with its exact pinned bytes. It stays outside the output grant. A ready projection reads only its selected workspace entries. A filename rule cannot catch credentials pasted into source.

## Checks and results

Each successful runner command returns one `attempt.v1` JSON object followed by LF. **Read `terminal` and `status` even when the command exits zero.** A recorded failed check is a successful protocol exchange. A rejected request or an infrastructure failure can return a nonzero exit with diagnostics on stderr. Query `status` if the reply was lost.

| Status | Terminal | Meaning |
| --- | --- | --- |
| `preparing` | No | The plan is durable. No worker should use this directory yet. |
| `working` | No | The restored directory is ready for an agent. It can checkpoint or finish. |
| `checking` | No | The exact answer is frozen. At least one check still lacks a recorded result. |
| `passed` | Yes | At least one required check ran and all passed. |
| `failed` | Yes | A required checker exited unsuccessfully. |
| `unverified` | Yes | There were no checks, or a check was unavailable or interrupted and none failed. |
| `partial`, `report`, `infeasible`, `interrupted` | Yes | The named outcome produced no candidate. |

`job`, `attempt`, `base`, `allowed` and `fixed` describe the assignment. `goal` appears when the runner supplied one, up to 4096 UTF-8 bytes. A resume, recheck or replay keeps it. An undo drops it. The goal grants nothing and stays out of offers, queue reports and inspection output. `from` identifies a previous attempt for a resume or recheck. `resumed_from` is the specific checkpoint used to create a replacement. A reconciliation also has its `members`, the `start` snapshot its workspace opened with and, once finished, any `kept` paths. `workspace` is relative to RUNS, or null for a recheck. A historical name can outlive the directory. `checkpoint` and `checkpoint_note` identify the last completed recovery point. `kind`, `note`, `outputs`, `deletions` and `candidate` describe the answer. Each entry in `checks` includes the program path, its pinned SHA-256 and its result. A null result means no evidence was recorded for that check.

Supply an absolute executable path per required check. Use an executable script outside the worker tree to specify arguments or invoke a language tool. Yard pins the program bytes at assignment and runs a matching sealed copy with no arguments in a **new restore of the exact candidate for each check**. Standard streams go to `/dev/null`. The check inherits the runner's environment with `PWD` set to the restored directory and `YARD_INPUT_*` populated exclusively from this plan. Avoid scripts that infer resources from their own executable path. Linux can expose that path as `/dev/fd/N`.

An executable missing at assignment prevents a start. A changed, missing or unlaunchable checker at execution records `unavailable`. A signal or the execution deadline (30 seconds by default) records `interrupted`. A host that forbids executable memory files cannot run these checks. The program digest covers only the checker. Use [named verification inputs](evidence.md) to record additional files such as a compiler or policy. The same `--input` pairs apply to resume, replay, undo and recheck.

For [external projects](projects.md) the host can set `check_timeout_seconds`
in the profile. The driver passes this as `YARD_CHECK_TIMEOUT_SECONDS`
to the native supervisor. A direct caller can also set it to a decimal
integer between 1 and 3600. An invalid limit makes the check unavailable.
Slopyard's own driver ignores that environment variable and allows 180
seconds. The host controls the time budget for each run independently of the saved program digests.
The deadline includes child startup and execution. It starts after
verifying inputs and preparing the sealed checker, once the child exists.

The [Slop exercise](../tests/slop-attempts.sh) checks two edits to the overlap counter. Both pass Slop Focus. Only one reports two occurrences of `ana` in `banana`. Other languages use the same executable interface. Neither the compiler nor a successful check promotes a candidate into shared state.

## Recovery rules

The runner validates the base, bindings, record size and any proposed
changes before reserving a new attempt name. A request rejected during
planning leaves the name available. Two requests can plan concurrently.
The runner locks the name before recording a result, issuing a workspace
or running a check. If the first write fails, for example on a
[full disk](storage.md#when-the-disk-is-full), the runner withdraws the
name. A process killed at that point can still leave an
[ambiguous marker](inspection.md). Never discard one on inference alone.

When checkers move, [supply their new paths](recovery.md) in the saved
order. Repeating an interrupted resume must request the same plan,
including the paths it bound. The recorded origin remains fixed even
if the earlier worker has since taken another checkpoint.

- Use `status` after a lost reply. The runner serializes mutations of a single attempt. Concurrent status queries can observe either complete record around a state change.
- Repeating the same finish on a terminal attempt returns the recorded result, including after cleanup. Path order is immaterial. Changing the kind, note, output set or deletion set is a conflict. Edits after submission cannot change the candidate. Use a new attempt for a different answer.
- For `preparing`, `retry` reconstructs only an unissued workspace. For `checking`, both `retry` and a matching `finish` clear partial results before running the complete suite on the original frozen candidate with its original checker pins. This prevents a pass assembled across different invocations. Keep external inputs stable throughout a run.
- To retain partial observations for diagnosis, use `abandon` before retrying. It closes a stranded transition and marks outstanding checks interrupted. It does not cancel a running process. Use a new `recheck` attempt to verify the candidate afterward.
- Checkers must be safe to repeat. If a check ran and its result was lost before persistence, it may run again. Keep deployment and irreversible actions out of checks.
- A terminal check result stays fixed. Use `recheck` for another observation, even after cleanup. A new checker list replaces the previous one for that observation alone. Compare the actual checker digests when evaluating evidence.
- Clean only when the worker and its descendants have stopped. Cleanup removes scratch data, including unselected edits and writes after the last checkpoint. Yard refuses to clean an open attempt or one with a missing recorded candidate or checkpoint.

## Where the bytes live

| Location | Contents |
| --- | --- |
| `STORE/blobs` and `STORE/snapshots` | The existing object store, including submitted candidates even if their checks fail |
| `RUNS/.checkpoints` | Separate plaintext snapshot store for whole-workspace recovery |
| `RUNS/ATTEMPT/state` | Checksummed local record, atomically replaced under a per-attempt directory lock |
| `RUNS/ATTEMPT/work` | Disposable worker files |
| `RUNS/ATTEMPT/check` | Disposable copy for one verifier |

Keep the runner root private. Back up both roots if you need the outcomes, recovery points and candidates together. State is bounded to 64 KiB per attempt, including reserved space for pending check results. A record holds the latest state. Older checkpoint objects can remain without a current reference. No automatic pruning or encryption is provided.

The runner assumes trusted cooperating processes on a local filesystem. Directory copies, checksums, markers and locks provide no protection from another process with the same permissions. Run untrusted code inside a separately provisioned sandbox. Quiescence, worker termination, grants, credentials, job scheduling and adoption remain the enclosing runner's responsibility.

## What the tests exercise

- `make check` runs the original tests, eight independent concurrent attempts, a killed worker and a replacement, duplicate deliveries, interrupted checks, cleanup, malformed results and the Slop Focus exercise.
- `make check-v1 check-git` retains independent recovery and the Git boundary fixture.
- `make bootstrap` starts a task, removes its initial workspace and finishes it with Yard rebuilt from stored sources. The original binary then reads the new result. Git and Python are absent from the build and handoff PATH.

These tests exercise process interruptions and local filesystem behavior. They do not simulate power loss or automatic reconciliation between competing candidates.
