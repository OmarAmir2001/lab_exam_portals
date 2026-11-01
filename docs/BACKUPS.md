# Backups, restore tests and restores

For the IT staff who run the distributor server and the lab masters. How the databases are
backed up, how we prove the backups work, and how to restore one. Monitoring of all this is in
[MONITORING.md](MONITORING.md).

## What protects a backup

A database backup holds answer keys, rosters and results, and it leaves the server (that is its
point). So every archive (`.mbk` file) is:

- **Encrypted** with a fresh random key per archive (XChaCha20-Poly1305, in 1 MB chunks). The
  last chunk is marked, so a file cut short is detected.
- **Sealed to restore keys**: only a *restore key* can open it. The restore key's private half
  lives **off the server**, locked with a passphrase (Argon2id). A thief with the backups, or
  even with the whole server, can't read them.
- **Signed** by the service that made it (the distributor's or that master's key). Before any
  restore or test, the signature is checked against keys the service already trusts, and
  nothing is decrypted if it fails. A changed, swapped or forged archive is refused.
- **Private and complete on disk**: written `0600` in a `0700` folder, under a temporary name
  renamed only when complete. The distributor's database dump goes straight from `pg_dump` into
  the encryption: no readable dump ever touches the disk.

## Once: make the restore key

On a trusted machine (not the server), with the project installed:

```
distributor-admin backup-key create --out ./restore-key
```

It asks for a passphrase (16+ characters; a sentence is fine) and writes:

- `restore-key.public.json`: copy to the distributor server (and each master) and list it in
  `DISTRIBUTOR_BACKUP_RESTORE_KEYS` (and `MASTER_BACKUP_RESTORE_KEYS`) as a JSON list.
- `restore-key.private.json`: **keep off the servers**. Two copies on two USB drives in two
  places (e.g. the department safe and the IT office safe), and the passphrase in a sealed
  envelope with whoever is responsible. Without both, no backup can be restored.

You can seal archives to up to 8 keys. A common second key is a **restore-test key** on a
separate backup machine (see *Testing*).

## The distributor

Settings (`apps/distributor/.env.example`): `DISTRIBUTOR_BACKUP_DIR`,
`DISTRIBUTOR_BACKUP_KEEP_DAYS` (keep no longer than results retention),
`DISTRIBUTOR_BACKUP_RESTORE_KEYS`, and `DISTRIBUTOR_PG_BIN_DIR` if `pg_dump`/`pg_restore` of
the **server's major version** aren't on the PATH.

**Nightly**, from a systemd timer or cron, as the service account:

```
distributor-admin backup
```

It writes `distributor-YYYYMMDD-HHMMSS.mbk`, deletes archives older than the keep period
(never the newest), and refuses to run without a restore key: it never writes an unencrypted
backup. **Copy the folder off the server** every night (rsync to the backup machine, or the
institute's backup system). The archives are safe to store anywhere.

Check an archive without any key (signature, source, schema, size):

```
distributor-admin backup-verify /path/to/distributor-20261102-030000.mbk
```

### Testing: restore tests

A backup that has never been restored is a guess. A restore test restores an archive into a
**throwaway database**, checks that it holds every core table at the archive's schema
revision, counts the rows, and drops it:

```
distributor-admin backup-test --restore-key restore-key.private.json          # the newest
distributor-admin backup-test FILE --restore-key ... --passphrase-file FILE   # unattended
```

The result goes to `restore-test.json` in the backup folder, and monitoring alerts when the last
test **failed** or is **more than 8 days old**. Run it at least weekly. Two ways:

- **By hand, weekly** with the offline restore key (bring the USB drive; nothing to set up).
- **Automatically**, with a second restore key made for testing only, whose private file and
  passphrase file live on the backup machine (not the distributor), and a weekly timer there.
  That machine needs network access to a PostgreSQL server where it may create databases
  (`DISTRIBUTOR_RESTORE_TEST_SERVER_URL`; by default the distributor's own server, which needs
  `CREATEDB` for the service account).

### Restoring the distributor

Only when the database is lost or damaged, or to undo a serious mistake.

1. Stop `distributor-web` and `distributor-sync` (the restore refuses while anything else is
   connected, and lists who is).
2. Run, typing the database name to confirm:

   ```
   distributor-admin restore distributor-20261102-030000.mbk \
     --restore-key restore-key.private.json --confirm exam_prod
   ```

   It verifies the archive, takes a fresh archive of the database **as it is now** (so the
   restore itself can be undone), then replaces the database in one transaction: if anything
   fails, nothing changes.
3. Run `uv run alembic upgrade head` in `apps/distributor` (needed when the archive is older
   than the code; harmless otherwise), then start both services.
4. Get back the results that arrived after the archive was made. Every master keeps its sealed
   results files, but it doesn't resend what the distributor already acknowledged. On each
   master that sent results since then, with the archive's time (shown by `backup-verify`):

   ```
   lab-master-admin results resend --since 2026-11-02T03:00+02:00
   ```

   They go out on the master's next sync. Results the distributor still has are just
   acknowledged again: nothing is stored twice. Then check *Results* for any wave still missing.

Every restore is written to `restores.jsonl` in the backup folder and to the service log.

## The lab masters

Masters keep **local copies** automatically: every few minutes while a wave runs, once when it
ends, and when the proctor presses *Back up now*. Each copy is integrity-checked the moment it
is written; a bad copy is deleted and the proctor sees an error (put `MASTER_BACKUP_DIR` on a
second disk). Lab IT can do the same:

```
lab-master-admin backup copy                     # a checked local copy
lab-master-admin backup export                   # an encrypted, signed archive to take away
lab-master-admin backup verify FILE              # signature check, no key
lab-master-admin backup test FILE --restore-key restore-key.private.json
```

`export` needs `MASTER_BACKUP_RESTORE_KEYS`. Export after each exam day if the results haven't
reached the distributor yet (the link was down).

### Restoring a master

**If the master only crashed or lost power, don't restore: start it again.** Its database
survives a crash with nothing lost (SQLite's write-ahead log). Restore only when the database
file is damaged (the master won't start and its log says so) or the disk is gone.

1. Stop the master (`lab-master` holds a lock on its data folder; the restore refuses while it
   runs, and so does a second master on the same folder).
2. Restore from a **local copy** (fast, no key: the usual case mid-exam after a crash) or from an
   **archive** (a new machine, with the restore key), typing the lab ID to confirm:

   ```
   lab-master-admin backup restore /mnt/backup/master-auto-20261102-101500.db --confirm lab-101
   lab-master-admin backup restore master-lab-101-20261102-180000.mbk \
     --restore-key restore-key.private.json --confirm lab-101
   ```

   The current database is copied first (`master-before-restore-*.db`), the copy to restore is
   integrity-checked, and only then does it replace the database.
3. Start the master. The proctor re-enters the code of any wave that was open, and students
   who were writing continue with the time they had left.

   **Answers saved after the copy was made are lost**: up to `MASTER_BACKUP_EVERY_MINUTES`
   (5 by default) of each writing student's work. A PC only resends answers the master hadn't
   confirmed yet. Ask those students to check their last few answers; that is why the copies
   are frequent, and why a newer copy beats an archive.

A replacement master on a new machine with **new keys** must be enrolled again by the
coordinator. To restore its old archives, give the old public key: `--signer old-public.json`.

## What is not covered

- **Live replication** to a spare master (out of scope, brief §3). A restore from the newest
  local copy plus the answers waiting on the PCs is the recovery path.
- **Point-in-time recovery** of the distributor (WAL archiving). Nightly archives mean up to a
  day of distributor changes (uploads, approvals) can be lost; results are safe because the
  masters resend them.
