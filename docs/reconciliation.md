# Reconcile competing results

Three workers start from the same input. One rewrites a module, another
adds a feature to it and a third fixes a bug in the old version. Each
result passes its own checks and they all touch the same file.
[Combining](combination.md) refuses to guess. `reconcile` gives one
more worker the job of deciding.

- The workspace opens with every change the results agree on.
- The worker gets each result's goal, notes, evidence and files.
- Every contested path needs an explicit outcome before Yard accepts
  an answer.
- The exact outcome gets fresh checks. No earlier verdict carries over.
- Yard keeps an account of whose change was taken, kept out or rewritten.
  It compares the stored bytes, so the worker cannot misreport it.

## Try it

Run from a built checkout. A small budget program accepts a total wait
of four seconds. Two workers read their goals differently and both
change the timeout. Each passes on its own.

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir "$lab/source"
echo 1 > "$lab/source/timeout"
echo 2 > "$lab/source/tries"
cat > "$lab/budget" <<'CHECK'
#!/bin/sh
set -eu
read -r t < timeout
read -r n < tries
test "$((t * n))" -le 4
CHECK
chmod 700 "$lab/budget"
./dev create "$lab/project" --source "$lab/source" --check "$lab/budget"
project_dev() { ./dev --project "$lab/project" "$@"; }
project_dev start slow --goal 'Survive a slow server' timeout README
project_dev start patient --goal 'Wait as long as the budget allows' --allow timeout --allow tries
echo 2 > "$lab/project/runner/runs/slow/work/timeout"
echo 'Each try waits longer.' > "$lab/project/runner/runs/slow/work/README"
echo 4 > "$lab/project/runner/runs/patient/work/timeout"
echo 1 > "$lab/project/runner/runs/patient/work/tries"
project_dev finish slow ready --note 'Two seconds covers the slow case'
project_dev finish patient ready --output timeout --output tries --note 'One long try'
project_dev queue --overlaps
```

Assign the conflict and read the brief. `--restore` puts every contributed
entry side by side in a new folder outside the workspace, with the goals
and notes in `BRIEF.md`.

```sh
project_dev reconcile settle slow patient --goal 'Handle slow servers and keep a retry'
project_dev brief settle --restore "$lab/brief"
cat "$lab/brief/BRIEF.md"
cat "$lab/brief/current/timeout" "$lab/brief/after/slow/timeout" "$lab/brief/after/patient/timeout"
cat "$lab/project/runner/runs/settle/work/README"
```

The README and the single try were uncontested, so they are already in
the workspace. The timeout still has its current value. Taking the longer
wait would drop the retry. Take the two-second timeout and turn down the
other change to `tries`.

```sh
echo 2 > "$lab/project/runner/runs/settle/work/timeout"
if project_dev finish settle ready --note 'Forgot the timeout'; then
    exit 1
fi
project_dev preview settle --output timeout --keep tries
project_dev finish settle ready --output timeout --keep tries \
    --note 'Two tries of two seconds use the whole budget and still retry'
project_dev review settle
project_dev adopt settle
```

The review lists `timeout` as taken from `slow` and `tries` as kept at
its current value. Both original results stay available.

## Older results can take part

A result often finishes after another one has won. [Replay](composition.md)
moves it forward when the paths don't overlap. When they do, name it in
a reconciliation on the current decision.

```text
./dev reconcile NAME LATE_RESULT
```

One older result is enough. A result on the current input needs at least
one competitor. Yard compares each change with the **current** files. A
change the current tree already has is reported as `present`
and needs no decision. An edit prepared against different bytes is
contested even if nobody else touched it.

Fitting a late change in often means editing whatever overtook it. The
helper finds each later adoption that changed the same part of the tree
and adds all of its paths to the grant, up to 8 KiB in total. The
brief lists those adoptions with their goals and marks any path it left out.

Older results may have passed under earlier checks. That is fine here,
because only the reconciled candidate counts and it runs today's checks.
If the checks changed before the result finished, finish it and
[recheck it](evidence.md#relocate-or-upgrade) with `--refresh-checks`.
Every contributor still needs to be a passing local result from this
runner's history. Check an [offer](offers.md) first. A GitHub import
cannot take part, even after its check. Adopt it with its own commands or
redo the change as a local task.
A [signer's](signatures.md) removal also stops an open reconciliation
from running that signer's files.

## What counts as agreement

| Situation | State |
| --- | --- |
| One result changed the path | `agreed` |
| Several results made the same replacement | `agreed` |
| Different replacements, or an edit and a removal | `contested` |
| A file, a directory or a link where another result has a different kind | `contested` |
| A link whose target differs | `contested` |
| A directory removed by one result and filled by another | `contested`, both ends |
| An addition whose directory is gone from the current tree | `contested`, and the directory joins the grant |
| An edit made against bytes that have since changed | `contested` |
| The current tree already has one result's change and another differs | `contested` |
| The current tree already has every result's change | `present` |

Agreement is about files, not behavior. Two results can agree on every
path and still fail together. Even a clean line merge can break what one
of them promised. Reconcile them anyway. The workspace opens with the
combination, and the worker can override any agreed path.

The opening workspace often does not build. It holds one half of a change
whose other half is contested.

## Finish

```text
./dev finish NAME ready [--output PATH | --delete PATH | --keep PATH]... --note WHY
```

- `--output` reads the path from the workspace. `--delete` removes an
  entry that exists in the current tree. `--keep` retains the current
  entry, or its absence.
- Name every contested path. The error lists any you missed.
- Agreed changes are included without being named. Yard takes them from
  the stored results, so an undeclared edit in the workspace stays scratch.
  Name an agreed path to override it.
- A path no result touched needs a grant when the task is assigned. Add
  `--allow PATH` to `reconcile` for a new test or a caller that has to
  change. The review lists it under `extra`, because no contributor
  checked that work.
- The note is required. It is the worker's explanation and has no effect
  on the account.
- [Preview](preview.md), `--expect`, checkpoints and resume work as usual.
  The preview lists granted files you changed without naming them.
  A replacement worker gets the same contributors and obligations.
- If nothing should change, finish with `infeasible` or `report`.
- If the grant is too small, finish with `infeasible`, copy your work out
  and reconcile the same results under a new name with more `--allow` paths.

Repeating a finished answer returns the frozen result. An answer that
would accept a different version of an agreed path is refused.

`./dev review` shows the account, any overridden paths and the note. It
follows a recheck or a replay back to the reconciliation. While a passed
reconciliation is waiting, the queue shows its conflicts with other
results and leaves out its own contributors.

A later decision makes the result stale. [Replay](composition.md) it if
nothing else touched its paths. Otherwise reconcile it again as an older
result.

## Native contract

```text
yard reconcile STORE RUNS NAME JOB BASE MEMBER... [--goal TEXT] [--allow PATH]... [--check PROGRAM]...
yard contributions STORE RUNS NAME
```

- Supply 1 to 64 distinct passed attempts. Each must still contribute at
  least one change to `BASE`. A refused request reserves no name.
- The record has `derivation=reconcile`, the exact evidence of each member
  and a `start` snapshot holding the agreed tree. The task has an ordinary
  workspace. Its grant is every unsettled contribution, any missing
  directory above one, and `--allow`.
- `contributions.v1` lists each contributed path in byte order with its
  `state`, the `current` entry, what each member had `before` and `after`,
  and once finished the `result`, the `outcome` and which members' change
  it holds under `from`. An outcome is `taken`, `kept` or `reworked`. Paths
  that nobody contributed are under `extra`. It also explains a
  [combination](combination.md).
- A [JSON answer](milestone-2.md#worker-answers) names kept
  paths under `kept`.
- [Inspection](inspection.md) recomputes the starting tree and the account
  from the members, before and after backup. A changed member, a different
  starting tree or a contribution without an outcome is an error.
- The ordinary 64 KiB attempt record limit applies. Each unsettled path,
  and each missing directory above one, counts twice, once in the grant
  and once in the answer. A task whose answer could not fit is refused
  before it starts.

Yard decides which paths are contested. It does not judge which answer is
better, and it never merges lines within a file. That is the worker's job,
and the checks decide whether to believe it. Weak checks will accept a
poor reconciliation. A runner is not a sandbox, so the
[usual trust rules](milestone-2.md) apply to the resolver too.
