from pathlib import Path

from distributor.settings import Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / "apps/distributor/.env.example"
NOT_DEPLOYMENT_SETTINGS = {"APP_NAME", "APP_VERSION", "DEBUG"}


def test_env_example_lists_every_setting() -> None:
    text = ENV_EXAMPLE.read_text()
    missing = [
        name
        for name in Settings.model_fields
        if name not in NOT_DEPLOYMENT_SETTINGS and f"DISTRIBUTOR_{name}=" not in text
    ]
    assert missing == []
