# Replay and undo

Two passing attempts may disagree without touching the same files. Yard
can try one answer on top of the other. It checks the resulting files in
fresh directories and leaves [adoption](adoption.md) to the runner.

```text
yard replay STORE RUNS NEW_ATTEMPT FROM_ATTEMPT JOB BASE
yard undo   STORE RUNS NEW_ATTEMPT FROM_ATTEMPT JOB BASE
```

Both commands take a passed source attempt, a new name and a target
snapshot. They work after cleaning the original workspace. Each returns
an attempt record with `from` naming the original, `derivation` set to
`replay` or `undo`, and `workspace` set to null. Use the returned
`status` to distinguish a successful check from a recorded failure.

## Two changes, one budget

Run from a built Yard checkout. One task raises the timeout from one to
two seconds. The other doubles the maximum attempts from two to four.
Each uses the whole four-second budget. The combined result takes eight
seconds in the worst case.

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/input"
echo 1000 > "$d/input/timeout"
echo 2 > "$d/input/attempts"
base=$(./yard save "$d/store" "$d/input")
cat > "$d/budget" <<'CHECK'
#!/bin/sh
set -eu
read -r timeout < timeout
read -r attempts < attempts
test "$((timeout * attempts))" -le 4000
CHECK
chmod +x "$d/budget"
for task in timeout attempts; do
    ./yard start "$d/store" "$d/runs" "$task" edit "$base" --fixed "$task" --check "$d/budget"
done
echo 2000 > "$d/runs/timeout/work/timeout"
echo 4 > "$d/runs/attempts/work/attempts"
./yard finish "$d/store" "$d/runs" timeout ready
./yard finish "$d/store" "$d/runs" attempts ready
target=$(./yard status "$d/store" "$d/runs" timeout |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])')
./yard replay "$d/store" "$d/runs" both attempts combine "$target"
```

Both original results say `passed`. The new result says `failed`. The
budget checker supplied the behavioral rule. Yard cannot infer a missing
rule. The [executable tests](../tests/composition.py) also cover the
successful case, selective undo and a conflict inside an added directory.

## Limits

- Replay compares the source attempt's base and candidate. Undo swaps the
  two. Only changes in the declared outputs and deletions are eligible.
  Unchanged entries do nothing, even when the target has modified them.
- At every changed path the target must match the expected prior entry
  exactly, including absence, kind, executable bit and content ID. An
  overlap stops the operation and reports the path in hex. There is no
  line merge. The v1 installer rejects an invalid tree, such as removing
  a directory that gained an unrelated child.
- The new attempt inherits the source's checker list and pinned program
  digests. It reruns every check against the combined snapshot. A bare
  target ID carries no checks. The runner must ensure the checks cover
  the target's requirements as well. The project helper requires both
  project suites. A change in a pinned program calls for a fresh check.
- A conflict before the attempt is recorded yields no verdict. A frozen
  attempt interrupted during checks can continue with `retry`. Check
  `status` after a lost reply. The private record format for derived
  attempts is `yard-derived-v1`. Existing attempts and snapshot v1
  retain their previous encoding.
- The core accepts any specified target. For project work, `./dev undo`
  also requires a recorded adoption and rejects an intervening adoption
  that touched the paths being reversed. A successful undo produces
  another candidate. It cannot reverse deployments or other outside effects.
