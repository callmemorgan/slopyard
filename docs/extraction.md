# Recover selected paths

Use `extract` when a worker needs a few files, or to rescue known good
content after damage elsewhere in a store. Both `yard` and the standalone
[recovery reader](format.md) accept the same arguments. The command
takes the full ID of the **source** snapshot and an absent destination.

```text
yard extract STORE ID DEST (--entry PATH | --tree DIR)...
yard-recover extract STORE ID DEST (--entry PATH | --tree DIR)...
./dev extract DEST [--decision DECISION] (--entry PATH | --tree DIR)...
```

- `--entry` installs one file, link or directory at its original path.
  A requested directory alone is empty.
- `--tree` installs a directory and every entry below it. The target
  must be a directory in the snapshot. A link to a directory is a link.
- Repeat either option. Yard takes the union and supplies all required
  parent directories. Paths are exact relative names. There is no glob
  expansion, slash normalization or link traversal.
- Links retain their original target bytes. A target outside the
  selection can be absent. Add it explicitly if needed.
- The project helper uses the current decision by default. Use a full
  decision ID from `history` to select older adopted source. This works
  with a trusted `--project` profile or a restored `--runner` pair.

## Try a partial recovery

Use a built checkout and a temporary store. The final command verifies
the complete snapshot independently.

```sh
set -eu
umask 077
lab=$(mktemp -d)
mkdir -p "$lab/source/app" "$lab/source/lib" "$lab/source/other"
echo answer > "$lab/source/lib/value"
echo local > "$lab/source/app/index"
ln -s ../lib/value "$lab/source/app/ref"
echo unrelated > "$lab/source/other/file"
id=$(./yard save "$lab/store" "$lab/source")
./yard-recover extract "$lab/store" "$id" "$lab/one" --entry app/ref
test -L "$lab/one/app/ref"
test ! -e "$lab/one/lib"
test ! -e "$lab/one/app/index"
./yard extract "$lab/store" "$id" "$lab/part" --tree app --entry lib/value
cmp "$lab/part/app/ref" "$lab/source/lib/value"
cmp "$lab/part/app/index" "$lab/source/app/index"
test ! -e "$lab/part/other"
./yard verify "$lab/store" "$id"
```

The `extract.v1` receipt contains `snapshot`, `entries` (including
parents) and `manifest_entries` (the source count). The project helper
adds `decision` and `destination`. No new snapshot is saved or adopted.

## What gets verified

The reader verifies the whole manifest against the expected source ID,
including ordering, path rules, parent entries and the v1 or v2 header.
It verifies each selected payload while staging the output and validates
each selected link against its depth. A failed selection, a bad selected
blob or an occupied destination prevents publication. A successful
selection says nothing about the payloads it omitted.

For disaster recovery, preserve the damaged store and run the standalone
reader on a quiet copy. Use a known snapshot ID from a trusted record.
A damaged manifest still prevents extraction. Rebuild missing data from
an [independent backup](recovery.md) and verify the whole snapshot before
resuming work. To preserve an existing runner, recover its complete
generation. A directory of selected files cannot replace a runner backup.

## Inspect changes after a worker finishes

A [review](yard-first.md) can export the changed entries from either
side of a frozen result. These forms verify **both complete snapshots**
before extracting any paths. They need no live workspace or checker.

```text
./dev review NAME --changed-before OLD_DIRECTORY
./dev review NAME --changed-after NEW_DIRECTORY
```

The before side includes removed entries. The after side includes new
entries. Both include modified entries and their parent directories.
The JSON retains the entire change list, including absent sides, and
adds `side` and an `extraction` receipt. When the chosen side has no
changed entries, the command fails without creating a directory.
Ordinary `review NAME` keeps its previous output. For a complete working
tree, use `review NAME --restore DEST`.

A selection must fit the host argument limit. Use the full restore for
very large change lists. Keep review directories private. Review never
executes, trusts or adopts the candidate.
