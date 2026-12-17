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

isolated_path=$tmp/isolated-path
mkdir "$isolated_path"
tools=(as cat cc cmp cp diff echo find ld make mkdir mktemp mv pkg-config printf rm sha256sum sh sort tar)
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
"$project/yard-recover" restore "$store" "$slop_id" "$restored_slop"
"$project/yard-recover" restore "$store" "$yard_id" "$restored_yard"
compare_trees slop "$pristine_slop" "$restored_slop"
compare_trees yard "$pristine_yard" "$restored_yard"

make -C "$restored_slop" check
make -C "$restored_yard" SLOP_DIR="$restored_slop" all
rebuilt_yard=$restored_yard/yard
[[ -x $rebuilt_yard ]] || fail "rebuilt Yard is not executable"

new_slop_id=$(save_snapshot "$rebuilt_yard" "$pristine_slop")
new_yard_id=$(save_snapshot "$rebuilt_yard" "$pristine_yard")
[[ $new_slop_id == "$slop_id" ]] || fail "rebuilt Yard changed the Slop snapshot ID"
[[ $new_yard_id == "$yard_id" ]] || fail "rebuilt Yard changed the Yard snapshot ID"
"$rebuilt_yard" verify "$store" "$slop_id"
"$rebuilt_yard" verify "$store" "$yard_id"
"$rebuilt_yard" resolve "$store" bootstrap slop "$slop_id" < "$tmp/slop.json"
"$rebuilt_yard" resolve "$store" bootstrap yard "$yard_id" < "$tmp/yard.json"

printf 'Bootstrap round trip passed.\nSlop: %s\nYard: %s\n' "$slop_id" "$yard_id"
