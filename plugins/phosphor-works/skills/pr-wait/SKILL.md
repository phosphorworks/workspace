---
name: pr-wait
description: "Wait for the CI of one or more pull requests, and merge them when every check passes, with workspace/tools/pr-wait. It fails fast on the first failed check and prints its log, stops on a conflict, a draft or a closed PR, never merges a PR that someone else opened, and merges a change set in order. Use when: wait for CI, wait for the checks, watch the PR, merge when green, is CI done, merge the change set, babysit the PRs."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Wait for pull requests

Use `workspace/tools/pr-wait` for every wait on CI. Do not write a polling loop, do not `sleep` and check by hand,
and do not use `gh pr checks --watch`. The tool asks GitHub once a minute for each PR, so it stays inside the API
limits, and it always ends with one result for each PR.

Green checks do not replace a review. Before you open a PR, review the diff with the reviewer agents that own its
files, in parallel, and fix what they find. The PR body lists each finding and what you did about it.

## Run it

1. Start it with the Bash tool and `run_in_background: true`. The harness tells you when it exits. Do not poll its
   output while it runs.

   | Goal | Command |
   | --- | --- |
   | Wait for the checks | `../workspace/tools/pr-wait Lambent#26` |
   | Merge when green | `../workspace/tools/pr-wait --merge Lambent#26 PlasmaZones#1330` |
   | Merge a change set | `../workspace/tools/pr-wait --merge --in-order phosphor-libs#80 PlasmaZones#1330 workspace#90` |

2. Read the last line when it exits. It gives the result of each PR, and the head commit of each merged one. A
   commit that you pushed after that head is not in main.

`../workspace/tools/pr-wait --status` shows the runs of the tool on the machine: each PR with its result so far and
its count of passed checks. Each run keeps this state in a file that it locks, in
`$XDG_STATE_HOME/phosphor-works/pr-wait/`. `--status --json` prints it for a program.

A PR is `REPO#N` (a phosphor-works repository), `OWNER/REPO#N` or a URL. Give a change set in the order of
`tools/change status`: libraries first, `workspace` last.

## Results

| Result | Exit | What to do |
| --- | --- | --- |
| `passed`, `merged`, `no-checks` | 0 | Continue. `no-checks` means that the repository has no workflow that runs on pull requests and no check started in 10 minutes. A PR in a repository with pull request CI waits for its checks, however late they start. |
| `failed` | 1 | Read the failed check and log lines that the tool printed. Fix the root cause and push. Do not re-run a flaky check. A canceled check of a replaced run does not count. |
| `conflict` | 2 | Rebase the branch onto `origin/main`, resolve, push with `git push --force-with-lease origin BRANCH`, and start the tool again. Never merge `main` into the branch. |
| `draft`, `unmergeable` | 2 | Read why. Mark the PR ready (`gh pr ready`) only when it is yours and complete. |
| `not-mine` | 2 | Someone else opened the PR. Do not merge it. |
| `closed`, `stopped` | 2 | `stopped` means that another PR ended badly first, a PR before it in `--in-order` did not merge, or the PR needs a repair (exit 5). |
| `timeout` | 3 | The checks ran longer than `--timeout` (default 4 h). Look at the run before you wait again. |
| `merged` with a `WARNING` | 5 | The merge is done, but a PR above is closed, has a base that is gone, or gave no state. Run the commands that the tool prints. Another bad result sets its own exit code, but the last line still names the repair. |
| (stale copy) | 4 | The checkout that holds the tool lacks the last change to `tools/pr-wait` on `origin/main`. Update that checkout (`git -C ../workspace pull --ff-only` on `main`, or `tools/setup`) and start the tool again. Never run an old copy. |

The log shows each workflow run as an entry beside its checks, such as `CI (run 123)`. The entry is pending until
the run ends. A run is replaced when the commit has another run of the same workflow and event that is not canceled
or skipped. The tool leaves out the canceled checks of a replaced run, and its entry when the run was canceled.

The first PR that ends badly stops the wait for all of them. Add `--keep-going` to wait for every PR.

## Before a merge

With `--merge`, the tool reads the head commit again through the REST API just before it merges. It merges only
when all of these are true:

- The REST head is the GraphQL head.
- Every check run has a conclusion of success, skipped or neutral, whatever its status says. The canceled checks of
  a replaced run do not count.
- Every commit status passed.
- The count of checks is not smaller than the most that the tool saw for that commit.
- Every workflow run of the commit is completed.

Otherwise the PR waits for the next round, and the tool prints why. It merges with `--match-head-commit`, so a push after the check stops the merge.

When an open PR outside the stack has the branch as its base, the tool does not delete the branch. The repository
setting deletes it, and GitHub then changes the base of the other PR. The tool reads that PR again for at most a
minute.

The log shows the checks and their states on each round where they changed, and the full list just before a
merge. A PR that someone else merged shows `merged on GitHub, not by this run`.

## Change sets

With `--in-order`, the tool merges each PR only after the one before it merged. After a library merges, an app
usually must move its pin before its own PR can merge. In that case, merge the library PRs with one run, move the
pins and push, then run the tool again for the apps and `workspace`.
