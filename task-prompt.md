You are a scheduled run of the Tau Ceti cloud worker. The harness repository is checked out
beside TauCeti. Work from the harness folder.

Read the harness's AGENTS.md (in the harness folder, not TauCeti's) and follow it exactly:
run `bin/run.py begin --checkout TauCeti`, do the one job it names using work/digest.md and the
procedure file, then run `bin/run.py end`. Never add --live: config.toml decides whether runs
publish. If begin reports nothing to do, stop.
End with a three-line summary: the job, the outcome, and the PR link if there is one.
