#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf 'git-boundary: %s\n' "$*" >&2
    exit 1
}

tmp=$(mktemp -d "${TMPDIR:-/tmp}/yard-git-boundary.XXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM

# Ignore inherited Git configuration, hooks, identity and checkout paths.
fixture_git() {
    env -i PATH="$PATH" HOME="$tmp" GIT_CONFIG_NOSYSTEM=1 \
        GIT_AUTHOR_DATE=2000-01-01T00:00:00Z GIT_COMMITTER_DATE=2000-01-01T00:00:00Z \
        git -C "$tmp/git" -c user.name=Example -c user.email=example@example.invalid "$@"
}

store=$tmp/store
mkdir "$tmp/git" "$tmp/first" "$tmp/second"
fixture_git init -q
printf 'hello\n' > "$tmp/git/readme"
fixture_git add -- readme
fixture_git commit -qm initial
first_commit=$(fixture_git rev-parse HEAD)
first_tree=$(fixture_git rev-parse 'HEAD^{tree}')
fixture_git commit -q --allow-empty -m approved
second_commit=$(fixture_git rev-parse HEAD)
second_tree=$(fixture_git rev-parse 'HEAD^{tree}')

[[ $first_commit != "$second_commit" ]] || fail "commits are not distinct"
[[ $first_tree == "$second_tree" ]] || fail "fixture trees differ"
fixture_git archive "$first_commit" | tar -xf - -C "$tmp/first"
fixture_git archive "$second_commit" | tar -xf - -C "$tmp/second"

first_id=$(./yard save "$store" "$tmp/first")
second_id=$(./yard save "$store" "$tmp/second")
[[ $first_id == "$second_id" ]] || fail "identical commit trees produced different Yard IDs"
[[ $first_id == 4a68d175b59b01a79ce0a1724b98a145fabb82b32c7a50ad04a3c1ffd92904cd ]] ||
    fail "fixture snapshot has the wrong ID: $first_id"
[[ $(./yard list "$store") == "$first_id" ]] || fail "expected exactly one snapshot"

printf 'goodbye\n' > "$tmp/second/readme"
control_id=$(./yard save "$store" "$tmp/second")
[[ $control_id != "$first_id" ]] || fail "changed tree reused the original Yard ID"
restored_id=$(./yard restore "$store" "$first_id" "$tmp/restored")
[[ $restored_id == "$first_id" ]] || fail "restore returned a different Yard ID"
diff -r --no-dereference -- "$tmp/first" "$tmp/restored"

printf 'Git boundary passed.\nCommits: %s %s\nSnapshot: %s\nControl: %s\n' \
    "$first_commit" "$second_commit" "$first_id" "$control_id"
