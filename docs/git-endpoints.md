# Git endpoints and migration

**Implemented today.** The [GitHub adapter](github.md) in the project driver
can import a PR head or branch from `origin`, propose its changes on top of
the current Yard decision, and publish an adopted full tree. The adapter
records Git object IDs separately from Yard's [snapshots](format.md).
The Slop runner handles [proposals](composition.md#bring-in-an-external-proposal)
without knowing about Git. A Git server, filtered projections and historical
archives remain design proposals.

A Yard can expose zero or more Git repositories. Each endpoint selects the paths, audience and history it may publish. Enabling one leaves native storage and recovery unchanged. We use **hybrid** to describe using both interfaces on the same work. It does not require a separate project type.

**The tradeoff for a team.** Existing tools could clone a conventional repository and follow its published history. A Git checkout alone would not back up the whole Yard. If original commit IDs matter to downstream builds, keep a lossless archive. If a narrower audience must see a filtered history, give that audience a separate endpoint with its own IDs. No migration mode can promise both unchanged original commits and removal of data those commits reference.

## Two commits with one snapshot

This example runs today with Git, tar and a built Yard on a Linux host. It exports one small tree twice. The second commit records a decision without changing the files.

```sh
(
  set -eu
  d=$(mktemp -d)
  trap 'rm -rf "$d"' EXIT
  export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
  git init -q "$d/git"
  git -C "$d/git" config user.name Example
  git -C "$d/git" config user.email example@example.invalid
  printf 'hello\n' > "$d/git/readme"
  git -C "$d/git" add readme
  git -C "$d/git" commit -qm initial
  git -C "$d/git" commit -q --allow-empty -m approved
  mkdir "$d/tree"
  for rev in HEAD^ HEAD; do
    git -C "$d/git" show -s --format='%h %s' "$rev"
    git -C "$d/git" archive -o "$d/files.tar" "$rev"
    tar -xf "$d/files.tar" -C "$d/tree"
    ./yard save "$d/store" "$d/tree"
  done
  test "$(./yard list "$d/store" | wc -l)" -eq 1
)
```

Expect two different Git commit IDs and the same Yard ID twice, starting with `4a68d175`. The [Git commit](https://git-scm.com/docs/git-commit-tree) records more than the tree. The two source commits may both map to one Yard snapshot. Nothing in the snapshot can reconstruct the word `approved`. A commit message alone also proves no approval authority.

This example deliberately uses identical files, with no export attributes or submodules. Extracting arbitrary revisions over one directory could retain deleted paths. A real importer must evaluate each source tree independently.

## Choose what survives migration

Import depth and ongoing Git access are independent. An archive can remain private with no live endpoint. A fresh import can later publish a new Git history.

| Proposed mode | Keep | Give up |
| --- | --- | --- |
| Fresh | One selected, representable tree and an import report | Original ancestry, commit IDs, messages, tags and signatures |
| Historical | Distinct representable snapshots plus an adapter-owned map from each selected commit to its outcome, ordered parents and selected metadata | Reproducing exact Git objects, original signatures and undocumented metadata is not guaranteed |
| Lossless Git archive | The source object format, exact Git object contents and types reachable from named refs, and a frozen map of those refs to their original targets | No automatic copy of hosting data such as issues or reviews, local reflogs, untracked files, unreachable objects, separate submodule repositories or external large-file payloads |

Before importing, enumerate the selected refs and scope, then report each unsupported or omitted item. Refuse an incomplete archive if required reachable Git objects are missing. For native conversion, fail the affected conversion or require an explicit omission or transformation policy. Never silently equate a partial tree with the original. An archive can preserve objects that Yard cannot safely materialize. Keep that archive in a separately authorized store, especially when older revisions contain sensitive data.

For example, a history containing a submodule can have an archive result of `complete` and a native conversion result of `blocked` for the same commit. The adapter records the source object format, commit ID, conversion policy, outcome and reason. It supplies a Yard snapshot ID only for a completed conversion. Multiple source commits can reference the same snapshot, and different path selections can produce different snapshots from one commit.

**Lossless means a Git round trip within the declared scope.** Reconstruct a fresh Git object database and compare ref targets, object types, IDs and uncompressed contents. Pack layout may differ. Preserving [signed object bytes](https://git-scm.com/docs/gitformat-signature) preserves the original signature material. It confers no trust in the signer. A rewritten commit cannot inherit the original signature.

## What a Git client gives up

| Native information | What a Git client receives |
| --- | --- |
| Private captures, personal settings and discarded attempts | Nothing unless deliberately included in a separate, authorized export. No placeholder, private digest or local counter by default. |
| Multiple live compositions | The specific tree selected for a ref. A clone does not reveal every possible combination. |
| Empty directories and path policies | Ordinary file checkout omits empty directories. Native access rules and retention do not travel with copied bytes. |
| Agent attempts, verification and consumer adoption | Only explicitly published metadata. A successful fetch proves none of those decisions. |
| A coordinated change spanning several endpoints | Each endpoint can advance separately. Clients can temporarily observe different versions. |

A Git-originated change also brings less information back. Preserve the submitted Git identity where promised. Do not infer missing task intent, test results or deployment approval. A native change outside an endpoint's scope should have no visible effect on that endpoint.

## Design for filtered read-only projections

An endpoint configuration fixes its audience, allowed source paths, destination paths, metadata rules, history selection and Git object format. Reject conflicting destination paths. Use a distinct generation for a changed projection contract.

1. Start from an explicitly selected native result. Construct the authorized tree and published metadata. Never walk private draft ancestry to discover what to send.
2. Build new commits using only permitted endpoint parents. Reuse an original Git object only when its entire reachable history and metadata are authorized for that audience.
3. Persist a mapping from endpoint, generation and publication identity to the exact Git object. Repeating a publication returns the previous ID. A deliberate second publication may use the same tree with a different message or parent. A hidden-only change creates no publication.
4. Validate the complete set of reachable objects before advertising a ref. Keep each served object store restricted to its audience. [Git namespaces alone do not isolate private objects](https://git-scm.com/docs/gitnamespaces#_security).
5. Keep ordinary updates fast-forward within a generation. If policy narrows, stop incompatible access before exposing a replacement history. Report the new generation and required client action. Previously fetched copies cannot be recalled.

Do not offer unrestricted access to the original archive through a filtered endpoint. Removing a path from the newest tree leaves earlier versions reachable when the old parents are retained.

## Later, accept scoped proposals

Suppose `sdk.git` exposes `sdk/` at its root and `all.git` exposes `sdk/` and `service/`. Both point to publications derived from the same native state.

- An SDK push changing `client.ts` proposes a change to `sdk/client.ts`. The absence of `service/` from that checkout never means delete it.
- If `all.git` changes the same file first, reject the stale SDK proposal or rebuild it against the new basis and repeat required checks. Never let arrival order silently overwrite accepted work.
- If only `service/` changed, preserve it. Recheck any affected cross-project requirements before adoption. Disjoint paths do not imply compatible behavior.
- An unsupported mapping, changed endpoint generation, unauthorized path or missing base stops the proposal. Never guess a target by matching a snapshot hash alone.

The first writable design should expose a dedicated proposal ref. A successful push to that ref acknowledges receipt only. The ordinary read ref advances after acceptance and a new authorized projection. Direct pushes to shared read refs, unrestricted force-push and multi-endpoint atomicity are outside that design.

## Compatibility fixtures

These cases include future archival and filtered endpoint behavior. Run `make check-git` for the first row’s snapshot behavior. Run `make check-dev` for the implemented full-tree GitHub adapter and its disposable remote.

| Fixture | Required observation |
| --- | --- |
| Empty commit after a normal commit | One native tree. Historical import preserves two mapping entries. Lossless export restores both original IDs. |
| Merge with ordered parents, annotated tag and signed commit | Archive round trip preserves exact objects, parent order and ref targets. A filtered rewrite never claims the original signature. |
| Executable file, binary, unusual pathname and empty Yard directory | Preserve representable bytes and mode. Report the directory projection limit. Keep the native snapshot intact. |
| [Submodule gitlink](https://git-scm.com/docs/gitsubmodules), external large-file pointer, or link containing `..` | Preserve raw objects in the authorized archive. Report unresolved content or native refusal. Never follow the link during import. |
| `.env.example` and an earlier private draft with a clean tip | Require [explicit template pins](projects.md#templates-are-explicit-inputs). No private content or private metadata in the served history, even through parents or tags. |
| Public and restricted endpoints with overlapping paths | A restricted-only edit leaves the public ref unchanged. An SDK-only edit preserves every omitted path. |
| Two pushes from the same basis, followed by a retry | No silent lost update. A duplicate submission returns the previous decision. A changed proposal requires a new identity. |
| Source ref rewritten, endpoint scope narrowed, or adapter restarted | Preserve earlier archive records under their policy. Do not silently change published IDs, reuse stale mappings or advertise forbidden history. |

A future hosted service can extend the adapter without making Git part of the compiler, the snapshot format or the independent recovery reader.
