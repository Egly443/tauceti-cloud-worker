# Procedure: rebase (the PR conflicts with main)

1. `git fetch upstream main`, then `git rebase upstream/main` on the PR's branch.
2. Resolve each conflict keeping upstream's changes plus only this PR's own work. If upstream now
   contains the PR's declarations (someone else landed them), run
   `bin/run.py giveup --reason "superseded on main"`.
3. Check the touched files still compile (`lake env lean <file>`).
4. Write `work/publish.json` with `"job": "rebase"`, the branch, `"pr": <n>`, `"replies": []`.
   `work/pr-body.md` already holds the PR's current description; change it only if declarations
   changed.
5. Run `bin/run.py end` (it pushes with `--force-with-lease`, the only force-push allowed).
