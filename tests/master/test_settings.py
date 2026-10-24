from pathlib import Path

from master.settings import Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / "apps/master/.env.example"


def test_env_example_lists_every_setting() -> None:
    text = ENV_EXAMPLE.read_text()
    assert [name for name in Settings.model_fields if f"MASTER_{name}=" not in text] == []
