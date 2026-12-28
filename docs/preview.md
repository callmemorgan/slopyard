# Preview a worker result

A runner can review a proposed tree before saving any output bytes or
executing a checker. Use `preview` on an open workspace. Use `review`
after submission to inspect the frozen candidate.

## Try a selective result

Start from a built checkout. This worker can return a new value, delete
an obsolete entry and edit a third file. Only two changes are selected.

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir "$lab/input"
echo old > "$lab/input/value"
echo obsolete > "$lab/input/remove"
echo original > "$lab/input/other"
cat > "$lab/check" <<'CHECK'
#!/bin/sh
set -eu
read -r value < value
read -r other < other
test "$value" = new
test "$other" = original
test ! -e remove
test ! -e scratch
CHECK
chmod 700 "$lab/check"
./dev create "$lab/project" --source "$lab/input" --check "$lab/check"
project_dev() { ./dev --project "$lab/project" "$@"; }
project_dev start change --allow value --allow remove --allow other
work="$lab/project/runner/runs/change/work"
echo new > "$work/value"
echo experiment > "$work/other"
echo draft > "$work/scratch"
project_dev preview change --output value --delete remove > "$lab/preview"
cat "$lab/preview"
```

The response contains a proposed `candidate` ID and a list of
changes with the exact before and after descriptors. `not_selected`
names `other`, a granted file that was edited but will stay behind. The
helper does not list `scratch`, because nobody granted it. The value is
null if the workspace cannot be compared as a whole. Inspect the
selected files. Only after review, guard the submission with that ID.

```sh
id=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])' < "$lab/preview")
project_dev finish change ready --expect "$id" --output value --delete remove
project_dev review change --restore "$lab/checked"
cmp "$lab/checked/other" "$lab/input/other"
test ! -e "$lab/checked/scratch"
test ! -e "$lab/checked/remove"
```

For [fixed outputs](development.md) the shorter forms are
`./dev preview NAME` and `./dev finish NAME --expect SNAPSHOT`.
Adoption is still separate. Preview never grants permission to
run untrusted code.

## What the ID protects

```text
yard preview STORE RUNS ATTEMPT [--output PATH | --delete PATH]... [--note TEXT]
yard finish STORE RUNS ATTEMPT ready --expect SNAPSHOT [--output PATH | --delete PATH]... [--note TEXT]
```

- Only declared entries are read. A deletion applies to the base even
  if the workspace still has the old file. A directory contributes only
  its own entry. Unselected files keep the base contents.
- The native reader validates the proposed manifest, including parent
  directories. Existing links have already been verified on the base.
  Each selected link is checked against its new location. The normal
  v1 and v2 [format rules](format.md) determine the snapshot ID.
- The preview is read-only. It cannot be used as a checkpoint or
  restored unless those same bytes were already saved elsewhere. A
  response can reveal filenames and content IDs. Keep it private.
- The guard covers the resulting source tree. It does not include the
  note, checkers, verifier inputs or unchanged selections. Keep the
  workspace quiet. A mismatch on the first pass leaves the attempt
  open without installing any selected bytes.
- When the ID matches, Yard reads each selected output again. Each
  exact kind and digest must match before publication. A failure during
  copying can leave earlier matching objects unreferenced. Checks start
  only after the complete candidate is installed and recorded. Changes
  to files already copied cannot change the frozen bytes.
- An exact retry after cleanup uses the existing verdict. A different
  expected candidate is refused. To require a particular **attempt
  record** instead, use [`status --expect EVIDENCE`](queue.md).
