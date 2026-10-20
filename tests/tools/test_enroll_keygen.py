import json
import stat
from pathlib import Path

import pytest
from exam_core.keys import KeyRole
from exam_tools import enroll, keygen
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


def _enroll(registry: Path, lab_keys: Path, *, signing: str | None = None) -> enroll.EnrolledLab:
    public = keygen.load_public_keys(lab_keys / keygen.PUBLIC_KEYS_FILE)
    return enroll.enroll_lab(
        registry,
        public,
        signing if signing is not None else public.signing_fingerprint.lower().replace("-", " "),
        public.encryption_fingerprint,
    )


def test_enroll_requires_matching_fingerprints(tmp_path: Path, lab_keys: Path) -> None:
    registry = tmp_path / "registry.json"
    with pytest.raises(ToolError, match="does not match"):
        _enroll(registry, lab_keys, signing="AAAA-BBBB")
    assert not registry.exists()

    entry = _enroll(registry, lab_keys)
    assert entry.lab_id == "lab-2305" and entry.is_active


def test_enroll_is_idempotent_and_refuses_key_swap(tmp_path: Path, lab_keys: Path) -> None:
    registry = tmp_path / "registry.json"
    first = _enroll(registry, lab_keys)
    assert _enroll(registry, lab_keys).enrolled_at == first.enrolled_at
    assert len(enroll.load_registry(registry).labs) == 1

    keygen.generate_keys(KeyRole.LAB_MASTER, "lab-2305", tmp_path / "new")
    with pytest.raises(ToolError, match="revoke the old"):
        _enroll(registry, tmp_path / "new")

    enroll.revoke_lab(registry, "lab-2305")
    enroll.revoke_lab(registry, "lab-2305")  # idempotent
    replacement = _enroll(registry, tmp_path / "new")
    assert replacement.is_active
    assert [e.is_active for e in enroll.load_registry(registry).labs] == [False, True]


def test_enroll_refuses_distributor_bundle_and_unknown_revoke(tmp_path: Path) -> None:
    keygen.generate_keys(KeyRole.DISTRIBUTOR, None, tmp_path / "dist")
    public = keygen.load_public_keys(tmp_path / "dist" / keygen.PUBLIC_KEYS_FILE)
    with pytest.raises(ToolError, match="lab_master"):
        enroll.enroll_lab(
            tmp_path / "r.json", public, public.signing_fingerprint, public.encryption_fingerprint
        )
    with pytest.raises(ToolError, match="not enrolled"):
        enroll.revoke_lab(tmp_path / "r.json", "lab-9")
