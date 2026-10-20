# Lab Exam System — standing rules

The full spec is `notes/EXAM_SYSTEM_MVP_BRIEF.md` (local, gitignored). It is the source of truth.

- Build phase by phase (brief §8). Tests first for crypto, grading, timer and package verification.
- Follow the `production-engineering` plugin skills: `production-python-backend` for `exam_core`,
  the distributor and the master; `production-frontend` for every UI. Check installed library
  versions and the skill's `version-drift.md` before using a library. Run the anti-pattern pass
  at the end of every phase.
- Do not add features outside the brief's §3 scope. If something seems needed, ask.
- Never put answer keys, private keys, wave codes or real student data in the repo, logs or
  test fixtures. Generate sample data at test time.
- Every file format has a `format_version`. Every write is safe to retry.
- `exam_core` has no web or database code.
- Prefer plain, boring solutions a small team can maintain.
- Log every change in `notes/EVOLUTION.md` and every decision in `notes/DECISIONS.md`
  (both local and gitignored).
- Check before committing: `scripts/check.sh` must pass.
