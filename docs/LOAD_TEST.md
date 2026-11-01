# Load test

For whoever plans the labs' hardware or changes the master: how many students a lab master
handles, and how to measure it again. Monitoring the run is in [MONITORING.md](MONITORING.md).

## How to run it

```
uv run python scripts/load_test.py                          # 7 labs x 50 students, 1 s per answer
uv run python scripts/load_test.py --think 10 --arrive 60   # the pace of a real exam
uv run python scripts/load_test.py --labs 1 --think 0       # one master, as fast as it goes
uv run python scripts/load_test.py --metrics                # also feed Grafana's "lab masters"
```

Each fake lab is a real `lab-master` process with its own generated keys, package and roster of
50 students (`var/loadtest/`, nothing real). Each simulated student connects from its own PC
address, **signs in with their ID and exam password**, starts, answers every question (20 by
default: multiple choice, true/false and word bank), changes one answer, replays an old write
(which the master must ignore), and submits twice (which must be harmless). Then the proctor
closes and seals every wave, and every answer a student was told was saved is compared with
the master's database. The script exits non-zero if any student had a problem or any answer
is missing. The report is `var/loadtest/report.md`.

## Results (1 November 2026)

One laptop (12 CPU threads, WSL2) ran all seven masters **and** all 350 simulated students, so
the masters competed with the load generator for the CPU. In a lab each master has its own
machine and serves one lab. Plain HTTP on loopback: no TLS, no network latency, no browser.

### A real exam's pace: 7 labs x 50 students, about 10 s per answer

The brief expects about 5 answer saves per second for a lab of 48 students.

| request | count | median | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| sign in | 350 | 59 ms | 110 ms | 151 ms | 176 ms |
| start | 350 | 18 ms | 35 ms | 57 ms | 90 ms |
| load the paper | 350 | 10 ms | 21 ms | 26 ms | 38 ms |
| **save an answer** | 8050 | **13 ms** | **22 ms** | 33 ms | 161 ms |
| submit | 700 | 14 ms | 25 ms | 38 ms | 105 ms |

350 of 350 students finished; 0 answers missing or different; sealing each wave took 0.2 s.

### Four times that pace: 7 labs x 50 students, about 1 s per answer

About 21 saves per second per lab, all seven labs on the one machine.

| request | median | p95 | p99 | max |
|---|---:|---:|---:|---:|
| sign in | 233 ms | 1371 ms | 1711 ms | 2125 ms |
| save an answer | 54 ms | 465 ms | 669 ms | 1115 ms |
| submit | 35 ms | 448 ms | 696 ms | 1067 ms |

Still 350 of 350, 0 answers missing. Each master used about half a CPU core: the waiting is
mostly the answers queuing for the database's single writer while 50 password checks run.

### One master's ceiling: 50 students with no pause at all

About **59 answer saves per second** (12 times the expected load). Beyond that requests
queue (median save 537 ms, p95 790 ms) but none fail and none are lost: 50 of 50, 0 missing.

## What this means

- A master on a modest PC has **large headroom** for a 50-seat lab at a real exam's pace
  (p95 save 22 ms). The autosave indicator on the kiosk stays green.
- The slowest moment is **everyone signing in at once**: the exam-password check is deliberately
  expensive (Argon2id) and runs at most `MASTER_SIGN_IN_PARALLEL_CHECKS` (4) at a time. In the
  worst case above, the last of 50 simultaneous students waited about 2 s. Raise the setting on a
  master with more cores if that matters; don't weaken the hash.
- Answers are never lost or reordered under load: every run compared every saved answer with
  the database and found no difference, and every replayed old write was ignored.

## Not covered

TLS (adds a little CPU per request), a real lab network (switches, Wi-Fi), the kiosk browser
itself, and the distributor (it isn't on the exam's path: masters work offline). Re-run on the
real master hardware before the first exam, with `--metrics` to watch it in Grafana.
