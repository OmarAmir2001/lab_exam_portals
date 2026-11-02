# Lab Exam System — standing rules

The architecture is described in `docs/architecture/SDD.md` (viewpoints and perspectives, draw.io diagrams). It is the source of truth; keep it current when a change affects a view.

**Goal: a production-capable system named Momtahan (ممتحن).** The scope is this semester's first
real run, not a prototype: build everything to production quality.

**UI:** every screen follows the design system in `docs/design/`
(`DESIGN.md` + the kiosk mock `kiosk-mock.png` / `.html`) for looks and `docs/UX_SPEC.md` for behaviour (next step first,
designed states, risky actions folded, checks in its §9). Tailwind 4 compiled at build time,
fonts and icons bundled (no CDN, no inline scripts or styles), and only real data on screen:
never decorative status claims.

- Tests first for crypto, grading, timer and package verification.
- Follow the `production-engineering` plugin skills: `production-python-backend` for `exam_core`,
  the distributor and the master; `production-frontend` for every UI. Check installed library
  versions and the skill's `version-drift.md` before using a library. Run the anti-pattern pass
  at the end of every phase.
- Do not add features outside the SDD's scope (§3.4). If something seems needed, ask.
- Never put answer keys, private keys, wave codes or real student data in the repo, logs or
  test fixtures. Generate sample data at test time.
- Every file format has a `format_version`. Every write is safe to retry.
- `exam_core` has no web or database code.
- Prefer plain, boring solutions a small team can maintain.
- Log every change in `notes/EVOLUTION.md` and every decision in `notes/DECISIONS.md`
  (both local and gitignored).
- Check before committing: `scripts/check.sh` must pass.
