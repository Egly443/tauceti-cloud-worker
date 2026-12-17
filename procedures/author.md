# Procedure: author (a new roadmap target)

The digest names the target (a roadmap section and the declarations still missing), the
roadmap's conventions and the target's README section, the existing declarations in related
files, open PRs in the area, and TauCeti's `AGENTS.md` and PR template.

1. **Confirm the target is still open.** The digest's "Target check against main" must say none of
   the names is declared on main. If one is, or an open PR in the digest already adds it, run
   `bin/run.py giveup --reason "target already done"`.
2. **Read before writing.** Read the target's section and the files the digest lists. Reuse
   existing TauCeti and Mathlib API; search Mathlib (`exact?`, `grep` in
   `.lake/packages/mathlib`) before adding any lemma (Q1, Q2).
3. **Write the smallest complete contribution** that advances the target: the named declarations,
   in the file the roadmap or the existing API places them, with docstrings, following the
   module's style. Keep proofs short (Q5: at most 50 lines each). Drop hypotheses that the
   conclusion doesn't need (Q3).
4. **Iterate on one file**: `lake env lean <file>` from the TauCeti checkout. Avoid whole-library
   builds; `end` runs the lazy build.
5. **Commit** on the branch `begin` checked out, with a `feat:` message naming the declarations.
6. **Write `work/pr-body.md`**: what the PR adds and which roadmap target it advances (cite
   `TauCetiRoadmap/<area>/README.md` and the section), the `Roadmap:` line, the completed
   `Quality pass:` block and the verification note (see `AGENTS.md`). If the roadmap statement is
   wrong, say so in a "Roadmap report" paragraph; never open a roadmap issue.
7. **Write `work/publish.json`**:
   `{"job": "author", "branch": "<branch>", "title": "feat: ...", "body_file": "pr-body.md", "pr": null, "replies": []}`
8. Run `bin/run.py end`.
