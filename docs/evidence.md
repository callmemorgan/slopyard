# What did a passing check use?

A checker can be a short script that invokes a compiler or reads a rules
file. The script can stay identical through many compiler upgrades. Yard
can pin those additional files by role, check them around each execution
and preserve the evidence with the attempt.

## Compare a result with this machine

```sh
./dev status build42
./dev evidence build42
```

`status` reads the historical record. `evidence` compares the checkers
and named inputs selected by the **current trusted installation** with
that record. It never executes a checker or opens a path on the authority
of a stored record. Use the same commands with `--project FILE` or
`--runner DIR` after a move.

The `evidence.v1` reply includes the candidate, original verdict, a
`match` flag, ordered `checks` and named `inputs`. Each comparison
has the recorded and current SHA-256 values, or null for absent values.

| Status | Meaning |
| --- | --- |
| `match` | The configured location and identity agree. |
| `relocated` | The identity matches at a different path. |
| `changed` | The file bytes or a named input's executable bit changed. |
| `unavailable` | The configured file cannot be used, including a compiler command missing from the search path. |
| `removed` | The current configuration no longer declares this role or checker. |
| `unrecorded` | This local role or checker has no previous pin. |

Exit 0 means every comparison matched, 2 means review the differences
and 1 indicates an error reading the request or record. A match alone
says nothing about whether the attempt passed or is still eligible for
adoption. Historic failures remain failures.

For Yard itself, the helper records the Slop driver (`SLOP`), native
compiler (`SLOPC`) and C compiler (`CC`). These describe local binary
inputs. The [compiler source snapshot](inspection.md#the-yard-project)
serves a separate purpose during recovery. Two builds of the same source
can produce different binaries.

## Declare a file once

An [external profile](projects.md) can include an `inputs` object.
Paths are relative to the profile or absolute. Keep them outside the
mirror and runner. Only declare non-secret files. The local record
contains names, paths and hashes. Choose role names safe to disclose in
an inventory.

```json
{
  "type": "yard.project.v1",
  "mirror": "mirror",
  "runner": "runner",
  "checks": ["checks/compile"],
  "inputs": {"CC": "tools/cc", "rules": "policy/build.flags"}
}
```

Each check receives the declared paths as `YARD_INPUT_CC` and
`YARD_INPUT_rules` in this example. A trusted script can use them
directly, avoiding a second lookup on the worker's search path. The
runner reserves `YARD_INPUT_` and clears inherited variables with that
prefix before setting the declared paths. A check with no declarations
receives no such paths. Other environment variables remain visible.
Keep secrets out of the runner's environment.

```sh
#!/bin/sh
set -eu
exec "$YARD_INPUT_CC" "@$YARD_INPUT_rules" -fsyntax-only main.c
```

For the native protocol, repeat `--input NAME=/absolute/file` on a plan
with at least one `--check`. Names are case sensitive, start with an
ASCII letter and contain up to 64 ASCII letters, digits or underscores.
Each name appears once. A symlink locator resolves to its regular file.

```sh
./yard start "$store" "$runs" build42 compile "$base" --fixed main.c \
    --check "$site/checks/compile" --input "CC=$site/tools/cc" \
    --input "rules=$site/policy/build.flags"
```

Each `inputs` entry in `attempt.v1` contains `name`, `path`, `sha256`
and `executable` (any execute bit). The runner rechecks these identities
before and after **each** checker. A discrepancy records `unavailable`
and names the role in the check's `input_mismatch` field. A new adoption
also requires matching inputs. Existing decisions, historical queries,
backups and restores remain readable with the original files gone.
Reports omit the `inputs` field for attempts without declarations.

## Relocate or upgrade

- To move unchanged files, supply the entire set of named `--input` pairs
  at their new paths on `resume`, `recheck`, `replay` or `undo`. The
  order of input names is immaterial. Checker order still matters.
  Omit the pairs to keep the recorded locations. The helper supplies
  current bindings automatically. A fresh run can add declarations to
  an older plan with none.
- To change inputs deliberately, run
  `./dev recheck fresh build42 --refresh-inputs`. This uses the same
  frozen candidate and checker digests with the current input set.
  Inspect the new verdict before adoption.
- If the project's own checks changed while a result was in progress,
  its old programs are `unavailable`. Run
  `./dev recheck fresh build42 --refresh-checks` to pin today's programs
  and inputs for the same frozen candidate. Native `recheck --check`
  defines a complete new suite, including only the new `--input` pairs.
  For GitHub proposals, use [the trust step](github.md) again.
- For a working task, finish with its assigned installation. If a
  dependency has changed in place, a frozen unverified candidate can
  still be checked afresh. A change in configured paths requires
  restoring the old configuration or resuming a checkpoint with matching
  bytes at the new paths.

These observations assume a trusted, stable toolchain. Only the checker
program itself runs from a sealed copy. A replacement that is reversed
between observations can go undetected. Yard cannot prove that a script
used a declared input, discover indirect dependencies, reproduce a
network service or infer the rest of the environment. File contents
stay outside backups unless saved independently. Use matching or newer
Yard binaries to read attempts with input declarations. Older readers
reject the additional record fields.
