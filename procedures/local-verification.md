# Procedure: local verification

`bin/run.py end` runs `bin/verify-lazy.sh`; you never run the verifier to decide whether to publish.

What it checks: Mathlib comes from cache; only the changed TauCeti modules and their importers are
built; the source guard (no `sorry`, `native_decide`, `set_option`, meta code, forbidden imports),
the axiom check (standard axioms only), the module-system check and lint on touched modules. It
compares against the merge-base with **upstream** `main`, never the fork's own `main`.

What it leaves out: the full library build, which TauCeti's CI runs on every PR. So never claim
`self-tested`, and describe the verification as lazy in the PR (see `AGENTS.md`).

Do not call `tauceti-local-checks`: it exists only inside the reference worker's rounds. While
working, compile single files with `lake env lean <file>`.

Results: exit 0 verified; 1 your change failed (read `work/verify.log`, fix, commit, `end` again);
2 the harness couldn't verify (not your change's fault; stop and report it).
