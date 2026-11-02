# Momtahan (ممتحن) · Software Design Document

**Architectural description of the Momtahan lab exam system**, organised by viewpoints and
perspectives after Rozanski & Woods, *Software Systems Architecture* (chapter 13: contents of
an architectural description; part III: the viewpoint catalogue; part IV: perspectives). The
Context view follows the book's context diagram (chapter 8) and its later Context viewpoint.

| | |
|---|---|
| **Version** | 1.0 |
| **Date** | 2026-11-02 |
| **Status** | Draft for review |
| **Owner** | Omar Amir |
| **Replaces** | the MVP brief (kept privately as background) |
| **Diagrams** | `docs/architecture/diagrams/*.drawio`: edit in [draw.io](https://app.diagrams.net); the PNGs here are exports |
| **PDF** | `docs/architecture/Momtahan-SDD.pdf` (rebuild: `uv run --with markdown --with playwright python scripts/build_sdd_pdf.py`) |

**Changes in this version:** first issue; describes the system as built on `main`
(commit after "README for new developers"), including monitoring, encrypted backups and the
calendar.

---

## Contents

1. [Introduction and management summary](#1-introduction-and-management-summary)
2. [Stakeholders](#2-stakeholders)
3. [Scope, requirements and constraints](#3-scope-requirements-and-constraints)
4. [Architectural principles](#4-architectural-principles)
5. [Context view](#5-context-view)
6. [Functional view](#6-functional-view)
7. [Information view](#7-information-view)
8. [Concurrency view](#8-concurrency-view)
9. [Development view](#9-development-view)
10. [Deployment view](#10-deployment-view)
11. [Operational view](#11-operational-view)
12. [Perspectives: quality property summary](#12-perspectives-quality-property-summary)
13. [Interfaces and data contracts](#13-interfaces-and-data-contracts)
14. [Service level objectives](#14-service-level-objectives)
15. [Important scenarios](#15-important-scenarios)
16. [Key decisions and trade-offs](#16-key-decisions-and-trade-offs)
17. [Risks and open issues](#17-risks-and-open-issues)
18. [Appendices](#18-appendices): glossary, requirements map, references

---

## 1. Introduction and management summary

**Purpose of this document.** It explains how Momtahan is built and why, for the people who
build, run, review and fund it. It is the reference for design discussions: a change that
contradicts a principle or a view here should change this document too.

**The problem.** Students sit short exams (about 15 minutes) in computer labs with **no
internet**. A lab has 22 to 50 PCs but up to about 100 students are registered, so they sit the
exam in **waves**. Doctors write the questions. Last year's system was one web application on
the supervisor's PC (Laravel, MySQL under XAMPP): the browser kept the deadline, questions were
shuffled in the browser, answer keys lived on the lab machine, and a crash of that PC was a
crash of the exam. The exams must be hard to cheat, easy to run, graded automatically, and
must not depend on the network while they run.

**The solution in one paragraph.** A central **distributor** keeps the question banks and
answer keys, builds a **sealed package** per lab (questions without keys, encrypted to that
lab's master and signed), and marks the **sealed results** that come back. In each lab a
**lab master** downloads its package days ahead, runs the waves entirely offline, keeps the
only clock that counts, saves every answer as it is given, and seals the results. Students use
a locked-down **kiosk** in the lab's browser. The master always calls out; nothing can
connect into a lab.

**Benefits.** Answer keys never reach a lab; a stolen package is useless without its lab's key
and the wave code; a changed system clock gives nobody extra time; a lost network link doesn't
stop an exam; every answer survives a PC or master crash; marking is automatic and repeatable;
the system works in Arabic and English.

**Main risks** (section 17): the lab master is a single machine per lab (mitigated by frequent
checked copies and a spare PC); lab PCs are only as locked down as the Windows setup makes them;
spreadsheet quality drives question quality.

## 2. Stakeholders

| Stakeholder (book class) | Who | Main concerns |
|---|---|---|
| Acquirer | institute / department management | cost, exam integrity, reputation, running the semester's exams |
| Assessors | exam committee, quality office | fairness, auditability, disputes, data protection |
| Users: doctors | question authors | easy templates, clear error reports, preview, their subjects only |
| Users: exam coordinator | plans and publishes exams | planning many exams, publishing safely, codes and passwords, results |
| Users: proctors | run the waves in the lab | a simple screen, what to do next, recovering a broken PC |
| Users: students | sit the exam | a clear, fair exam; Arabic; answers never lost; correct time |
| System administrators | server admin, lab IT | installation, monitoring, backups, restores, keys, upgrades |
| Developers and maintainers | the development team (two developers) | clear structure, tests, docs, boring technology |
| Suppliers | institute IT (servers, network, roster API) | ports, firewall rules, the roster API contract |
| Testers | developers + a one-PC trial in a real lab | load, failure and "break it" tests |

## 3. Scope, requirements and constraints

### 3.1 Goals

- **G1** Run the semester's exams in every lab from one system, with **automatic marking**.
- **G2** **Integrity:** no student can read answer keys, other papers or extra time; every
  answer and every action is traceable.
- **G3** **Offline exams:** a wave runs with the network down; results travel later.
- **G4** **Simplicity for operators:** each screen leads with the next step.
- **G5** **Production quality** from the first semester (not a prototype).

### 3.2 Non-goals

Showing scores to students; analytics dashboards; essay questions; proctor cameras; a
desktop shell; live replication of a master; a VPN.

### 3.3 Assumptions

- Up to about 100 students per exam per lab, in waves; labs of 22 to 50 PCs; about 15 minutes
  per exam; a few labs running at once.
- Lab PCs run Windows (10/11, edition to be confirmed); a lab has a switched LAN with no route
  to the internet; each master PC has a second network card for its uplink.
- The institute provides a Linux server, a reverse proxy/firewall that can expose one TCP port
  (8443) to the masters, off-site backup storage, and later a roster API.
- A proctor station with a fixed address in each lab; coordinators can hand wave codes to
  proctors just before a wave.

### 3.4 Functional scope

| Area | In scope |
|---|---|
| Question banks | Excel template per question type (multiple choice single/multiple, true/false, word bank), image zip, one error report, preview, approval, permanent IDs with versions |
| Recipes | rules (type × chapter × difficulty × count), check against the bank |
| Exams | create by hand or from a plan spreadsheet; rosters (upload or roster API); waves planned on working PCs; build and seal per lab; publish; re-runs; cancel; archive |
| Labs | add, enrol (fingerprints in person), revoke, remove; PCs reported by masters |
| People | doctors, coordinators, proctors (synced to masters), access removal |
| Lab master | package sync, waves (rolling), sign-in with exam password or proctor check-in, seats and PC approval, per-student timer, autosave, sealing, outbox, backups |
| Kiosk | the three question types with images, countdown, autosave state, review before submit, Arabic/English (RTL/LTR) |
| Results | roster check per wave, automatic marking (per blank for word banks), CSV, per-student "what they saw and answered", retention |
| Operations | monitoring (Grafana), encrypted backups with restore tests, load test, Windows lockdown scripts, calendar of the exam plan |

**Out of scope (designed for later):** flash-drive transport (formats are already independent
of transport), more question types (the registry takes one module each), live replication.

### 3.5 Quality requirements

| ID | Requirement |
|---|---|
| QR-S1 | Answer keys never leave the distributor; packages hold no correct answers. |
| QR-S2 | A package opens only on its lab's master and only with that wave's code (≥ 80 bits). |
| QR-S3 | Every request between master and distributor is mutually authenticated and signed; nothing can connect into a lab. |
| QR-S4 | Results are encrypted to the distributor and signed by the master; the master keeps them until a signed receipt. |
| QR-S5 | Every session can be ended at once (sign-out, access removal); sensitive coordinator actions re-check the password. |
| QR-S6 | Backups are encrypted to offline keys and signed; restores verify before decrypting. |
| QR-A1 | A wave never depends on the network; a master crash loses no saved answer; a PC failure costs the student no time. |
| QR-A2 | A lost master disk loses at most the answers of the last 5 minutes; the distributor loses at most one day of non-result data. |
| QR-P1 | Answer saves at p95 < 250 ms at a full lab's pace (measured: 22 ms). |
| QR-P2 | 50 students signing in at once are all in within a few seconds. |
| QR-U1 | Arabic and English throughout; right-to-left layouts; WCAG AA contrast; works at 390 px. |
| QR-E1 | A new question type is one core module plus one kiosk component; every file format is versioned. |
| QR-R1 | Student data stays in the institute; retention period set by the coordinator; exports audited. |

### 3.6 Constraints

Python 3.13 + FastAPI, PostgreSQL (distributor), SQLite (master), React + TypeScript (kiosk),
server-rendered Jinja2 + htmx pages; libsodium (PyNaCl) and `cryptography` only, no custom
crypto; no CDNs, external fonts or telemetry; a team of two; the first real run this semester.

## 4. Architectural principles

| # | Principle | Rationale | Implications |
|---|---|---|---|
| P1 | **Offline first** | Labs have no internet; the link can fail on exam day. | Packages are pulled days ahead; waves run from local data; results wait in an outbox. |
| P2 | **The master always calls out** | A lab must accept no inbound connection. | Sync is a pull/push worker on the master; the distributor exposes one mTLS API. |
| P3 | **Keys stay home** | Whoever holds answer keys can cheat. | Packages carry questions only; marking runs only on the distributor. |
| P4 | **Defence in depth** | TLS alone is one failure from exposure. | Packages and results are sealed and signed even inside mutual TLS. |
| P5 | **One clock** | Browser and PC clocks can be changed. | The master's monotonic clock sets every deadline; the kiosk only shows it. |
| P6 | **Every write is safe to repeat** | Networks retry; people double-click; processes restart. | Sequence numbers, unique IDs, single-use nonces, idempotent receipts. |
| P7 | **One source of truth** | Two copies drift. | `exam_core` holds formats, grading and crypto for both apps; marks are computed, not stored. |
| P8 | **Boring, small-team technology** | Two developers must run it for years. | No message brokers, no microservices, no Kubernetes; plain processes and two databases. |
| P9 | **Only real data on screen** | Operators act on what screens say. | No placeholder numbers or decorative status claims; designed empty and error states. |
| P10 | **Versioned formats** | Files outlive code. | Every file format has a `format_version`; readers refuse what they don't know. |

---

## 5. Context view

![Context view](diagrams/01-context.png)

*Source: [diagrams/01-context.drawio](diagrams/01-context.drawio)*

**What it shows.** The system's boundary (the distributor server and one lab master with its
PCs), the people and systems around it, and every interaction, with its protocol. One line
crosses between networks: the master's outbound, mutually authenticated sync. Everything else
on the lab side stays on the lab LAN; hand-overs that are deliberately *not* networked (wave
codes, password slips, certificates, the restore key) are shown dashed.

### 5.1 External entities

| Entity | Kind | Interaction | Direction |
|---|---|---|---|
| Doctor | person | uploads questions, approves recipes, reads results (HTTPS, institute network) | in |
| Exam coordinator | person | plans, builds, publishes; gets wave codes and password slips; results | in |
| Proctor | person | runs waves on the lab master's proctor screen | in (lab) |
| Student | person | signs in at a lab PC, takes the exam | in (lab) |
| Server admin, Lab IT | people | CLIs, monitoring, backups, lockdown scripts | in |
| Student Information System | system | roster API: students of a course (HTTPS, bearer token) | out (read only) |
| Private CA | offline machine | issues TLS certificates and the CRL | offline media |
| Off-site backup storage | system | receives encrypted archives nightly | out |
| Restore key | offline media | needed only to restore or test a backup | offline |
| Alert e-mail (SMTP) | system | receives alerts (to be configured) | out |

### 5.2 Scope decisions shown here

- The lab master and kiosk are **inside** the system; the Windows PCs, switch and lockdown
  scripts are inside the lab boundary but configured, not built, by us.
- The roster API is **external**: we read it and never write to it; its contract is ours
  (`docs/ROSTER_API.md`) and the simulated source is labelled on every screen.
- Monitoring runs on the distributor server; labs are observed through what their masters
  report on each sync, never by connecting in.

## 6. Functional view

![Functional view](diagrams/02-functional.png)

*Source: [diagrams/02-functional.drawio](diagrams/02-functional.drawio)*

**View principles.** Each app has three layers: `web/` (HTTP in, HTML/JSON out), `controllers/`
(all rules; no web framework imports), and `models/repositories.py` (the only database access).
Shared logic lives in `exam_core`. The kiosk talks only to the portal API.

### 6.1 Components

| Component | Responsibility | Main interfaces |
|---|---|---|
| distributor-web | doctors' pages and coordinator console (Jinja2 + htmx) | HTTPS; JWT access cookie + rotating refresh cookie |
| AuthController | sign-in (Argon2id), lockout, sessions, roles, password re-check | used by every route |
| BankController | template generation, upload parsing, one error report, versions, approval | `/subjects/...` |
| RecipeController | recipe rules and the bank-coverage check | `/subjects/{code}/recipes/...` |
| ExamController / labs | rosters, waves, building and sealing packages, publishing, wave codes, passwords | `/admin/exams/...`, CLI |
| Engine + roster source | plan spreadsheet → exams; roster API client; wave planning on working PCs | `/admin/engine` |
| ResultsController / marks | open and verify results, receipts, roster check, marking, CSV, dispute view | `/results/...` |
| Lifecycle, Retention, Admin, Ops | archive/cancel/re-run, results removal, overview/calendar, metrics snapshot | console, metrics |
| distributor-sync | the master API: authenticate (mTLS identity + Ed25519 signature + nonce + rate), serve packages and proctors, receive results | 5 endpoints (section 13) |
| lab-master: proctor screen | waves, schedule, calendar, Lab PCs, link & backup; live seats | HTTPS :9443, proctor JWT + CSRF |
| lab-master: portal | the student API | HTTPS :8443, student JWT bound to one browser |
| PackageImporter | verify and store sealed packages | sync worker |
| ExamService | open (wave code), check-in, papers, answers, submit, timeouts, seal | portal, proctor screen |
| SeatAccess, PcService, ProctorService | browser binding, PC approval, proctor accounts | |
| SyncWorker | pull packages and proctors, push results, keep receipts | outbound mTLS |
| ClockKeeper, AutoBackup | clock floor, jump log, timeouts; checked copies, archives, restore | ticker |
| Kiosk | sign-in, ready screen, exam screen, autosave queue, review, Arabic/English | `/api/portal/*` |
| exam_core | question registry and grading; spreadsheets and images; recipe draw; package, wave code, results, marking; timer; tokens; sync auth; archives; calendar | imported by both apps |

### 6.2 Perspective improvements

- **Security:** answer keys are separate rows that never enter a package; sensitive console
  actions need a fresh password; every results upload is checked against what was issued to
  that lab and exam.
- **Evolution:** question types are a registry (one module each: model, key, grader, template
  sheet) plus one kiosk component.
- **Usability:** every page leads with the next step (`docs/UX_SPEC.md`).

## 7. Information view

![Information view](diagrams/03-information.png)

*Source: [diagrams/03-information.drawio](diagrams/03-information.drawio)*

**View principles.** One owner per piece of data; answer keys only on the distributor; answers
stored as option/word IDs, never letters or positions; marks computed from stored results, not
saved; history is retired or archived, never deleted while marks depend on it.

### 7.1 Data ownership and protection

| Data | Owner (store) | Protection | Retention |
|---|---|---|---|
| Questions + answer keys (versioned) | distributor (PostgreSQL) | doctors see their subjects only; versions immutable once packaged | while used; retired, never silently changed |
| Packages | distributor → master | XChaCha20-Poly1305; data key sealed to the lab's X25519 key and under the wave code (Argon2id); Ed25519 signature | until superseded/expired |
| Wave codes | distributor | shown to the coordinator only (logged) | with the exam |
| Exam passwords | distributor | generated: readable for re-download (audited); provided: hash only; masters get Argon2id hashes inside packages | with the exam |
| Papers + answers | master (SQLite) | lab LAN only; student JWT bound to one browser | until results acknowledged + local copies |
| Sealed results + receipts | master outbox → distributor | encrypted to the distributor, signed by the master; receipt signed by the distributor | per the coordinator's retention period |
| Audit log, events | distributor / master | append-only by design; actor recorded | with the system |
| Backups | distributor / master | archives encrypted to offline restore keys and signed; local master copies 0600 on a second disk | 30 days on the server, longer off-site |

### 7.2 State models

Exam: draft → built → published → archived (or cancelled before any results). Wave: scheduled →
open (code entered) → closing (no new starts) → sealed → exported → acknowledged. Student
session: checked in → started → submitted, or locked by timeout at deadline + 5 s grace.
Deadline = min(start + duration, wave cutoff).

### 7.3 Data policy

Student data stays on institute machines; the CSV export and every results view are
access-checked and the export is audited; results are removed only after the coordinator's
retention period (and only for archived exams); backups must not outlive that period.

## 8. Concurrency view

![Concurrency view](diagrams/04-concurrency.png)

*Source: [diagrams/04-concurrency.drawio](diagrams/04-concurrency.drawio)*

**View principles.** One event loop per process; CPU work in threads with explicit limits; a
single SQLite writer; no shared memory between processes; nothing waits for the network during
a wave.

| Process | Concurrency inside | Coordination |
|---|---|---|
| distributor-web | async handlers; retention loop (60 min); ops refresh (30 s); metrics server; thread pool for Argon2id, Excel, sealing, marking; roster calls ≤ 4 | PostgreSQL transactions, `FOR UPDATE` on changed rows, unique keys; advisory lock for purges |
| distributor-sync | async handlers; metrics server | nonce claimed in the same transaction as the request; results idempotent by ID |
| lab-master | portal, admin and metrics servers; ticker (2 s); sync worker (5 min / "Sync now"; paused during waves); metrics loop (10 s); password checks ≤ 4 threads | one SQLite writer (`BEGIN IMMEDIATE`), WAL readers; process lock on the data folder |
| kiosk (per PC) | UI thread; answer queue with retry/backoff; time and status polling | per-student sequence numbers: newest wins, older writes ignored |

## 9. Development view

![Development view](diagrams/05-development.png)

*Source: [diagrams/05-development.drawio](diagrams/05-development.drawio)*

- **Codeline:** one repository with a `uv` workspace (`exam_core`, `distributor`, `master`,
  `tools`) and npm workspaces (`ui`, `apps/kiosk`). Lockfiles are committed; `uv sync --locked`
  and `npm ci` reproduce them.
- **Standards:** Ruff (format + lint), typed settings (fail at startup), enums for fixed sets,
  tests first for crypto, grading, timer and package checks; no secrets or real student data in
  the repo, logs or fixtures (generated at test time).
- **Front end:** one design system (`ui/`: Tailwind 4 tokens, components, self-hosted fonts and
  icons) compiled per app; guard rails check for inline styles/scripts, CDNs, physical
  (non-RTL) classes and off-token colours. The kiosk's API types are generated from the
  master's OpenAPI.
- **Path to `main`:** branch → `scripts/check.sh` → pull request → GitHub Actions (the same
  check, PostgreSQL 16 and real `pg_dump`/`pg_restore` in Docker) → review → one merge commit
  per feature.

## 10. Deployment view

![Deployment view](diagrams/06-deployment.png)

*Source: [diagrams/06-deployment.drawio](diagrams/06-deployment.drawio)*

### 10.1 Nodes

| Node | Platform | Runs |
|---|---|---|
| Distributor server | Linux (Ubuntu LTS), 4 vCPU, 8 GB, 100 GB SSD | distributor-web, distributor-sync (systemd), PostgreSQL 16, monitoring stack (Docker, host network) |
| Institute reverse proxy / firewall | institute infrastructure | HTTPS 443 → distributor-web (institute networks only); 8443 → distributor-sync |
| Backup host | off-site | receives archives; runs the weekly restore test |
| Offline admin PC | never online | private CA |
| Lab master PC (per lab) | Linux, 2 cores, 4 GB, SSD + second disk, 2 NICs | lab-master (systemd) |
| Proctor station (per lab) | Windows, browser | proctor screen |
| Student PCs | Windows 10/11, `exam` account, Edge kiosk | the kiosk |

### 10.2 Connections

| Source | Destination | Protocol | Port | Authentication | Exposure |
|---|---|---|---|---|---|
| Doctor / coordinator browser | reverse proxy → distributor-web | HTTPS (TLS 1.2+) | 443 → 8000 | password (Argon2id) → JWT access + rotating refresh cookies; CSRF token | institute networks only |
| Lab master (NIC 1) | reverse proxy → distributor-sync | HTTPS, mutual TLS | 8443 | client certificate from our CA (CRL checked) + Ed25519-signed request + single-use nonce | internet-facing, rate-limited per lab |
| distributor-web | Student Information System | HTTPS | 443 | bearer token | outbound only |
| distributor-web / -sync | PostgreSQL | PostgreSQL wire | 5432 | password (env) | 127.0.0.1 |
| Prometheus | distributor-web / -sync metrics | HTTP | 9101 / 9102 | bearer token (32+ chars) | 127.0.0.1 |
| Alloy | Loki | HTTP | 3100 | none (loopback) | 127.0.0.1 |
| IT browser | Grafana | HTTPS via SSH tunnel or reverse proxy | 3000 | Grafana account | 127.0.0.1 |
| Distributor server | backup host | SSH (rsync) | 22 | SSH key | outbound only |
| Proctor station | lab master (NIC 2) | HTTPS | 9443 | proctor password → JWT cookie + CSRF; source address allow-list | lab LAN |
| Student PC | lab master (NIC 2) | HTTPS | 8443 | approved PC address + student ID/exam password → browser-bound JWT | lab LAN |

### 10.3 Capacity planning

From `docs/LOAD_TEST.md` (one laptop running 7 masters and 350 simulated students): at a
real exam's pace answer saves take 13 ms median / 22 ms p95 and sign-in 110 ms p95; a master
uses about half a CPU core at four times that pace; one master's ceiling is about 59 answer
saves per second (twelve times a lab's expected 5/s). A 2-core master has ample headroom for a
50-seat lab. The distributor is off the exam's path; size it for uploads, building (one
Argon2id per wave code) and marking.

## 11. Operational view

![Operational view](diagrams/07-operational.png)

*Source: [diagrams/07-operational.drawio](diagrams/07-operational.drawio)*

| Concern | How | Where |
|---|---|---|
| Installation | CA once; distributor keys and TLS; each master generates its own keys; enrolment by reading fingerprints in person; lockdown scripts per PC | `docs/OPERATIONS.md`, `docs/LOCKDOWN.md` |
| Configuration | typed settings from environment files (`apps/*/.env.example`); institution policy (retention) in the console, audited | |
| Monitoring | Prometheus + Loki + Alloy + Grafana; 15 alert rules each with an action; proctor screen per lab | `docs/MONITORING.md` |
| Backups | nightly encrypted archive, off-site copy, weekly restore test (monitored); masters: checked copy every 5 min during waves | `docs/BACKUPS.md` |
| Upgrades | distributor: stop, back up, pull, sync, migrate (Alembic), build, start; masters between exam days | |
| Incidents | master crash → restart; disk lost → spare + newest copy; link down → outbox waits; stolen master → revoke certificate and enrolment | `docs/BACKUPS.md`, `docs/OPERATIONS.md` |
| Support | server admin (distributor, monitoring, backups); lab IT (masters, PCs); coordinator (exams); proctors (waves) | |

## 12. Perspectives: quality property summary

### 12.1 Security

| Threat | Tactic |
|---|---|
| A student reads answer keys | keys never leave the distributor (P3) |
| A stolen package is opened | sealed to one master's key **and** the wave code (≥ 80 bits, Argon2id) |
| A forged or altered package/results | Ed25519 signatures checked against keys pinned at enrolment; issuance checked on receipt |
| Someone connects into a lab | no listener faces outside; two NICs, no forwarding; PC firewall allows only the master |
| A stolen session or token | JWT names a server session; HttpOnly + SameSite=Strict cookies; access 15 min; refresh rotation with reuse detection; student token bound to one browser |
| Password guessing | Argon2id; lockout per account and address; same counter for the re-check prompt |
| Replay on the sync API | single-use nonces, clock window, rate limit |
| A stolen backup | encrypted to offline restore keys; signed; verify before decrypt |
| Malicious spreadsheets/images | `.xlsx` only (no macros), read-only parsing, zip limits and path checks, PNG/JPEG/WebP only |
| Students' PCs | locked `exam` account, Edge kiosk, USB storage off, wiped between waves (`docs/LOCKDOWN.md`; attacks tried in `docs/BREAK_IT.md`) |

### 12.2 Performance and scalability

Measured, not assumed (section 10.3). The bottlenecks are deliberate: the single SQLite writer
(about 59 saves/s per master) and password checks (4 at once). Labs scale out by adding
masters; the distributor's load is per exam, not per student action.

### 12.3 Availability and resilience

| Failure | Effect | Recovery |
|---|---|---|
| Network link down | none during a wave | results wait in the outbox |
| Master process crash | kiosks show "Connection lost" and keep unsaved answers | restart; proctor re-enters the code; no saved answer lost |
| Master disk lost | the wave stops | spare PC + newest checked copy (≤ 5 min of answers lost; unconfirmed ones resent by PCs) |
| A student PC fails | that student pauses | proctor moves them to a free seat; remaining time kept |
| Distributor down | no publishing or marking | masters keep running; restore from the nightly archive; masters resend results |
| Clock changed on the master | none | the master clock never runs behind its saved floor |

Targets: RPO 5 minutes for answers during a wave, 24 hours for distributor data (results are
re-sent by masters); RTO estimated at about 15 minutes for a master with a prepared spare (to confirm in the restore drill).

### 12.4 Evolution

Question-type registry; formats independent of transport (flash drives later); versioned
formats; API types generated for the kiosk; one design system for every screen.

### 12.5 Other perspectives

- **Internationalisation:** every string in English and Arabic; right-to-left layouts; names
  isolated in mixed text.
- **Accessibility:** WCAG AA contrast, keyboard paths, accessibility scans in the UX checklist.
- **Usability:** the next step first; designed empty, loading and error states.
- **Regulation:** student data stays in the institute; audited exports; retention policy.

## 13. Interfaces and data contracts

### 13.1 Master API (distributor-sync, `/api/v1/sync`)

| Method | Endpoint | Description |
|---|---|---|
| GET | `/packages` | published packages for the calling lab (ID, exam, SHA-256, size, validity) |
| GET | `/packages/{package_id}` | the sealed package bytes (404 for another lab's) |
| POST | `/results` | a sealed results file; returns a signed receipt (same receipt on retry) |
| GET | `/proctors` | the lab's proctor accounts (usernames, names, Argon2id hashes; format_version 1) |
| POST | `/lab-status` | the master's PC counts (in use, out of service, pending) |

Every request carries a TLS client certificate and a signed header (lab ID, method, path, body
hash, time, nonce).

### 13.2 Student portal (lab master, `/api/portal`)

| Method | Endpoint | Description |
|---|---|---|
| GET | `/status` | this PC's state: `idle`, `checked_in`, `started`, `submitted`, `locked_by_timeout`, `sign_in_again` |
| POST | `/sign-in` | student ID + exam password; binds the session to this browser |
| POST | `/start` | starts the student's timer |
| GET | `/exam` | the student's paper and saved answers |
| PUT | `/answers/{question_id}` | one answer with its sequence number (newest wins) |
| GET | `/time` | remaining time from the master clock |
| POST | `/submit` | submit (idempotent) |
| GET | `/images/{digest}` | a question image from the package |

### 13.3 Roster API (external, our contract)

`GET {base}/courses/{course_code}/students?page=&term=` with a bearer token; paged JSON of
student IDs and names (optional password). Details: `docs/ROSTER_API.md`.

### 13.4 File formats

| Format | Version | Content |
|---|---|---|
| Sealed package | `format_version` 1 | header (lab, exam, validity) + encrypted pool, roster (hashes), recipe; Ed25519 signature |
| Sealed results | 1 | answers, papers, counts per wave; encrypted to the distributor; signed by the master |
| Receipt | 1 | results ID + hash, signed by the distributor |
| Key bundles | 1 | public and private (0600) bundles; fingerprints for enrolment |
| Backup archive (`.mbk`) | 1 | header, chunked XChaCha20-Poly1305 stream, trailer, Ed25519 signature |
| Restore key | 1 | public file; private file locked with Argon2id + SecretBox |

## 14. Service level objectives

| SLO | Target | Measured / how |
|---|---|---|
| Answer save latency | p50 < 100 ms, p95 < 250 ms at a full lab | 13 ms / 22 ms (load test) |
| Sign-in latency | p95 < 2 s with 50 students at once | 110 ms realistic, 1.8 s worst case |
| Exam availability | 100% of scheduled waves run | no network dependency during a wave |
| Results delivery | every sealed wave acknowledged within 1 h of the link being up | ResultsOverdue alert |
| Distributor availability | 99% during office hours (not on the exam's path) | DistributorDown alert |
| Backups | archive < 26 h old; restore test < 8 days old and passing | BackupMissing, RestoreTestFailed, RestoreTestOverdue |

## 15. Important scenarios

![Exam day scenario](diagrams/08-examday.png)

*Source: [diagrams/08-examday.drawio](diagrams/08-examday.drawio)*

| Scenario | Initial state · stimulus | Required behaviour | Verified by |
|---|---|---|---|
| Exam day | published package · proctor opens a wave | students sign in, answer, submit; results sealed and acknowledged; marks | `tests/integration/test_simulation.py`, the walkthrough video |
| Master crash mid-wave | students writing · process killed | restart, code re-entered, no saved answer lost, deadlines unchanged | integration test (crash + restart) |
| Clock set back | master restarts with the clock 10 min behind | no extra time | `tests/master/test_portal_and_timer.py` |
| Link down at exam time | no network | wave runs; results upload later | simulation (link outage) |
| Stolen package | attacker has the file | cannot open it without the master's key and the wave code | package tests, `docs/BREAK_IT.md` |
| Full lab load | 50 students at once | p95 save < 250 ms | `scripts/load_test.py` |
| Distributor restored from backup | results after the archive missing | masters resend; nothing stored twice | `lab-master-admin results resend`, tests |

## 16. Key decisions and trade-offs

| Decision | Chosen | Over | Because / cost |
|---|---|---|---|
| Lab architecture | one master per lab, offline | central server reached by every PC | exams survive network loss; cost: one machine per lab to run |
| Transport | master pulls over mutual TLS, plus sealed and signed files | VPN; push from the distributor | no inbound path to a lab; formats work on flash drives later |
| Master database | SQLite (WAL, one writer) | PostgreSQL per lab | nothing to administer; measured ceiling far above need |
| Marks | computed from results on demand | a marks table | one source of truth; cost: some CPU per view |
| Sessions | JWT naming a server session (cookies) | stateless JWT; bearer tokens | instant revocation; HttpOnly cookies |
| Master ↔ distributor auth | mTLS + signed single-use requests | JWT | bound to the lab's certificate and key, not copyable |
| Waves | rolling (next opens once the current is closed) | strictly sequential | shorter exam days; PCs shared safely |
| Front end | server-rendered Jinja2 + htmx; React only for the kiosk | an SPA everywhere | small JavaScript surface, strict CSP |
| Monitoring | Prometheus + Grafana on the distributor; labs through sync | scraping labs | labs stay closed |
| Backups | encrypted to offline restore keys, CLI-only restore | plain dumps on an encrypted disk | backups leave the server; a compromised server can't read old ones |
| Event streaming (Kafka, CDC, Flink) | not used | | the load is small and labs are offline; batch sync already gives ordering and idempotency |

The full log is kept with the project's private notes; this table records the ones that shape
the architecture.

## 17. Risks and open issues

| Risk / issue | Mitigation / next step |
|---|---|
| The master is a single machine per lab | checked copies every 5 min, spare PC, restore drill before the first exam |
| Windows edition of lab PCs unknown | scripts use Pro features; one-PC trial in a real lab before use |
| Safe Exam Browser as a replacement for the Edge kiosk | test plan in `docs/LOCKDOWN.md`; decision after the trial |
| Roster API not yet provided | simulated source (labelled) and manual roster upload until then |
| Alert e-mail not configured | SMTP settings needed from institute IT |
| Proposals awaiting the owner | end one student's exam early; log focus loss for the proctor; one-page Arabic proctor guide |
| Question quality | one error report, preview, approval, filled example rows in every template |

## 18. Appendices

### 18.1 Glossary

| Term | Meaning |
|---|---|
| Distributor | the central server: banks, packages, results, marking |
| Lab master | the per-lab server that runs the exam offline |
| Kiosk | the student's exam screen in a locked browser |
| Wave | one batch of students sitting the same exam in a lab |
| Wave code | the 16-character code that unlocks a wave's questions |
| Package | the sealed file of one exam for one lab |
| Pool | the questions in a package, larger than one paper |
| Paper | one student's drawn and shuffled questions |
| Outbox | sealed results on the master waiting for a receipt |
| Receipt | the distributor's signed confirmation that it stored a results file |
| Enrolment | registering a master's public keys after checking fingerprints in person |
| Restore key | the offline key that opens backup archives |

### 18.2 Requirements to architecture

| Requirement | Where it is met |
|---|---|
| QR-S1 keys stay home | Information view 7.1; principle P3 |
| QR-S2 package sealing | `exam_core.package`, `wavecode`; Information view |
| QR-S3 transport | Context view; Deployment 10.2; distributor-sync |
| QR-S4 results | `exam_core.results`; outbox (Concurrency view) |
| QR-S5 sessions | Security 12.1; `docs/SECURITY.md` |
| QR-S6 backups | Operational view; `docs/BACKUPS.md` |
| QR-A1/A2 availability | Availability 12.3; scenarios |
| QR-P1/P2 performance | Deployment 10.3; `docs/LOAD_TEST.md` |
| QR-U1 usability, Arabic | `docs/UX_SPEC.md`, `docs/design/` |
| QR-E1 evolution | Functional view (registry); file formats 13.4 |
| QR-R1 data | Information view 7.3 |

### 18.3 References

- N. Rozanski, E. Woods, *Software Systems Architecture: Working with Stakeholders Using
  Viewpoints and Perspectives*, Addison-Wesley (chapters 8, 9, 13, 15–28).
- S. Amin, *AI Architecture Design Course*: SDD structure and diagram detail
  (github.com/samehamin/ai-architecture-design-course).
- Project guides: `README.md`, `docs/SECURITY.md`, `docs/BACKUPS.md`, `docs/MONITORING.md`,
  `docs/LOAD_TEST.md`, `docs/OPERATIONS.md`, `docs/LOCKDOWN.md`, `docs/BREAK_IT.md`,
  `docs/UX_SPEC.md`, `docs/ROSTER_API.md`, `docs/design/`.
