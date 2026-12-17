# Procedure: fix-ci (a failed pr-build check)

The digest has the output of each failed `pr-build / …` check on the PR's current commit.

1. Find the cause in the check output. Reproduce it locally with `lake env lean <file>` on the
   failing module where possible.
2. If the failure is infrastructure (a runner, cache or network problem, not the PR's code), make
   no change: run `bin/run.py giveup --reason "CI failure is infrastructure: <one line>"`.
3. Otherwise fix the code, commit on the PR's branch, and update `work/pr-body.md`'s Quality pass
   lines if declarations changed (`begin` put the PR's current description there).
4. Write `work/publish.json` with `"job": "fix-ci"`, the branch, `"pr": <n>`, `"replies": []`.
5. Run `bin/run.py end`.
