# Send a result between independent runners

One worker changes a file. A second runner wants that change but has
different local files and its own checks. An **offer** carries the changed
paths, the old state each one expects and the proposed replacement bytes.
It works offline, after cleanup, and without a shared store or history.
The receiver can review the exact local result before executing anything.
To require a signer as well as the expected ID, configure a
[signed exchange](signatures.md) in the trusted project profile.

Use a [backup](recovery.md) for disaster recovery, a [pack](pack.md)
for updates to a private backup vault, and an offer to share selected
changes. An offer cannot recover the sender's runner.

## With the project helper

On the sending runner, start with a finished attempt. Preview its ID
and size. Write the offer to a new path outside the runner.

```text
./dev offer ATTEMPT FILE --dry-run
./dev offer ATTEMPT FILE
```

Transport the file by a suitable private channel. Get the full offer ID
from a trusted source. On the receiving runner, bind the offer to the
current local decision, inspect the changed paths and restore into a
new directory for review.

```text
./dev receive inbox FILE --expect OFFER_ID
./dev review inbox --restore DEST
```

The review lists exact path bytes in hex, with before and after entries
from [yard diff](format.md). Inspect the actual files in `DEST`.
For a large project, [extract the changed entries](extraction.md#inspect-changes-after-a-worker-finishes)
on each side with `review inbox --changed-before OLD` and
`review inbox --changed-after NEW`. The
candidate ID identifies the **whole proposed local tree**, including
the receiver's unchanged files. Edits to the review copy never change
that candidate. The following commands are separate decisions.

```text
./dev check reviewed inbox --trust CANDIDATE
./dev evidence reviewed
./dev adopt reviewed
```

Only check code you trust to run on this host. A checker can execute
code from a candidate with the runner's privileges. There is no sandbox.
A failed check keeps its evidence. Adoption requires a passing local
result and the same starting decision. If the decision has advanced
before checking, receive under a fresh name and review the new result.

Use `./dev --project FILE` for [another project](projects.md) or
`./dev --runner RESTORED_DIR` for a [restored runner](recovery.md).
Paths on the command line start at your working directory. Receive
and review work with the checkers offline. For a proposal imported by
the [GitHub adapter](github.md) use its own review and trust commands.

## Try the native commands

Run from a built Yard checkout. The second runner starts with an extra
file. The only shared input is the old value of the path being changed.

```sh
set -eu
umask 077
demo=$(mktemp -d)
mkdir "$demo/a" "$demo/b"
echo old > "$demo/a/value"
echo old > "$demo/b/value"
echo keep > "$demo/b/local"
left=$(./yard save "$demo/left" "$demo/a")
right=$(./yard save "$demo/right" "$demo/b")
./yard seed "$demo/right" "$demo/in" "$right" > "$demo/seed"
./yard start "$demo/left" "$demo/out" edit job "$left" --fixed value
echo new > "$demo/out/edit/work/value"
echo draft > "$demo/out/edit/work/scratch"
./yard finish "$demo/left" "$demo/out" edit ready
./yard clean "$demo/left" "$demo/out" edit
./yard offer "$demo/left" "$demo/out" edit "$demo/update" > "$demo/receipt"
cat "$demo/receipt"
```

This example reads the sender's ID from the local receipt. Real
recipients need a way to know which ID they intended to receive.

```sh
offer=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' < "$demo/receipt")
./yard receive "$demo/right" "$demo/in" proposal task "$right" "$demo/update" \
    --expect "$offer" > "$demo/proposal"
cat "$demo/proposal"
candidate=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["candidate"])' < "$demo/proposal")
./yard diff "$demo/right" "$right" "$candidate"
./yard-recover restore "$demo/right" "$candidate" "$demo/review"
test "$(cat "$demo/review/value")" = new
test "$(cat "$demo/review/local")" = keep
test ! -e "$demo/review/scratch"
```

The proposal is terminal and unverified. After review, supply the
recipient's checker. In the native interface the explicit recheck is
the permission to run it. The example checker reads only the two files.

```sh
cat > "$demo/check" <<'CHECK'
#!/bin/sh
set -eu
test "$(cat value)" = new
test "$(cat local)" = keep
test ! -e scratch
CHECK
chmod 700 "$demo/check"
./yard recheck "$demo/right" "$demo/in" reviewed proposal --check "$demo/check"
expected=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' < "$demo/seed")
./yard adopt "$demo/right" "$demo/in" reviewed "$expected"
./yard inspect "$demo/right" "$demo/in" --require "$candidate"
```

## Contract

- `yard offer STORE RUNS ATTEMPT FILE [--dry-run]` takes a terminal
  candidate. The sender's verdict never crosses the boundary. Identical
  changes produce identical bytes, even with different checkers or
  histories. No-op selections are omitted. An empty offer is refused.
- `yard receive STORE RUNS NAME JOB BASE FILE --expect OFFER_ID [--proof TEXT]`
  checks the file ID and compares **all** changed paths against BASE
  before installing any replacement. An overlap reports the path in
  hex and leaves the name free. Even a mode-only difference counts.
  There is no line merge. Each directory needs its own entry. Removing
  a directory with an unmentioned child fails the tree check.
- A local adapter can record opaque evidence in `--proof`. The native
  command checks the note's encoding and size only. It assigns no
  authority to that evidence. Exporting the proposal again omits it.
- The receiver records a [proposal](composition.md) with the offer ID
  in its note. Redelivering the same proposal is idempotent. No workspace
  is opened and no checker travels with the file. The ordinary v1 and v2
  readers restore the candidate. As with interrupted saves, a later
  failure can leave unreferenced objects in the store.
- Offers are **plaintext**. They reveal changed paths, old file IDs,
  replacement contents and modes. They omit old contents, unrelated
  files, scratch, notes, checker paths and adoption history. Reserved
  components including `.env`, `.env.*`, `.git`, `.yard` and `.yard-runs`
  are refused. Review the selected files for sensitive data. The ID
  checks exact bytes. It cannot identify a sender or authorize code.

### File format

The offer ID is the lowercase SHA-256 of the exact file bytes. The first
line is `yard-offer-v1` followed by LF. Each record has four NUL-terminated
fields followed by the declared number of raw bytes. The fields are the
raw relative path, old descriptor, new descriptor and decimal body length.
Paths are unique and sorted by unsigned bytes. A descriptor is `-` for
absence, `d -` for a directory, or a [kind](format.md) from `f x l p`,
one space and the lowercase 64-digit blob ID. Only new file and link
descriptors carry bodies. Their length can be zero. Decimal lengths
have no leading zeros except `0`. The two descriptors must differ.

An offer can contain 1 to 1,024 changes in up to 64 MiB. The receiving
attempt must also fit the ordinary 64 KiB record limit. Split large
changes into independently valid and reviewable results.
