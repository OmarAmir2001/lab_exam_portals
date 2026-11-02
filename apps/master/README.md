# Lab master

One small computer per lab, with two network ports. It downloads the lab's sealed exam package
days before the exam, runs the waves, keeps the official clock, autosaves every answer, gives
each student their own drawn and shuffled paper, and seals each wave's results for the
distributor. **The exam never depends on the outside link.**

One process (`lab-master`) runs everything:

| Part | Listens on | Who reaches it |
|---|---|---|
| Portal (`/` kiosk + `/api/portal/*`) | `MASTER_PORTAL_HOST:PORT` (lab network) | Student PCs open `http://<master>:<port>/`. A PC is known only by its address, mapped to a seat in `lab.yaml`. The kiosk is built by `npm run build` (see `apps/kiosk/README.md`) |
| Proctor admin (web) | `MASTER_ADMIN_HOST:PORT` | Only `MASTER_ADMIN_ALLOWED_ADDRESSES` (the proctor station) |
| Ticker | none | Every 2 s: persists the clock floor, logs clock jumps, locks sessions whose time is up |
| Sync worker | outbound only | The distributor, over mutual TLS. Paused while a wave runs |

Run it as a **single process** (SQLite, in-memory pools, one clock). Never run replicas.

## Configure

1. Generate keys and a TLS key/CSR on this machine (`exam-tools keygen`, `exam-tools tls-request`);
   enroll the lab at the distributor in person (see the root README).
2. Copy `.env.example` to `.env` and fill it in (a test checks the list is complete). Set
   `MASTER_PC_NETWORKS` to the lab's network (e.g. `["10.23.5.0/24"]`).
3. `(cd apps/master && uv run alembic upgrade head)`, then `uv run lab-master`.
4. **Lab PCs:** open the exam screen once on each lab PC. Each appears on the proctor screen's
   **Lab PCs** page as *waiting for approval*; approve it with the seat number on its desk. Mark
   broken PCs *out of service*. Only approved PCs can be used for an exam (a laptop plugged into
   the lab network stays waiting). The master reports its working PCs to the distributor on each
   sync, and waves are planned on that number. No file to edit; an old `lab.yaml`
   (`MASTER_LAB_CONFIG_PATH`) is imported once on the first start.

Startup fails loudly if the keys are readable by others, belong to another lab, the distributor
key isn't a distributor key, or SQLite is older than 3.37.

## Signing in (proctors)

The proctor screen needs a proctor account: the coordinator adds proctors on the distributor's
People page and assigns their labs; this master receives them on its next sync. Until the link
works, lab IT can add a local emergency account: `lab-master-admin proctor add --username ...`
(remove it afterwards). Details and the student-side tokens: [docs/SECURITY.md](../../docs/SECURITY.md).

## A wave, from the proctor station

1. **Sync** shows the package arrived ("CS101 Midterm, 2 waves").
2. **Open the wave** with the code the coordinator gives you (any case; spaces or dashes optional).
3. **Students sign in** at any free PC with their student ID and exam password (from the
   coordinator; it is in the sealed package only as a hash). That PC becomes their seat. Wrong
   tries are limited: `SIGN_IN_MAX_FAILURES` per student ID and `SIGN_IN_MAX_FAILURES_PER_PC` per
   PC within `SIGN_IN_LOCK_MINUTES`; the lock ends on its own. A student without a password, or
   locked out, is **checked in** by the proctor instead: type or scan the student ID (a free seat,
   or the one you type). Checking in the same student again changes nothing.
   **The master never shows or downloads students' passwords:** it holds only their hashes
   (from the package). A student who forgot theirs is checked in by the proctor; only the
   coordinator can download passwords, on the distributor.
4. Students press Start. Each gets their own paper; their own 15 minutes count from Start, capped
   by the wave's cutoff (opening time + duration + `LATE_START_MINUTES`, unless the package sets it).
5. **Close the wave** when everyone has started (no more starts). Students already writing finish their own time.
6. **Seal results** once nobody is still writing. The sealed file waits in the outbox until the
   distributor returns a signed receipt; the screen shows what is waiting.
7. **Rolling waves:** once a wave is **closed** (no new starts), open the next one; its
   students sign in on PCs as they free up. Each PC shows "submitted" or "time is up" for
   `SEAT_RELEASE_SECONDS` (60) after its student finishes, clears that student's local copies
   and returns to the sign-in screen. A PC still used by the earlier wave shows "In use · W1" on
   the next wave's seat grid and can't be taken. Seal the earlier wave when its last student
   finishes (the next one keeps running). Only one wave can be *open* (taking starts) at a time.

The waves list at the top is grouped by day (**Today**, Tomorrow, Yesterday, then dates), each
wave with its opening or planned time; days whose waves are all finished fold under *Earlier
days*. Every time on the proctor screen is local (`MASTER_TIMEZONE`, default Africa/Cairo).

A PC fails mid-exam? **Move the student to another seat.** Their remaining time is kept and the
move is logged. A student missing from the roster? **Add them at the desk** (logged and reported).

## Restarts, clocks and the link

- **The clock:** the master reads the system clock once at start, then counts with the monotonic clock,
  so changing the system clock during an exam changes nothing. It also records the time every tick; after
  a restart it never starts earlier than that, so setting the clock back gives no one extra time.
  Clock jumps are logged.
- **A restart mid-wave loses nothing:** answers are saved as they arrive, and each student's paper is stored.
  Students already writing continue at once. To let *new* students start, the proctor re-enters
  the wave code (the decrypted pool is kept in memory only).
- **Link down:** packages arrive days early, a running wave never uses the link, and results wait in
  the outbox (retried with backoff) until a receipt for exactly those bytes verifies.

## Backup

During a wave the master holds the only copy of the answers, so it backs itself up:

- **Automatically while a wave is open or closing:** every `MASTER_BACKUP_EVERY_MINUTES` (default
  5; 0 turns it off), plus one copy when the wave ends. Files `master-auto-YYYYmmdd-HHMMSS.db`; the
  newest `MASTER_BACKUP_KEEP` (default 48) are kept.
- **By hand:** **Back up the database now** on the proctor screen (`master-YYYYmmdd-HHMMSS.db`,
  never pruned).

Both use SQLite's online backup API (safe while the master runs), mode 0600, in
`MASTER_BACKUP_DIR` (default `DATA_DIR/backups`). **Point it at a second disk** (or a USB drive kept
in the lab) so a failed disk doesn't take the copies with it.

**Restore** (e.g. the master PC died; use the spare): stop `lab-master`, copy the newest backup to
`DATA_DIR/master.db`, delete any `master.db-wal` and `master.db-shm`, and start again. Students
who were writing continue (their remaining time is kept); new starts need the wave code again;
answers saved after that backup and still held by the kiosks are re-sent by the kiosks.

## Test

`scripts/check.sh` from the repo root. Master tests use a temporary SQLite file (never `:memory:`).
The integration tests also need the test PostgreSQL that `check.sh` starts.
