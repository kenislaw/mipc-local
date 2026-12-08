# Review rules

This repository is the local Windows viewer for one MIPC camera. Work that is pushed follows the same review shape as [TheGharStation/preservation](https://preservation.thegharstation.com/TheGharStation/preservation). The tracker here is GitHub.

## Before a push

- File an issue first. Search the open issues and do not file a duplicate.
- Assign yourself on that issue before the branch.
- One branch per issue, cut from current `main`, named `mipc-local/<area>/<what>`.
- Set the repository identity before the first commit. The author name is Kenislaw and the author email is matrixkenio@gmail.com. Do not use a machine account name.

## What a pull request contains

- A short paragraph on what is wrong or what changes.
- The checks that were run, and what was not run.
- What was left out, with issue numbers.
- `Closes #N` when the pull request finishes the issue, or `Part of #N` when it does not.
- One type label (`bug`, `documentation`, or `enhancement`) and `needs review`.

## Labels

Copied from the preservation Forgejo rules (`tools/forgejo/README.md`, "Labels"). This repository uses `bug`, `documentation`, `enhancement`, `needs review`, `needs work`, `needs testing`, and `merge ready`. Do not invent another label. `merge ready` and `needs review` are never on together. Never put `needs review` or `merge ready` on an issue.

Every issue and every pull request carries exactly one of `bug`,
`documentation`, or `enhancement`. `documentation` is a type on its
own, not a second label beside another type. Add `needs work` on an
issue only when its description is knowingly incomplete. Add `needs
testing` on an issue only when the work exists and still needs a test.
Leave a status label off when it does not apply. `merge ready` beside
`needs work` or `needs testing` is wrong. Preservation also has
`cleanup`, `analysis`, `experiment`, `needs capture`, and `needs
in-game testing`. This repository does not use those. Agents do not
add GitHub's `duplicate`, `invalid`, `wontfix`, `question`, `help
wanted`, `good first issue`, or `accessibility`.

Findings are `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, or `NIT`. `MEDIUM` and above block. `LOW` and `NIT` do not.

| Event | Labels after it |
|:--|:--|
| The author opens the pull request | a type, and `needs review`, `needs testing`, or both |
| A review finds something above `LOW`, or `needs work` stays | add `needs work`, remove `merge ready` and `needs review` |
| A review finds only `LOW` or `NIT`, and nothing holds it back | add `merge ready`, remove `needs review` |
| A review leaves `needs testing` or another reviewer's `needs work` | remove `merge ready` and `needs review`; that label stays until a review settles it |
| The author pushes after a review | add `needs review`, which removes `merge ready`. A merge of `main` alone, on a pull request that is already `merge ready`, whose own work is unchanged, keeps the labels |
| The author answers a review that left `needs work`: fixes are pushed, then one reply names every finding | add `needs review` and remove `needs work` together |
| Tests pass, the head is still the commit the latest review read, and that review left nothing above `LOW` and no `needs work` | remove `needs testing` and set `merge ready`, not `needs review`. A later push or a failed test puts `needs review` back |

A pull request whose base is not `main` does not keep `merge ready`.

Reviews are comments. The verdict is in the summary: "nothing blocking" or "changes needed". Do not approve, and do not request changes, unless the owner asks for that verdict on that pull request. Do not push to `main`, and do not force-push. A finding on a changed line is fixed on that branch, or answered. A defect outside those lines is a new issue.

On 2026-12-06 the owner changed two Forgejo defaults for this repository. A review of the current head with no findings above `LOW` is not finished until the correctness check below has run on that same commit. When the check passes, remove `needs review` and add `merge ready`, including when the reviewer is the author, and then merge. When the check fails, leave `needs review` on, leave `merge ready` off, and do not merge.

## Correctness check

Run this on the commit the latest review read, before the merge:

1. That review found nothing above `LOW`, and `needs work` is off.
2. The base is `main`, and the pull request is mergeable.
3. `git diff --check` is clean, and the diff contains no conflict markers.
4. `python -m unittest discover -s tests` passes. `python tools/run_tests.py` runs the same tests in parallel processes, in about half the time.
5. No commit was pushed after that review. A new head needs its own review first.

If any step fails before `merge ready` is set, leave `needs review`
on, leave `merge ready` off, and do not merge. A pull request that
already has `merge ready` follows the next section.

## When a pull request is already merge ready

An agent merges an open pull request that is labeled `merge ready`.
Run the correctness check on that pull request's current head first.
The label is not a merge by itself. When every step passes, merge it
into `main` with a merge commit, then fast-forward the local `main`.
When any step fails, remove `merge ready`, add `needs review`, and do
not merge. A pull request that is already merged keeps its type label
and `merge ready`. The Forgejo default that only a person merges does
not apply in this repository.

## Code

- New Python names the type of each parameter and the return value.
- Tests are `unittest`. Do not mock the bytes of a login or a picture. Use a short JPEG or the real function.
- Do not reformat files you are not changing.

## Never commit

- A device password, a Wi-Fi passphrase, or a camera serial.
- A house network name.
- `%APPDATA%\mipc-local\config.json`, virtual environments, and `__pycache__`.
