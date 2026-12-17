#!/usr/bin/env bash
# Same input, two well-typed edits, only one correct implementation.
set -euo pipefail
slop_dir=$(cd -- "${1:?expected SLOP_DIR}" && pwd -P)
export SLOP_ATTEMPT_SLOP=$slop_dir/slop
SLOP_ATTEMPT_PYTHON=$(command -v "${PYTHON:-/usr/bin/python3}")
export SLOP_ATTEMPT_PYTHON

tmp=$(mktemp -d "${TMPDIR:-/tmp}/yard-slop-attempts.XXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
store=$tmp/store
runs=$tmp/runs
file=examples/overlap.slop
mkdir -p "$tmp/source/examples"
cp -- "$slop_dir/$file" "$tmp/source/$file"
base=$(./yard save "$store" "$tmp/source")

cat > "$tmp/focus" <<'CHECK'
#!/usr/bin/env bash
set -euo pipefail
"$SLOP_ATTEMPT_SLOP" focus count --file examples/overlap.slop --checked --json |
    "$SLOP_ATTEMPT_PYTHON" -c 'import json, sys; r=json.load(sys.stdin); sys.exit(0 if r.get("name")=="count" and r.get("checked") is True else 1)'
CHECK
cat > "$tmp/behavior" <<'CHECK'
#!/usr/bin/env bash
set -euo pipefail
value=$("$SLOP_ATTEMPT_SLOP" run examples/overlap.slop)
test "$value" = 2
CHECK
chmod +x "$tmp/focus" "$tmp/behavior"

for key in good bad; do
    ./yard start "$store" "$runs" "$key" example/overlap "$base" --allow "$file" \
        --check "$tmp/focus" --check "$tmp/behavior" > /dev/null
done

for key in good bad; do
    work=$runs/$key/work
    cmp "$work/$file" "$tmp/source/$file"
    case $key in
        good) replacement='1+hits'; verdict=passed ;;
        bad)  replacement='hits+2'; verdict=failed ;;
    esac
    sed -i "s/hits=hits+1/hits=$replacement/" "$work/$file"
    cp "$work/$file" "$tmp/$key.expected"
    printf 'temporary probe\n' > "$work/scratch.txt"
    printf '{"kind":"ready","outputs":["%s"]}\n' "$file" |
        ./yard finish "$store" "$runs" "$key" > "$tmp/$key.json"
    candidate=$("$SLOP_ATTEMPT_PYTHON" - "$tmp/$key.json" "$verdict" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    result = json.load(stream)
expected = sys.argv[2]
if result["status"] != expected or [c["result"] for c in result["checks"]] != ["passed", expected]:
    raise SystemExit(f"Unexpected checker results: {result}")
print(result["candidate"])
PY
)
    ./yard clean "$store" "$runs" "$key" > /dev/null
    test ! -e "$work"
    ./yard status "$store" "$runs" "$key" | cmp - "$tmp/$key.json"
    ./yard-recover restore "$store" "$candidate" "$tmp/$key" > /dev/null
    cmp "$tmp/$key.expected" "$tmp/$key/$file"
    test ! -e "$tmp/$key/scratch.txt"
    printf '%s: Focus passed, behavior %s, snapshot %s\n' "$key" "$verdict" "$candidate"
done
./yard-recover restore "$store" "$base" "$tmp/original" > /dev/null
diff -r --no-dereference -- "$tmp/source" "$tmp/original"
