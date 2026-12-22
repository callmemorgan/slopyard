# Start with a folder

A trusted runner takes an ordinary directory as its first snapshot.
Each assignment gets its own copy. The runner can inspect, check,
choose and restore results after the original directory goes away.
No Git checkout, network service or user account is needed.

Use a [built Yard checkout](../README.md#build) on Linux with Python 3.10
or later for the optional `dev` helper. With a [runtime archive](installation.md)
use `yard-project` wherever this example uses `./dev`. For an existing Git project,
use a [mirror profile](projects.md#first-assignment) instead.
Run [`./dev doctor PARENT`](installation.md#check-a-new-host) to try the
installation and storage filesystem with disposable data first.

## A complete local project

This trial uses a temporary directory. For real work, keep the project
directory on persistent storage and [back it up](recovery.md).
The check is a trusted executable **outside** the seed folder. It
requires the final answer to match a separate file of expected results.

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir "$lab/source"
printf 'draft\n' > "$lab/source/answer"
printf 'ready\n' > "$lab/expected"
cat > "$lab/verify" <<'CHECK'
#!/bin/sh
set -eu
test ! -e scratch
cmp answer "$YARD_INPUT_expected"
CHECK
chmod 700 "$lab/verify"
./dev create "$lab/project" --source "$lab/source" \
    --check "$lab/verify" --input "expected=$lab/expected"
project_dev() { ./dev --project "$lab/project" "$@"; }
project_dev current
```

Creation saves a **trusted initial input**. It never executes the seed
or the check. The response includes the initial decision ID and snapshot
ID. The project contains a local `project.json` and a private `runner/`
directory with the store and history. Save the first decision ID so
you can request that exact version later.

```sh
first=$(project_dev current | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
project_dev start solve answer
work="$lab/project/runner/runs/solve/work"
printf 'ready\n' > "$work/answer"
printf 'experiment\n' > "$work/scratch"
project_dev checkpoint solve --note "first solution"
project_dev preview solve > "$lab/proposed"
cat "$lab/proposed"
result=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])' < "$lab/proposed")
project_dev finish solve --expect "$result"
project_dev queue --overlaps
project_dev clean solve
project_dev review solve --changed-before "$lab/before"
project_dev review solve --changed-after "$lab/after"
cmp "$lab/before/answer" "$lab/source/answer"
cmp "$lab/after/answer" "$lab/expected"
project_dev review solve --restore "$lab/review"
test ! -e "$lab/review/scratch"
cmp "$lab/review/answer" "$lab/expected"
```

The worker changes ordinary files. Only `answer` enters the candidate.
The checkpoint also contains `scratch`. [Preview](preview.md) reads
the proposed changes before they enter the store. Review reads the frozen result
even after cleanup. Its JSON lists the old and new entries for each
changed path. The exact spelling is in `path_hex` and `path` contains
the UTF-8 name when available. Reviewing never runs a check or selects
the result.

```sh
project_dev evidence solve
project_dev adopt solve
project_dev restore "$lab/latest"
project_dev restore "$lab/first" --decision "$first"
project_dev extract "$lab/one" --decision "$first" --entry answer
cmp "$lab/one/answer" "$lab/source/answer"
cmp "$lab/source/answer" "$lab/first/answer"
cmp "$lab/latest/answer" "$lab/expected"
project_dev history
project_dev inspect
project_dev backup "$lab/vault" --incremental
```

Restores always go to new directories. They work offline without
the original folder, checkers or toolchain. Only a decision in this
runner's history can be selected with `--decision`. Restoring old
bytes does not change what the next worker receives. To propose
reversing an adopted result use [undo](composition.md). For large projects,
[extract selected files or directories](extraction.md) from an adopted
snapshot or export just the changed entries from a worker's result.

## Operational rules

- Start with a quiet plain directory. Every entry is in scope. No ignore
  file is read. Remove private data and build products before capture.
  The default writer refuses Git metadata and environment files.
  For a reviewed template, repeat `--template PATH SHA256` as needed.
  [Private configuration](private.md) has a separate encrypted history.
- Choose a new destination outside the source. Creation prepares a
  private temporary copy beside it and refuses an existing destination.
  A crash can leave private staging data or a partially initialized
  directory. Preserve and inspect it before retrying elsewhere.
- Repeat `--check PROGRAM` for an ordered suite. Use `--input NAME=PATH`
  for a non-secret [verification input](evidence.md). Both resolve from
  the caller's working directory during creation. Checkers have the
  host user's access. Review proposals from other runners with the
  [offer workflow](offers.md) before trusting any submitted code.
- `--project DIR` is shorthand for `--project DIR/project.json`.
  Keep that file under runner control. It records absolute locations
  for the source and check programs, with `runner` relative to the
  profile. A manually configured [project profile](projects.md#profile-contract)
  can use relative locations throughout. The source is used only for
  initial seeding. Ongoing work starts from the selected snapshot.
- Back up the profile and trusted tools separately. To [recover the
  runner](projects.md#restore-and-continue), point a trusted profile
  at the restored directory and verify the expected generation. A
  folder project has no Git endpoint. To share work offline, send an
  [offer](offers.md) or copy a restored source directory.
