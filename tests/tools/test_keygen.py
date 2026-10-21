import json
import stat
from pathlib import Path

import pytest
from exam_core.keys import KeyRole
from exam_tools import keygen
from exam_tools.fsutil import ToolError


@pytest.fixture
def lab_keys(tmp_path: Path) -> Path:
    keygen.generate_keys(KeyRole.LAB_MASTER, "lab-2305", tmp_path / "lab")
    return tmp_path / "lab"


def test_keygen_writes_private_0600_and_refuses_overwrite(lab_keys: Path) -> None:
    private = lab_keys / keygen.PRIVATE_KEYS_FILE
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    public = json.loads((lab_keys / keygen.PUBLIC_KEYS_FILE).read_text())
    assert "signing_seed" not in public and "encryption_secret" not in public
    with pytest.raises(ToolError, match="refusing"):
        keygen.generate_keys(KeyRole.LAB_MASTER, "lab-2305", lab_keys)


def test_keygen_role_and_lab_id_rules(tmp_path: Path) -> None:
    with pytest.raises(ToolError):
        keygen.generate_keys(KeyRole.LAB_MASTER, None, tmp_path / "a")
    with pytest.raises(ToolError):
        keygen.generate_keys(KeyRole.DISTRIBUTOR, "lab-1", tmp_path / "b")
    public = keygen.generate_keys(KeyRole.DISTRIBUTOR, None, tmp_path / "c")
    assert public.owner_id == "distributor"


def test_private_keys_round_trip_and_perm_check(lab_keys: Path) -> None:
    private = keygen.load_private_keys(lab_keys / keygen.PRIVATE_KEYS_FILE)
    public = keygen.load_public_keys(lab_keys / keygen.PUBLIC_KEYS_FILE)
    assert private.public() == public
    (lab_keys / keygen.PRIVATE_KEYS_FILE).chmod(0o640)
    with pytest.raises(ToolError, match="readable"):
        keygen.load_private_keys(lab_keys / keygen.PRIVATE_KEYS_FILE)
