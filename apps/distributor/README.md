# Distributor

The central server. Doctors manage question banks and recipes on its web pages. The exam
coordinator uses the `distributor-admin` CLI to manage accounts, subjects, labs, exams, rosters,
builds, publishing and wave codes. Lab masters pull sealed packages from its separate,
mutual-TLS-only sync API.

| Process | Listens on | Who reaches it |
|---|---|---|
| `distributor-web` | `DISTRIBUTOR_WEB_HOST:PORT` (default 127.0.0.1:8000) | Doctors, on the institute network only (`WEB_ALLOWED_NETWORKS`) |
| `distributor-sync` | `DISTRIBUTOR_SYNC_HOST:PORT` (default 0.0.0.0:8443) | Lab masters only: TLS client certificate from our CA, plus a request signed with the lab's enrolled key |

Both use the same PostgreSQL database. Run each as its own process.

## Configure

Copy `.env.example` to `.env` (never committed) and fill it in. Every setting is listed there,
and a test checks that the list stays complete.

## Run (development)

```bash
docker compose -f docker/compose.test.yml up -d --wait        # throwaway PostgreSQL on :55432
export DISTRIBUTOR_DATABASE_URL=postgresql+asyncpg://exam:exam-test-only@127.0.0.1:55432/exam_test
export DISTRIBUTOR_SESSION_COOKIE_SECURE=false                 # plain http on localhost only
(cd apps/distributor && uv run alembic upgrade head)

uv run distributor-admin create-user --username dr.amal --name "Dr Amal"   # prompts for a password
uv run distributor-admin create-subject --code CS101 --title "Introduction to Programming" --chapters 1,2,3,4
uv run distributor-admin assign-subject --code CS101 --username dr.amal
uv run distributor-web                                         # http://127.0.0.1:8000
```

## The doctor's flow (web)

1. Sign in, then open a subject.
2. Tick the question types and download the template.
3. Fill it in offline and upload it, with an optional zip of pictures.
4. Read the report: every problem as sheet / row / column. Download the rows to fix, if any.
5. Check the preview, which shows questions as students will see them (the answer key line is shown only to the doctor).
6. Approve. The valid rows join the bank. An edited exported bank creates new versions only for rows that changed.
7. Make a recipe, check it against the bank (thin-bank warnings), and approve it.

## Results (web: **Results** in the top bar)

Doctors see the exams of their own subjects; the coordinator sees every exam (also from the
admin console). For each exam:

- **Roster check:** every lab and wave against the roster sent with its package. A wave with no
  results is "not received yet", then "missing" once the exam window has closed. Students missing
  from a results file, students not on the roster, and desk additions are listed.
- **Marks:** computed on each view from the stored results and the exact question versions the
  students saw (versions never change, so marks are reproducible). Grading uses option and word IDs,
  so the shuffled order can't change a mark; word-bank questions score per blank unless set to
  all-or-nothing. Absent and never-started students have no score.
- **Dispute view** (click a student): each question in the order they saw it, options and words in
  their shuffled order, their answer, the key and the mark.
- **CSV:** UTF-8 with a BOM for Excel; cells that a spreadsheet would run as formulas are
  neutralised; every export is audited.

## Removing things (what the database allows)

- `package_questions` links every package to the exact question versions in its pool, with a
  RESTRICT foreign key: a version that went into a package can't be deleted, only **retired**
  (no current version; hidden from the bank, recipe checks and new packages). Questions never used
  can be deleted (every version).
- `results_files.package_id` is a RESTRICT foreign key: an exam with results can't be deleted.
- Exams: **delete** only if never published (`exams.published_at` is set on first publish and
  never cleared); **cancel** a published exam with no results (its packages stop being listed;
  results that still arrive are accepted); **archive** a published exam (hidden, read-only).
  Rosters, builds and publishing are frozen once an exam is cancelled, archived or has results.

## Results retention (Admin console → Settings)

The coordinator sets how long results are kept after an exam's window ends (stored in
`system_settings`; empty = forever, the default). Only **archived** exams past the period can be
purged: by hand from the exam page (password, ticked box, exam ID typed), or automatically if the
coordinator turns that on (off by default). distributor-web checks every
`DISTRIBUTOR_RETENTION_CHECK_MINUTES` under a Postgres advisory lock, so several processes never
purge at once. A purge deletes the exam, rosters, waves, wave codes, packages and results; one
audit line keeps the exam ID, title, counts and actor (no student data). **Backups:** keep them no
longer than the retention period, or the data outlives it there.

## Labs and people

Everything is on the web console; nobody edits files. **Labs** (*Admin console → Labs*): add a
lab (ID, name, location, planned seats), enroll its master, and see the working PCs its master
reports. **Remove lab** (password re-check): a lab never used in an exam is deleted; a lab with
past exams is kept for their results, offered for no new exam, and its master can no longer sync
(*Restore* brings it back; enroll the master again). Refused while an exam still in use includes
the lab. **People:** add doctors and coordinators; *Remove access* signs a person out and takes
them off their subjects, keeping their history.

## Exam engine (Admin console → Exam engine)

Create many exams from one spreadsheet. Download the plan template, fill one row per exam
(exam ID, subject, recipe, title, date, first wave start, duration, labs; optional wave gap,
course code and term), and upload it. The engine checks every row first and creates nothing
until you press **Create and build**:

- students come from the **roster source** for the row's course (`DISTRIBUTOR_ROSTER_SOURCE`:
  `http` = the institute's roster API, contract in [docs/ROSTER_API.md](../../docs/ROSTER_API.md);
  `simulated` = synthetic `SIM-` students for trying it; `none` = upload rosters by hand);
- they are split over the row's labs by **working PCs**, in as few waves as possible, each lab's
  waves even; wave *n* starts at `first_wave_start + (n-1) × wave_gap` (local time);
- a row has a problem (nothing is created) if its subject, recipe or labs are unknown, a lab's
  master isn't enrolled, the roster source fails, or a lab is already booked for another timed
  exam then; students in two overlapping exams are a warning;
- each exam gets its rosters, wave times, passwords and built packages; **it is not published**.
  Review each exam and publish it from its page.

Running the same plan again skips exams that exist, so a failure part-way is fixed by running
again. A failed build leaves that exam as a draft (the report says so). **Download the schedule**
gives who sits where and when (a Waves and a Students sheet; no passwords or codes). The plan
file holds exam definitions only; it is kept with its check and run reports (audited).

## Student exam passwords

Students sign in at any lab PC with their student ID and an exam password. A roster's optional
`password` column (or, later, the roster source) gives a student's password: it is used as it is,
hashed, and never stored readable. Everyone else gets a generated one per exam (`ABCD-EFGH`, no
look-alike characters, case and dashes don't matter). Importing a roster again keeps passwords
already generated. Packages carry only Argon2id hashes. The coordinator downloads the list for
handing out from the exam page (*Download passwords*: password re-check, audited); provided
passwords aren't in it.

## Password re-check (web console)

Showing wave codes, downloading student passwords, publishing, enrolling, revoking or removing a lab,
resetting a password, turning an account on or off and changing subject owners require the
coordinator to have re-entered their password within `DISTRIBUTOR_PASSWORD_CONFIRM_MINUTES` (default 5). Failures share the sign-in
lockout; reaching the limit ends the session. Confirmations and failures are audited. The CLI is
not affected (it runs on the server, by someone with shell access).

## The coordinator's flow (CLI)

```bash
distributor-admin add-lab --id lab-2305 --name "Lab 2305" --seats 48
distributor-admin enroll-lab --bundle public.json --signing-fingerprint ... --encryption-fingerprint ...
distributor-admin create-exam --id cs101-mid --subject CS101 --recipe Midterm --title "CS101 Midterm" \
    --minutes 15 --from 2026-11-01T08:00+02:00 --until 2026-11-01T16:00+02:00 --labs lab-2305,lab-2306
distributor-admin import-roster --exam cs101-mid --lab lab-2305 --file roster.xlsx   # student_id, name, wave
distributor-admin build-packages --exam cs101-mid     # one sealed package per lab, different pools
distributor-admin publish --exam cs101-mid            # masters pick them up on their next sync
distributor-admin wave-codes --exam cs101-mid         # logged; give each proctor only their code
```

If a roster has no `wave` column, students are put into waves by student ID, filling the lab's seats.
Importing a roster again keeps the wave codes already handed out.

## The sync API (for lab masters)

- `GET /api/v1/sync/packages`: this lab's published, unexpired packages.
- `GET /api/v1/sync/packages/{package_id}`: the sealed file. Another lab's package returns 404.
- `POST /api/v1/sync/results`: a wave's sealed results, answered with a signed receipt. A retry
  of the same file gets the same receipt; a different file for a wave already received, or results
  for a package or wave never issued to that lab, are refused.

Every request needs a valid client certificate and an `X-Lab-Signature` header. Nonces are
single-use and requests are rate-limited per lab. **The CRL is read at startup:** after revoking
a certificate, copy the new `crl.pem` and restart `distributor-sync`.

## Backup and restore

`distributor-admin backup` runs `pg_dump` (custom format) to `DISTRIBUTOR_BACKUP_DIR` (or `--out`):
mode 0600 in a 0700 folder, written as `.partial` and renamed only when pg_dump succeeds, and dumps
older than `DISTRIBUTOR_BACKUP_KEEP_DAYS` (default 30) are deleted. The database password reaches
pg_dump through its environment, never its command line. Needs the PostgreSQL client tools of the
server's major version (`--pg-dump /path/to/pg_dump` if not on PATH).

Run it nightly from the server's scheduler, for example cron on Linux:

```cron
15 2 * * *  cd /srv/exam-distributor && uv run distributor-admin backup >> /var/log/exam-backup.log 2>&1
```

(or a Windows Task Scheduler task running the same command). Keep the dumps on an encrypted disk,
copy them off the server (they hold answer keys and results), and keep them **no longer than the
results retention period** (Admin console → Settings).

**Restore** into an empty database, then start the apps:

```bash
createdb -h HOST -U exam exam_restored
pg_restore -h HOST -U exam -d exam_restored --no-owner distributor-YYYYmmdd-HHMMSS.dump
# point DISTRIBUTOR_DATABASE_URL at it, run `uv run alembic upgrade head`, start the apps
```

Try a restore once per term on a spare machine: a backup that was never restored is a hope.

## Test

```bash
scripts/check.sh        # starts the test PostgreSQL if Docker is available
```

Tests run against real PostgreSQL. Without it, the distributor tests are skipped, never hung.

## Deploy offline

- Build wheels on a machine with internet (`uv build`, or `uv export` plus `pip download`) and copy them over. Nothing is fetched at runtime: htmx is vendored (`web/static/vendor`, integrity-checked on download) and no page loads anything from a CDN.
- Run `alembic upgrade head` once per release, before starting the processes.
- Put `distributor-web` behind the institute network only. Expose only `distributor-sync`'s port.
