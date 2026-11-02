"""Create what the monitoring stack needs on the distributor server (docs/MONITORING.md):

  docker/monitoring/secrets/metrics_token           the distributor's metrics token
  docker/monitoring/secrets/master_metrics_token    for a master scraped on its own machine
  docker/monitoring/secrets/grafana_admin_password  Grafana's first admin password
  docker/monitoring/secrets/compose.env             which account runs the stack, where data goes

Safe to run again: existing secrets are kept (pass --rotate to make new ones). Run it as the
account that will run the stack. Prints nothing secret; read the files where you need them.

    uv run python scripts/monitoring_secrets.py --log-dir /var/log/momtahan
"""

import argparse
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRETS = ROOT / "docker" / "monitoring" / "secrets"
FILES = ("metrics_token", "master_metrics_token", "grafana_admin_password")


def _write_private(path: Path, text: str) -> None:
    """Written 0600 from the first byte, then renamed into place (never half-written)."""
    partial = path.with_name(path.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    partial.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--log-dir", type=Path, required=True, help="the services' log folder")
    parser.add_argument(
        "--data-dir", type=Path, default=ROOT / "var" / "monitoring", help="stack data"
    )
    parser.add_argument("--rotate", action="store_true", help="replace existing secrets")
    args = parser.parse_args()

    SECRETS.mkdir(mode=0o700, parents=True, exist_ok=True)
    SECRETS.chmod(0o700)
    for name in FILES:
        path = SECRETS / name
        if args.rotate or not path.exists():
            _write_private(path, secrets.token_urlsafe(32))
            print(f"made    {path.relative_to(ROOT)}")
        else:
            path.chmod(0o600)
            print(f"kept    {path.relative_to(ROOT)}")

    data = args.data_dir.resolve()
    for part in ("prometheus", "loki", "alloy", "grafana"):
        (data / part).mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_private(
        SECRETS / "compose.env",
        f"MOMTAHAN_UID={os.getuid()}\nMOMTAHAN_GID={os.getgid()}\n"
        f"MOMTAHAN_MONITORING_DATA={data}\nMOMTAHAN_LOG_DIR={args.log_dir.resolve()}\n",
    )
    print(f"wrote   {(SECRETS / 'compose.env').relative_to(ROOT)}")
    print(
        "\nNext: set DISTRIBUTOR_METRICS_TOKEN to the contents of secrets/metrics_token, set "
        "DISTRIBUTOR_WEB_METRICS_PORT=9101, DISTRIBUTOR_SYNC_METRICS_PORT=9102 and "
        "DISTRIBUTOR_LOG_FORMAT=json, restart both services, then start the stack "
        "(docs/MONITORING.md)."
    )


if __name__ == "__main__":
    main()
