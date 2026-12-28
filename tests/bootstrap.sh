#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf 'bootstrap: %s\n' "$*" >&2
    exit 1
}

if (( $# != 1 )); then
    printf 'usage: bash tests/bootstrap.sh SLOP_DIR\n' >&2
    exit 2
fi

project=$(pwd -P)
[[ -d $1 ]] || fail "Slop source is not a directory: $1"
slop_input=$(cd -- "$1" && pwd -P)
[[ -x $project/yard ]] || fail "./yard is not executable"
[[ -x $project/yard-recover ]] || fail "./yard-recover is not executable"

rm_bin=$(command -v rm)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/yard-bootstrap.XXXXXX")
cleanup() {
    "$rm_bin" -rf -- "$tmp"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

export_tree() {
    local source=$1 destination=$2

    mkdir "$destination"
    if [[ -e $source/.git ]]; then
        git -C "$source" ls-files -z | tar -cf - -C "$source" --null --files-from=- | tar -xf - -C "$destination"
    else
        tar -cf - -C "$source" . | tar -xf - -C "$destination"
    fi
}

save_snapshot() {
    local yard=$1 source=$2 id

    id=$("$yard" save "$store" "$source")
    if [[ ! $id =~ ^[0-9a-f]{64}$ ]]; then
        printf 'bootstrap: save did not print exactly one snapshot ID for %s\n' "$source" >&2
        return 1
    fi
    printf '%s\n' "$id"
}

handoff() {
    local label=$1 source=$2
    "$project/yard" capture "$store" "$source" bootstrap "$label" > "$tmp/$label.json"
    "$project/yard" resolve "$store" bootstrap "$label" < "$tmp/$label.json"
}

write_modes() {
    local root=$1

    find "$root" -mindepth 1 \
        \( -type f -perm /111 -printf 'x %P\n' \) -o \
        \( -type f -printf 'f %P\n' \) -o \
        \( -type d -printf 'd %P\n' \) -o \
        \( -type l -printf 'l %P\n' \) -o \
        -printf '? %P\n' | LC_ALL=C sort
}

compare_trees() {
    local label=$1 expected=$2 actual=$3

    if ! diff -r --no-dereference -- "$expected" "$actual"; then
        fail "$label restored bytes or tree differ"
    fi
    write_modes "$expected" > "$tmp/$label.expected.modes"
    write_modes "$actual" > "$tmp/$label.actual.modes"
    if ! diff -u -- "$tmp/$label.expected.modes" "$tmp/$label.actual.modes"; then
        fail "$label restored executable bits differ"
    fi
}

pristine=$tmp/pristine
restored=$tmp/restored
store=$tmp/store
mkdir -p "$pristine" "$restored"
pristine_slop=$pristine/slop
pristine_yard=$pristine/yard
restored_slop=$restored/slop
restored_yard=$restored/yard
export_tree "$slop_input" "$pristine_slop"
export_tree "$project" "$pristine_yard"

# The checker is runner-owned and stays outside the workspace and source store.
cat > "$tmp/check-result" <<'CHECK'
#!/bin/sh
set -eu
test -f src/runner.slop
test ! -e scratch.txt
test "$(cat answer.txt)" = "$(cat "$YARD_INPUT_expected")"
# Simulate a new installation while the old runner is waiting here.
# The old process must still be able to resolve and invoke its helpers.
mv -Tf "$YARD_BOOTSTRAP_INSTALL/next" "$YARD_BOOTSTRAP_INSTALL/yard"
CHECK
chmod 700 "$tmp/check-result"
printf 'checkpoint resumed\n' > "$tmp/expected-result"

cat > "$tmp/verify-update" <<'CHECK'
#!/bin/sh
set -eu
test ! -e scratch.txt
test "$(cat answer.txt)" = "checkpoint resumed"
CHECK
chmod 700 "$tmp/verify-update"

isolated_path=$tmp/isolated-path
mkdir "$isolated_path"
tools=(as cat cc cmp cp diff echo find ld ln make mkdir mktemp mv pkg-config printf rm sha256sum sh sort tar)
for tool in "${tools[@]}"; do
    if ! location=$(type -P "$tool"); then
        fail "required tool is unavailable: $tool"
    fi
    [[ $location == /* ]] || location=$project/$location
    [[ -x $location ]] || fail "required tool is not executable: $tool"
    ln -s -- "$location" "$isolated_path/$tool"
done
PATH=$isolated_path
export PATH
for tool in git python python3; do
    if command -v "$tool" >/dev/null 2>&1; then
        fail "$tool is still available on the isolated PATH"
    fi
done

slop_id=$(handoff slop "$pristine_slop")
yard_id=$(handoff yard "$pristine_yard")

runs=$tmp/attempts
"$project/yard" seed "$store" "$runs" "$yard_id" > /dev/null
sender=$tmp/sender
pool=$tmp/incremental
seeded=$("$project/yard" backup "$store" "$runs" "$sender" --incremental --require "$slop_id")
[[ $seeded =~ \"generation\":\"([0-9a-f]{64})\" ]] || fail "missing seed receipt"
initial=${BASH_REMATCH[1]}
"$project/yard" transfer "$sender" "$initial" "$pool" > /dev/null
"$project/yard" start "$store" "$runs" original bootstrap "$yard_id" \
    --fixed answer.txt --check "$tmp/check-result" --input "expected=$tmp/expected-result" > /dev/null
printf 'checkpoint' > "$runs/original/work/answer.txt"
printf 'private draft\n' > "$runs/original/work/scratch.txt"
"$project/yard" checkpoint "$store" "$runs" original --note 'append resumed' > /dev/null
printf 'unrecorded\n' > "$runs/original/work/answer.txt"
"$project/yard" inspect "$store" "$runs" --require "$slop_id" > "$tmp/before.json"

# Recover both source trees with the original runner gone. Build from
# the independent reader's output before activating any copied attempts.
vault=$tmp/vault
saved=$("$project/yard" backup "$store" "$runs" "$vault" --require "$slop_id" --require "$yard_id")
[[ $saved =~ \"generation\":\"([0-9a-f]{64})\" ]] || fail "missing generation receipt"
generation=${BASH_REMATCH[1]}
"$project/yard" transfer "$vault" "$generation" "$sender" --require "$slop_id" > /dev/null
"$project/yard" pack "$sender" "$initial" "$generation" "$tmp/delivery" --require "$yard_id" > /dev/null
rm -rf -- "$sender" "$vault"
"$project/yard" unpack "$tmp/delivery" "$generation" "$pool" --require "$slop_id" > /dev/null
retained=$tmp/retained
"$project/yard" copy-vault "$pool" "$retained" --keep "$generation" --dry-run > /dev/null
[[ ! -e "$retained" ]] || fail "vault plan made changes"
"$project/yard" copy-vault "$pool" "$retained" --keep "$generation" > /dev/null
[[ ! -e "$retained/$initial" ]] || fail "copied an unselected index"
rm -rf -- "$pool" "$tmp/delivery"
pool=$retained
printf 'Packed transfer without the sender passed.\n'
repeat=$("$project/yard" backup "$store" "$runs" "$pool" --incremental --expect "$generation")
[[ $repeat == *'"copied_bytes":0,'* ]] || fail "repeated transfer copied payload"
rm -rf -- "$store" "$runs"
vault=$pool
mv "$tmp/check-result" "$tmp/relocated check"
mv "$tmp/expected-result" "$tmp/relocated rules"
"$project/yard-recover" extract "$vault/.yard-pool-v1/store" "$yard_id" "$tmp/rescue" \
    --entry native/recover.c --entry slop.snapshot > /dev/null
cmp "$pristine_yard/native/recover.c" "$tmp/rescue/native/recover.c"
cmp "$pristine_yard/slop.snapshot" "$tmp/rescue/slop.snapshot"
[[ ! -e "$tmp/rescue/native/io.c" ]] || fail "unexpected file in selected recovery"
"$project/yard-recover" restore "$vault/.yard-pool-v1/store" "$slop_id" "$restored_slop"
"$project/yard-recover" restore "$vault/.yard-pool-v1/store" "$yard_id" "$restored_yard"
compare_trees slop "$pristine_slop" "$restored_slop"
compare_trees yard "$pristine_yard" "$restored_yard"
make -C "$restored_slop" check
make -C "$restored_yard" SLOP_DIR="$restored_slop" all
rebuilt_yard=$restored_yard/yard
[[ -x $rebuilt_yard ]] || fail "rebuilt Yard is not executable"

"$rebuilt_yard" verify-backup "$vault" "$generation" --require "$slop_id" > /dev/null
"$rebuilt_yard" restore-runner "$vault" "$generation" "$tmp/new runner" > "$tmp/receipt"
cmp "$tmp/receipt" "$tmp/new runner/restore.json"
store=$tmp/new\ runner/store
runs=$tmp/new\ runner/runs
test ! -e "$runs/original/work"
"$rebuilt_yard" inspect "$store" "$runs" --expect "$generation" --require "$slop_id" | cmp - "$tmp/before.json"
printf 'Offline generation recovery passed.\n'

new_slop_id=$(save_snapshot "$rebuilt_yard" "$pristine_slop")
new_yard_id=$(save_snapshot "$rebuilt_yard" "$pristine_yard")
[[ $new_slop_id == "$slop_id" ]] || fail "rebuilt Yard changed the Slop snapshot ID"
[[ $new_yard_id == "$yard_id" ]] || fail "rebuilt Yard changed the Yard snapshot ID"
"$rebuilt_yard" verify "$store" "$slop_id"
"$rebuilt_yard" verify "$store" "$yard_id"
"$rebuilt_yard" resolve "$store" bootstrap slop "$slop_id" < "$tmp/slop.json"
"$rebuilt_yard" resolve "$store" bootstrap yard "$yard_id" < "$tmp/yard.json"

# Only this explicit call binds the trusted verifier at its new location.
"$rebuilt_yard" resume "$store" "$runs" replacement original \
    --rebind "$tmp/relocated check" --input "expected=$tmp/relocated rules" > /dev/null
test -f "$runs/replacement/work/scratch.txt"
test "$(cat "$runs/replacement/work/answer.txt")" = checkpoint
printf ' resumed\n' >> "$runs/replacement/work/answer.txt"
plan=$("$rebuilt_yard" preview "$store" "$runs" replacement)
[[ $plan =~ \"candidate\":\"([0-9a-f]{64})\" ]] || fail "missing reviewed ID"
reviewed=${BASH_REMATCH[1]}
test ! -e "$store/snapshots/$reviewed"
export YARD_BOOTSTRAP_INSTALL=$restored_yard
cp -L "$rebuilt_yard" "$restored_yard/next"
result=$("$rebuilt_yard" finish "$store" "$runs" replacement ready --expect "$reviewed")
test ! -e "$restored_yard/next"
"$rebuilt_yard" clean "$store" "$runs" replacement > /dev/null
[[ $("$project/yard" status "$store" "$runs" replacement) == "$result" ]] ||
    fail "original runner could not read the replacement's result"
cp -R "$pristine_yard" "$tmp/expected"
printf 'checkpoint resumed\n' > "$tmp/expected/answer.txt"
candidate=$(save_snapshot "$project/yard" "$tmp/expected")
[[ $reviewed == "$candidate" ]] || fail "reviewed and independently saved snapshots differ"
[[ $result == *'"terminal":true'* && $result == *'"status":"passed"'* &&
   $result == *"\"candidate\":\"$candidate\""* ]] || fail "incorrect replacement result"
"$project/yard-recover" restore "$store" "$candidate" "$tmp/completed"
compare_trees completed "$tmp/expected" "$tmp/completed"
"$rebuilt_yard" inspect "$store" "$runs" --require "$slop_id" --require "$candidate" > "$tmp/after.json"
"$project/yard" inspect "$store" "$runs" --require "$candidate" --require "$slop_id" | cmp - "$tmp/after.json"
printf 'Cross-build inspection passed.\n'
printf 'Cross-build attempt recovery passed.\n'
printf 'Live runner replacement passed.\n'

# The new installation can send one result back to the original binary.
# Neither Git nor a script interpreter other than the shell is on PATH.
sent=$("$rebuilt_yard" offer "$store" "$runs" replacement "$tmp/update")
[[ $sent =~ \"id\":\"([0-9a-f]{64})\" ]] || fail "missing offer ID"
offer_id=${BASH_REMATCH[1]}
peer=$tmp/peer
peer_base=$("$project/yard" save "$peer" "$pristine_yard")
proposal=$("$project/yard" receive "$peer" "$tmp/reviews" proposed local "$peer_base" \
    "$tmp/update" --expect "$offer_id")
[[ $proposal == *'"status":"unverified"'* && $proposal == *"\"candidate\":\"$candidate\""* ]] ||
    fail "incorrect handoff after runner replacement"
rm -- "$tmp/update"
verified=$("$project/yard" recheck "$peer" "$tmp/reviews" reviewed proposed --check "$tmp/verify-update")
[[ $verified == *'"status":"passed"'* ]] || fail "peer did not pass its own check"
printf 'Independent result handoff passed.\n'

printf 'Bootstrap round trip passed.\nSlop: %s\nYard: %s\n' "$slop_id" "$yard_id"
