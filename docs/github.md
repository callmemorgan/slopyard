# Using GitHub with Yard

Run `./dev github` in a [built mirror checkout](development.md#first-task)
with a seeded Yard runner, Git and Python 3.10+. Use a full clone with
`origin` pointing at the project. Git uses the checkout's existing
authentication. Publication requires one matching fetch and push URL.

A contributor can keep using GitHub. The runner can inspect the contributor's
change, test it with local work, and decide whether to adopt the result.
Publication is a separate operation.

For an [external project](projects.md), use `./dev --project FILE github`
in place of `./dev github` throughout. The helper uses the configured
mirror and checks. It reads all tracked files, including ignored files
already present in the Git tree. One batch reader streams the raw blobs.
Exact template pins apply to every imported tree and every round trip.

## Review a pull request

```sh
./dev github import review-42 --pr 42
./dev github diff review-42
./dev status review-42
```

The adapter resolves [GitHub's PR head ref](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/checking-out-pull-requests-locally)
at `origin`, including for a fork. It pins the Git commit and finds its
unique merge base with the local Git HEAD. The local Git tree must already
appear in the adopted Yard history. A shallow or unrelated history may lack
the required base.

Import reads committed blobs directly. It leaves the checkout, index and
current decision alone. It records a terminal `unverified` proposal with
no editable workspace. The `github` field in the import response and the
private attempt note identify the endpoint fingerprint, ref, local Git
anchor, merge base, source commit and source snapshot IDs. A ref identifies
a submission. It does not attest to PR approvals, open status or CI results.

On this public repository, **Preview Yard proposal** builds the base revision
and imports the PR without running its files. It checks the event's base and
head against the parents of [GitHub's test merge](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#how-the-merge-branch-affects-your-workflow).
It then reads that merge into a temporary store. The job fails if its snapshot
ID differs from Yard's proposed candidate. The [job summary](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#adding-a-job-summary)
shows both Git revisions, the Yard base, the candidate ID and change counts.

The separate bootstrap job runs the tests on that GitHub merge and checks any
`Yard-Snapshot` trailer against the committed files. Unpublished local work
can produce a different candidate, so review and check the local result
before adopting it.

Yard applies the changed entries to its current selection. Unrelated local
changes survive. A changed path with a different starting entry blocks
the import. The proposed `candidate` can therefore differ from the PR
head's snapshot. Review that exact combined result. Use
`./yard restore .yard CANDIDATE FRESH_DIRECTORY` to inspect binary contents.

**Only run trusted code on this host.** The check step executes the proposed
Makefile, compiler inputs and tests with the runner's access. Use a disposable,
isolated environment without credentials for unfamiliar code. The runner
does not provide a sandbox. After review, replace `CANDIDATE` below with
the full 64-character candidate snapshot ID.

```sh
./dev github check checked-42 review-42 --trust CANDIDATE
./dev status checked-42
./dev adopt checked-42
```

The check creates a separate attempt against the immutable candidate with
both pinned project suites. A failed or unavailable check exits nonzero.
Only a passing checked attempt is eligible for adoption. The driver
rechecks the origin, Git anchor, source ref and Yard decision before
checking and adopting. If any has moved, import again with a new name
and review the new candidate. These are observations at command time.
GitHub and the local runner do not share a transaction.

## Receive changes already on a branch

Use `./dev github import upstream --branch main` before pulling external
changes into the checkout. Inspect, check and adopt as for a PR. If
GitHub advanced the mirror, a subsequent publication can use that exact
adopted Git tip as its parent. If there are no additional local changes,
Yard can fast-forward the mirror to the original Git commit.

## Publish adopted work

```sh
./dev github publish --message "Handle empty input"
```

This previews the destination, expected tip, selected decision, snapshot
and projected Git tree. Review `./dev patch` for the actual contents.
A preview can write temporary or unreachable Git objects. It never updates
a branch or publishes a ref. To require the previewed decision, substitute
its full ID for `DECISION`.

```sh
./dev github publish --decision DECISION --message "Handle empty input" --push
./dev verify-mirror
```

By default the destination is the current branch on `origin`. Use
`--branch yard/empty-input` on both commands to publish a separate review
branch while leaving the local branch alone. Open or merge PRs through
the normal GitHub workflow. The adapter never posts comments, grants
approvals or closes a PR.

The adapter uses a private index, checks the Git tree against the selected
Yard snapshot and prepares a single-parent commit when needed. It uses
the public subject and a `Yard-Snapshot` trailer. Git's `commit.gpgSign`
setting enables commit signing and local signature verification. Configure
verification for the signing key before publishing. The commit uses
[Git plumbing](https://git-scm.com/docs/git-commit-tree). It does not
invoke local commit hooks. A push still runs the normal push checks.

A PR import publishes as a new projection. Its original commits and
signatures do not enter the public history through this operation.
Choose the public subject and attribution accordingly. The private attempt
records retain provenance. An upstream branch already on the destination
retains its own history.

## Recover from races

- A dirty tracked checkout, unrepresentable tree, unknown upstream update,
  or divergent Git history stops publication. No automatic history rewrite
  is available. A new branch requires a published local base.
- Every update is a direct child of the observed tip. The push uses an
  [explicit expected ref value](https://git-scm.com/docs/git-push)
  to reject a concurrent move. The adapter confirms the remote commit
  before fast-forwarding the checked-out branch. It does not stash edits.
- If the reply is lost, retry the same request. Local Git refs under
  `refs/yard/publications/` preserve the prepared commit. An already
  matching publication returns `in-sync`. Inspect both sides if the
  remote succeeded but the local fast-forward failed.
- If GitHub merged a review branch under a different commit ID, preview
  `./dev github sync`. Then use `./dev github sync --commit SHA` with the
  reported full commit ID. This fast-forwards the local mirror only when
  the GitHub tree exactly matches the current Yard selection. If the
  contents differ, import the branch for review.

## Scope

This adapter handles a whole project. Binary files, executable bits,
safe links and byte-valued names round-trip. Gitlinks, reserved paths,
unsafe symlinks and lossy exports such as empty directories fail closed.
Large-file pointers remain ordinary Git blob bytes. Fetching can download
Git objects even when Yard later refuses the proposal. The local stores
are unencrypted. Always review selected content for secrets.

Run `make check-dev` for the [offline GitHub fixtures](../tests/github.py),
including a separate contributor clone, simulated PR refs, stale inputs,
branch publication and recovery after a rejected or interrupted push.
