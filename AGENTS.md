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

## Review

- A review is a comment. Do not approve, and do not request changes, unless the owner asks for that verdict on that pull request.
- Do not merge. A person merges.
- Do not push to `main`, and do not force-push.
- A finding on a line in the pull request is fixed on that branch, or answered. A defect outside those lines is a new issue, not a demand to expand the pull request.
- After a review finding above a nit is fixed, push the new commit and put `needs review` back. Do not mark the pull request merge ready from your own review.

## Code

- New Python names the type of each parameter and the return value.
- Tests are `unittest`. Do not mock the bytes of a login or a picture. Use a short JPEG or the real function.
- Do not reformat files you are not changing.

## Never commit

- A device password, a Wi-Fi passphrase, or a camera serial.
- A house network name.
- `%APPDATA%\mipc-local\config.json`, virtual environments, and `__pycache__`.
