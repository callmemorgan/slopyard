# Local adoption

A passing attempt is an option. Adoption is a runner's explicit choice of a
snapshot for future work. Several runners can use the same store and make
different choices. Adoption leaves open workspaces alone and sends nothing
to another machine.

## Start another task from a checked result

Continue the [workspace example](../README.md#try-an-agent-workspace) after
cleaning `try-1`. Python extracts fields for this example. Yard itself runs
without Git or Python.

```sh
set -eu
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
initial=$(./yard seed "$d/store" "$d/runs" "$base")
expected=$(printf '%s\n' "$initial" | field id)
chosen=$(./yard adopt "$d/store" "$d/runs" try-1 "$expected")
next=$(printf '%s\n' "$chosen" | field snapshot)
./yard start "$d/store" "$d/runs" try-2 example "$next" --allow value
test "$(cat "$d/runs/try-2/work/value")" = after
./yard history "$d/store" "$d/runs"
```

For subsequent tasks, read `yard current STORE RUNS` once. Give its
`snapshot` to `start` and retain its `id` for `adopt`. Two choices can
point at identical files. A new choice still invalidates an outstanding
request that names the earlier decision.

## What advances the runner

- `seed` verifies the initial snapshot. Repeating it with that same snapshot
  while still at the initial decision is safe. It cannot reset a runner.
- `finish` and `recheck` record results. The caller decides which checks to
  trust. Adoption uses the recorded verdict without rerunning the programs.
- `adopt` serializes choices for this runner. The expected decision ID must
  still be current. The attempt must have passed against that decision's
  exact snapshot. Yard verifies the candidate again before selecting it.
  A rejected request leaves both attempts intact.
- Repeat the same adoption after a lost reply. If it is still the latest
  decision the response is identical. If another decision has followed,
  inspect history. A stale retry never moves the runner back.
- `history` reads up to 32 records starting at the current decision. Pass
  the last record's `previous` ID for the next page. A null value ends the
  chain. An explicit starting ID looks up a private object. Only the chain
  reached from `current` establishes which choices took effect.

## Recovery

Each `adoption.v1` record has a content ID and a snapshot ID. The initial
choice has null `previous`, `attempt` and `evidence`. Later choices name the
previous decision, a terminal attempt and the checksum of its payload. Use
`yard status STORE RUNS ATTEMPT --expect EVIDENCE` for the job, notes,
outputs and checks bound to that decision. Omit `--expect` to read an
attempt without an independently known record digest.
History checks the links to the attempt records. Use `yard verify` to
revalidate a historical source tree.

The runner installs a record in `RUNS/.adoptions/blobs` before atomically
replacing `RUNS/.adoptions/state` with its ID under a directory lock. A
crash before replacement can leave an unreferenced object. The source
store receives no runner metadata. Back up the private runner directory
and the store together. Losing an attempt can prevent reading a decision.
The snapshot ID and the store still suffice for `yard-recover restore`.

This assumes a trusted local runner. Checksums detect corruption. They
cannot authenticate a caller or prevent a local owner from replacing state.
