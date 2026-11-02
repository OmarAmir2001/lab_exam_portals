<div align="center">

# Momtahan · ممتحن

**Secure exams in offline computer labs, from the question bank to the marks.**

[![CI](https://github.com/OmarAmir2001/lab_exam_portals/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/OmarAmir2001/lab_exam_portals/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.156-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
<br>
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-4.3-06B6D4?logo=tailwindcss&logoColor=white)
![htmx](https://img.shields.io/badge/htmx-2.0-3366CC?logo=htmx&logoColor=white)
<br>
![uv](https://img.shields.io/badge/uv-package_manager-DE5FE9?logo=uv&logoColor=white)
![Ruff](https://img.shields.io/badge/code_style-Ruff-D7FF64?logo=ruff&logoColor=black)
![Arabic + English](https://img.shields.io/badge/UI-Arabic_%2B_English_(RTL)-1E40AF)

</div>

---

Doctors write question banks; the exam coordinator plans exams and publishes **sealed,
encrypted packages** to the labs; in each lab a **lab master** runs the exam in waves while
students answer on locked-down PCs; sealed results come back and are **marked automatically**.
The lab never depends on the internet: the master works offline and only ever calls out.

## Contents

- [How it fits together](#how-it-fits-together)
- [Quick start](#quick-start)
- [Repository map](#repository-map)
- [The front end](#the-front-end) ← start here if you work on the UI
- [The back end](#the-back-end)
- [Tests and quality](#tests-and-quality)
- [Git workflow](#git-workflow)
- [Documentation](#documentation)

## How it fits together

```mermaid
flowchart LR
    subgraph Institute["Institute server"]
        D["<b>Distributor</b><br/>FastAPI + PostgreSQL<br/>doctors' pages · coordinator console<br/>banks · packages · marking"]
    end
    subgraph Lab["Each computer lab (offline)"]
        M["<b>Lab master</b><br/>FastAPI + SQLite<br/>proctor screen · waves · timer · autosave"]
        K1["Student PC<br/><b>Kiosk</b> (React)"]
        K2["Student PC<br/><b>Kiosk</b> (React)"]
    end
    Doctor(["Doctor / coordinator<br/>(browser)"]) --> D
    M -- "signed sync over mutual TLS<br/>(the master always calls out)" --> D
    Proctor(["Proctor<br/>(proctor station)"]) --> M
    K1 --> M
    K2 --> M
```

| Part | Who uses it | Stack | Code |
|---|---|---|---|
| **Distributor** | doctors, exam coordinator | FastAPI, PostgreSQL, Jinja2 + htmx pages | `apps/distributor` |
| **Lab master** | proctor (admin port), student PCs (portal port) | FastAPI, SQLite, Jinja2 + htmx pages | `apps/master` |
| **Kiosk** | students | React + TypeScript (Vite), served by the master | `apps/kiosk` |
| **exam_core** | all of the above | pure Python: question types, grading, crypto, package and results formats, timer | `packages/exam_core` |
| **Design system** | every screen | Tailwind CSS 4 tokens, components, self-hosted fonts, icon sprite | `ui` |

## Quick start

You need **Python 3.13** with [uv](https://docs.astral.sh/uv/), **Node.js 22+**, and
**Docker** (for PostgreSQL). On Windows, use WSL2.

```bash
git clone https://github.com/OmarAmir2001/lab_exam_portals.git && cd lab_exam_portals
uv sync                       # Python packages (the whole workspace)
npm ci && npm run build       # design system CSS for both apps + the kiosk
uv run python scripts/demo_up.py
```

`demo_up.py` starts PostgreSQL, builds a demo the first time (two labs, sample subjects and
exams, accounts), runs every app and prints the URLs. **Ctrl+C** stops everything. The demo's
logins, URLs and wave codes are written to `notes/DEMO_ACCESS.md` (local only, never
committed).

| Open | URL |
|---|---|
| Distributor (doctors, coordinator) | http://localhost:8000 |
| Proctor screen, lab-101 / lab-102 | http://localhost:19101 · http://localhost:19102 |
| Student kiosk, lab-101 seat 1 | http://localhost:28011 (each seat has its own port: 28012, 28021, ...) |

Before every commit: `scripts/check.sh` (the same check CI runs).

## Repository map

```
apps/
  distributor/   central server: web pages (web/), sync API for masters (sync/), controllers, models
  master/        lab master: proctor screen (admin_app.py), student API (portal_app.py), sync worker
  kiosk/         student exam app (React + TS), built into apps/master/.../web/kiosk
packages/
  exam_core/     shared, framework-free core: questions, grading, crypto, archives, calendar, timer
ui/              design system: theme.css (tokens), components.css, fonts, icons.txt, build scripts
tools/           exam-tools CLI: keys, private CA, sample data, simulated students
scripts/         check.sh (the gate), demo_up.py (local demo), load_test.py, monitoring_secrets.py
docker/          PostgreSQL for tests/demo; the monitoring stack (Prometheus, Loki, Grafana)
lockdown/        PowerShell scripts for the Windows lab PCs
docs/            guides (see Documentation below); docs/design/ is the design system
tests/           pytest: exam_core, distributor (real PostgreSQL), master, integration, tools
```

## The front end

There are **three user interfaces**, built two different ways, sharing **one design system**.

| UI | Pages | Built with | Templates / source |
|---|---|---|---|
| Distributor (doctors + coordinator) | server-rendered | Jinja2 + htmx | `apps/distributor/src/distributor/web/templates/` |
| Proctor screen | server-rendered | Jinja2 + htmx | `apps/master/src/master/web/templates/` |
| Student kiosk | single-page app | React 19 + TypeScript + Vite | `apps/kiosk/src/` |

### The design system (`ui/`)

All three UIs look the same because they share `ui/`:

- **`ui/src/theme.css`**: design tokens (colours, fonts, type scale, spacing, radii) taken from
  [docs/design/DESIGN.md](docs/design/DESIGN.md). Use token classes (`bg-surface-low`,
  `text-on-surface-variant`, `text-headline-lg`, `gap-md`, ...). Never hard-code a colour.
- **`ui/src/components.css`**: the shared components as classes: `.btn`, `.card`, `.badge`,
  `.pill`, `.alert`, `.input`, `.table`, `.stat`, `.hero`, `.sidebar`, `.cal-*`, the kiosk's
  question cards, and more.
- **Fonts** (Geist, Inter, IBM Plex Sans + Arabic, JetBrains Mono) and **icons** (Material
  Symbols, only the names listed in `ui/icons.txt`) are bundled: nothing loads from the
  internet.

`npm run build -w ui` compiles one stylesheet per server-rendered app into its
`web/static/build/` folder (gitignored). While working on templates, keep
`npm run watch -w ui` running; it rebuilds on every save. The kiosk compiles its CSS through
Vite.

### Rules every screen follows

These are enforced by `npm run check` and CI, so it's faster to know them up front:

1. **No inline scripts, styles or event handlers** (`style="..."`, `onclick="..."`): the
   Content-Security-Policy blocks them. Use a class; for computed sizes use the generated
   classes (e.g. `progress-60`, the calendar's `row-start-N`).
2. **No CDNs or external assets.** The labs are offline.
3. **Right-to-left safe:** logical properties only: `ms-`/`me-`/`ps-`/`pe-`, `start`/`end`,
   `text-start`. Never `ml-`, `pr-`, `left-`, `text-right`.
4. **Tokens only:** no `bg-[#...]`; add a token to `theme.css` instead.
5. **Only real data on screen:** no placeholder numbers or decorative status claims.
6. **Behaviour** follows [docs/UX_SPEC.md](docs/UX_SPEC.md): the next step first, designed
   empty/loading/error states, risky actions folded away, and its checklist (screenshots at
   1440 and 390 px, accessibility scan, no horizontal scroll).

### Server-rendered pages (distributor and proctor screen)

A request goes **route → controller → template**:

```
apps/distributor/src/distributor/web/
  routes_*.py        HTTP routes (auth, subjects, recipes, admin, engine, results): read input, call a controller
  templates/
    base.html        page shell: sidebar (links depend on the role), page head, footer
    _ui.html         macros: icon(), alert(), status_badge(), metric() (stat card), ring()
    _band.html       the page heading macro (breadcrumbs, title, actions)
    _calendar.html   the week calendar (an identical copy lives in the master; a test checks it)
    admin/           the coordinator console pages
  static/js/app.js   small progressive enhancements (pages work without it)

apps/master/src/master/web/
  admin_app.py       proctor screen routes (port 9443 in a lab, 19101 in the demo)
  portal_app.py      the kiosk's JSON API (/api/portal/...)
  templates/         _layout.html (shell), partials/header.html (sidebar), dashboard.html (wave page), ...
```

- **htmx** (vendored, `static/vendor/htmx-2.0.11.min.js`) makes parts of a page live without
  writing JavaScript. Example: the proctor's seat grid refreshes every 5 seconds from
  `/live/...` (`hx-get`, `hx-trigger="every 5s"`), and the stat cards ride along in the same
  response (`hx-swap-oob`).
- Forms are ordinary HTML forms. Every form posts a `csrf_token` hidden field (it's in each
  layout); keep it when you add a form.
- Text the user reads comes from the templates or `messages.py`; never show internal codes.

### The kiosk (`apps/kiosk`)

```
src/
  main.tsx, App.tsx      start-up and the screen state machine (sign in → ready → exam → done)
  ExamScreen.tsx         the exam: question card, matrix, timer, review and submit
  components/            TopBar, Hud, Matrix, QuestionCard, ReviewDialog, SignInForm, StateScreen, ...
  questions/             one component per question type (mcq, trueFalse, wordBank) + registry.ts
  state/answerQueue.ts   autosave: every change is sent at once, kept on the PC until confirmed
  api/                   client.ts (fetch wrapper), types.ts; schema.d.ts is generated
  i18n.tsx               every string in English and Arabic
```

- The API types are **generated from the master's OpenAPI** (`apps/kiosk/openapi.json`). If
  the back end changes the portal API, run `npm run api -w apps/kiosk` and commit the new
  `openapi.json`.
- `npm run dev -w apps/kiosk` starts Vite with hot reload and proxies `/api` to a running
  master (default the demo's lab-101 portal, `http://127.0.0.1:18101`; set `KIOSK_MASTER` to
  change it). The master only answers PCs it knows, so for a full sign-in use the demo's kiosk
  URLs above.
- `npm run build -w apps/kiosk` type-checks, builds into the master
  (`apps/master/src/master/web/kiosk/`, gitignored) and verifies the build has nothing inline.
- Tests: `npm test -w apps/kiosk` (Vitest + Testing Library).

### A typical UI change

1. `uv run python scripts/demo_up.py` in one terminal, `npm run watch -w ui` in another.
2. Edit a template (or a kiosk component), reload the page.
3. Check it at desktop and phone width (1440 and 390 px), in English and Arabic for the kiosk.
4. `scripts/check.sh`, then open a pull request.

## The back end

Each app keeps the same layers, and the direction of calls never reverses:

```
web/ (routes, templates)  →  controllers/ (the rules)  →  models/repositories.py (the only DB access)
                                     ↘ exam_core (pure logic: no web, no database)
```

- **Distributor:** FastAPI + SQLAlchemy 2 (async) on PostgreSQL, migrations with Alembic
  (`apps/distributor/migrations`). Sign-in: a short JWT plus a rotating refresh token in
  HttpOnly cookies. The master-facing sync API (`sync/`) is mutual TLS, and every request is
  signed.
- **Lab master:** one process with two listeners (proctor screen and student portal), SQLite in
  WAL mode, a master clock that a changed system clock can't fool, and automatic backups during
  waves.
- **exam_core:** the question-type registry, grading and marking, the sealed package and
  results formats, encrypted backup archives, the calendar layout, the timer.
- **Settings** are typed (Pydantic) and come from environment variables;
  `apps/*/.env.example` lists every one.

**Adding a question type:** write one module like `exam_core/questions/true_false.py` (its
student-facing model, answer key, answer, grader and template sheet), register it in
`questions/registry.py`, and add the kiosk component in `apps/kiosk/src/questions/`.
Checks at import time fail if a step is missed.

## Tests and quality

| Command | What it runs |
|---|---|
| `scripts/check.sh` | everything below, exactly as CI does |
| `uv run pytest` | 500+ Python tests (distributor tests use PostgreSQL in Docker) |
| `npm run check` | design-system guard rails, kiosk type-check and tests |
| `uv run ruff format . && uv run ruff check .` | Python formatting and lint |
| `uv run python scripts/load_test.py` | 7 labs × 50 students against real masters ([docs/LOAD_TEST.md](docs/LOAD_TEST.md)) |

## Git workflow

- **`main`** is always releasable: every commit on it passed CI.
- Work on a branch from `main`, one feature or fix per branch:
  `feature/<short-name>`, `fix/<short-name>`, `docs/<short-name>`.
- Open a pull request into `main`. It merges when **CI is green** and it has been reviewed.
- Commit messages: a short summary line ("Proctor: fold Recent events"), then *why* in the
  body.
- Never commit secrets, private keys, wave codes, real student data, `.env` files or `notes/`
  (the `.gitignore` covers these; check `git status` anyway).

The history on `main` is one merge per feature, for example `feature/calendar`,
`feature/jwt-auth` and `feature/secure-backups`, so `git log --first-parent main` reads as a
changelog.

## Documentation

| Guide | For |
|---|---|
| [docs/architecture/SDD.md](docs/architecture/SDD.md) · [PDF](docs/architecture/Momtahan-SDD.pdf) | the Software Design Document: context, views, perspectives, decisions (draw.io diagrams) |
| [docs/design/](docs/design/) | the design system and the kiosk mock |
| [docs/UX_SPEC.md](docs/UX_SPEC.md) | how every screen behaves, and its checklist |
| [docs/SECURITY.md](docs/SECURITY.md) | who can do what, sign-in, tokens |
| [docs/BACKUPS.md](docs/BACKUPS.md) | encrypted backups, restore tests, restores |
| [docs/MONITORING.md](docs/MONITORING.md) | Grafana, metrics, logs, alerts |
| [docs/LOAD_TEST.md](docs/LOAD_TEST.md) | capacity: method and results |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | keys, certificates, enrolling labs, simulated students |
| [docs/LOCKDOWN.md](docs/LOCKDOWN.md) · [docs/BREAK_IT.md](docs/BREAK_IT.md) | locking down lab PCs, and the attacks we tried |
| [docs/ROSTER_API.md](docs/ROSTER_API.md) | the student-roster API the exam engine reads |
| `apps/*/README.md` | running, deploying and backing up each app |
