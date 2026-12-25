# Combine results before choosing any of them

Suppose one worker doubles a timeout while another doubles the number
of retries. The changes affect different files and each passes its own
checks. Together they can exceed the total time budget.

`combine` creates one inspectable proposal from **2 to 64 passed
attempts on the same base**. It leaves the current decision alone.
The runner can review the assembled tree, run fresh checks on it and
choose the whole result in a single decision. A failed combination
leaves all original candidates available. When results changed the same
path, or only work with further edits, [reconcile them](reconciliation.md).

## Try it with two workers

Start in a built checkout. The two input files below specify a
one-second timeout and two tries, with a four-second maximum.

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
project_dev current > "$lab/first"
project_dev start longer timeout
project_dev start more tries
echo 2 > "$lab/project/runner/runs/longer/work/timeout"
echo 4 > "$lab/project/runner/runs/more/work/tries"
project_dev finish longer
project_dev finish more
project_dev clean longer
project_dev clean more
```

Both results passed. [Check for shared paths](queue.md), then inspect
the joint result. No worker directory
is needed for this operation.

```sh
project_dev queue --overlaps
project_dev combine both more longer
project_dev review both --restore "$lab/review" > "$lab/report"
cat "$lab/report"
cat "$lab/review/timeout" "$lab/review/tries"
```

The proposal has status `unverified`. The report includes the member
names and digests of their exact evidence. If you trust the local
candidate, check its complete snapshot ID. This example deliberately
fails the budget check.

```sh
id=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])' < "$lab/report")
if project_dev check trial both --trust "$id" > "$lab/failed"; then
    exit 1
fi
python3 -c 'import json,sys; assert json.load(sys.stdin)["status"] == "failed"' < "$lab/failed"
project_dev current | cmp - "$lab/first"
```

Try a compatible result instead. This time a third worker adds a
description while keeping the original timeout and number of tries.
The runner combines that description with just the longer timeout.

```sh
project_dev start describe README
echo 'Allow two seconds per try.' > "$lab/project/runner/runs/describe/work/README"
project_dev finish describe
project_dev combine together longer describe
project_dev review together --restore "$lab/alternative" > "$lab/alternative.json"
cat "$lab/alternative/README" "$lab/alternative/timeout" "$lab/alternative/tries"
id=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])' < "$lab/alternative.json")
project_dev check accepted together --trust "$id"
project_dev adopt accepted
project_dev inspect
```

A later `project_dev undo back accepted` proposes the inverse of **all**
the changes in the adopted result. Normal [undo rules](composition.md)
protect intervening changes.

## Native contract

```text
yard combine STORE RUNS GROUP JOB BASE MEMBER MEMBER ...
yard status STORE RUNS MEMBER --expect EVIDENCE
yard recheck STORE RUNS NEW GROUP --check PROGRAM ...
yard adopt STORE RUNS NEW EXPECTED_DECISION
```

- Supply distinct member names and a new group name. Every member
  must be passed and based on `BASE`. An unchanged selection does
  nothing. A member with no actual changes is refused.
- Only declared changes contribute. A path changed by two members
  is a conflict, even if the replacements match. The error names
  both attempts and the hex path. A [reconciliation](reconciliation.md)
  can settle it. No implicit directory grants or
  line merges are involved. The complete tree must be valid, including
  directory ancestry and link targets.
- The result has `derivation=combine`, no workspace, no checks and
  no single parent. Its `members` list is sorted by raw attempt name
  and binds every complete attempt record, including check results.
  Repeating the same group in any order returns the existing proposal.
  No intermediate candidate or adoption is published.
- In the native interface, a new `recheck` with explicit programs
  grants permission to run code. Choose a suite that covers **all**
  of the interactions. The helper requires the project's checks,
  the exact originating decision and explicit trust in the combined
  candidate. A stale result can be [replayed](composition.md) and
  checked on the current input before combining. GitHub imports use
  their own [freshness and approval requirements](github.md).
- [Inspection](inspection.md) follows every membership edge, rejects
  missing or inconsistent evidence and reconstructs the candidate
  from the stored inputs. This continues to work after backup and
  recovery. A [signed contribution](signatures.md) retains its
  verification requirement when used through the project helper.
- The ordinary 64 KiB attempt record limit still applies. A checked
  group can be used in another group. Sending an [offer](offers.md)
  exports only the changed paths. The member history stays private.
