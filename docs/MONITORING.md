# Monitoring Momtahan

For the IT staff who run the distributor server. What is watched, how to set it up, and what
to do when an alert fires. Backups are covered in [BACKUPS.md](BACKUPS.md).

## What you get

- **Grafana** with two dashboards (folder *Momtahan*):
  - **Exam operations:** whether the distributor is up; every lab, with minutes since its master
    last synced and the PCs it reports; exams whose results are overdue; failed sign-ins; request
    rates, errors, the slowest pages and memory; warnings and errors from the logs; alerts firing.
  - **Lab masters:** students by state, answer saves per second and how long they take, portal
    errors, CPU, memory, clock drift, backup age, and results waiting for a receipt. It fills
    during a load test, or for a master scraped on its own machine (see below).
- **Alerts** (Prometheus rules, listed in Grafana under *Alerting*). Each one says what to do:

  | Alert | Means | Do |
  |---|---|---|
  | DistributorDown | distributor-web or -sync isn't answering | `systemctl status <service>`, then its log |
  | DistributorErrors | server errors for 5 minutes | Logs panel, level error |
  | DistributorSlow | 95% of requests over 1 s | database server load; slowest pages panel |
  | OpsFiguresStale | lab and exam figures stopped refreshing | `metrics.refresh_failed` in distributor-web's log |
  | SignInFailuresHigh | over 20 failed sign-ins in the lockout window | audit log; who is guessing |
  | LabMasterQuiet | an enrolled master hasn't synced for 30 min | normal during a wave (sync pauses); otherwise its link |
  | LabMasterNeverSynced | enrolled for an hour, never called in | master's `DISTRIBUTOR_URL`, certificate, firewall |
  | ResultsOverdue | an exam window ended and waves sent no results | proctor seals the wave and presses *Sync now* |
  | BackupMissing | no backup archive for 26 hours | `distributor-admin backup`; the nightly timer ([BACKUPS.md](BACKUPS.md)) |
  | RestoreTestFailed | the last restore test failed | `distributor-admin backup-test` by hand; read its error |
  | RestoreTestOverdue | no restore test for 8 days | run the weekly restore test |
  | MasterClockDrift, MasterBackupStale, MasterResultsWaiting, AnswerSavesSlow | lab-master figures (only where a master is scraped) | see each alert's text |

- **Logs** from every distributor service in Loki, kept 30 days; metrics kept 90 days.

## How it fits together

```
distributor-web  ──metrics :9101 (127.0.0.1, token)──┐
distributor-sync ──metrics :9102 (127.0.0.1, token)──┤──> Prometheus :9090 ──┐
  their stderr ──> /var/log/momtahan/*.log ──> Alloy ──> Loki :3100 ───────────┤──> Grafana :3000
```

Everything listens on 127.0.0.1 only. The metrics listeners are separate from the services'
own ports and answer only a bearer token, so nothing about them is reachable through the
internet-facing sync listener or the doctors' pages. They carry counts and timings only: routes
appear as templates (`/results/{exam_id}`), never with real IDs, and no student is named.

**Lab masters are not scraped from here.** The lab network accepts nothing from outside, by
design. The distributor sees every master on each signed sync (last contact, PCs, results), and
that is what the *Labs* table and the lab alerts are built from. A master can also run its own
metrics listener (`MASTER_METRICS_PORT`) for a Prometheus on the master machine itself, or for
the load test.

## Setting it up (once)

Needs Docker with Compose on the distributor server (Linux).

1. **Run the services with JSON logs and metrics.** In the distributor's environment:

   ```
   DISTRIBUTOR_LOG_FORMAT=json
   DISTRIBUTOR_WEB_METRICS_PORT=9101
   DISTRIBUTOR_SYNC_METRICS_PORT=9102
   DISTRIBUTOR_METRICS_TOKEN=<contents of docker/monitoring/secrets/metrics_token, step 2>
   ```

   Append each service's stderr to its own file, for example in the systemd unit
   `StandardError=append:/var/log/momtahan/distributor-web.log`, and rotate those files with
   logrotate (`copytruncate`, daily, keep 14).

2. **Make the secrets and data folders**, as the account that will run the stack (it must be able
   to read `/var/log/momtahan`):

   ```
   uv run python scripts/monitoring_secrets.py --log-dir /var/log/momtahan
   ```

   It writes the metrics tokens and Grafana's first admin password to
   `docker/monitoring/secrets/` (0600, never committed) and prints nothing secret. Run again
   with `--rotate` to replace them (then update `DISTRIBUTOR_METRICS_TOKEN` and restart).

3. **Start the stack:**

   ```
   docker compose -f docker/compose.monitoring.yml \
     --env-file docker/monitoring/secrets/compose.env up -d
   ```

4. **Check it**, from the server:

   ```
   curl -s -o /dev/null -w "%{http_code}\n" -u admin:admin http://127.0.0.1:3000/api/search
   ```

   must print **401**. (Grafana falls back to admin/admin if its password file isn't read.)
   Then open Grafana through an SSH tunnel (`ssh -L 3000:127.0.0.1:3000 server`) and sign in
   as `admin` with the password in `docker/monitoring/secrets/grafana_admin_password`. Under
   *Connections → Data sources* both Prometheus and Loki should test green; under
   *Status → Targets* in Prometheus (tunnel port 9090) both distributor jobs should be *up*.

   To let more people in, put Grafana behind the institute's HTTPS reverse proxy (it stays on
   127.0.0.1) and give each person their own Grafana account with the *Viewer* role.

## Getting alerts to people

The rules are evaluated by Prometheus and shown in Grafana. To send them out, configure
Grafana's SMTP settings (`GF_SMTP_ENABLED`, `GF_SMTP_HOST`, `GF_SMTP_USER`,
`GF_SMTP_PASSWORD__FILE`, `GF_SMTP_FROM_ADDRESS`) in the compose file, then add a contact point
and a notification policy under *Alerting*, or use a Grafana-managed rule that mirrors the
alert you care about most (ResultsOverdue on exam days).

## Changing dashboards or rules

The files in `docker/monitoring/` are the source: Grafana won't save edits made in its UI to
provisioned dashboards. Edit the JSON or `alerts.yml`, then check and reload:

```
docker run --rm --user "$(id -u):$(id -g)" --entrypoint promtool \
  -v "$PWD/docker/monitoring:/etc/momtahan-monitoring:ro" prom/prometheus:v3.15.0 \
  check config /etc/momtahan-monitoring/prometheus/prometheus.yml
docker compose -f docker/compose.monitoring.yml --env-file docker/monitoring/secrets/compose.env restart
```

## Versions

Prometheus v3.15.0, Loki 3.7.8, Alloy v1.21.2, Grafana 13.2.4 (pinned in the compose file;
upgrade deliberately, one at a time). All four have update checks and usage reporting off.
