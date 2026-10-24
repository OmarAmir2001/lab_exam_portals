import stat
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from exam_tools.ca import (
    CA_KEY_FILE,
    CRL_FILE,
    CertificateAuthority,
    CertKind,
    RevocationReason,
    create_tls_request,
)
from exam_tools.fsutil import ToolError
from exam_tools.settings import ToolSettings

from tests.conftest import issue


def _load_crl(ca: CertificateAuthority) -> x509.CertificateRevocationList:
    return x509.load_pem_x509_crl((ca.ca_dir / CRL_FILE).read_bytes())


def test_init_writes_private_key_0600_and_refuses_twice(
    ca: CertificateAuthority, tool_settings: ToolSettings
) -> None:
    assert stat.S_IMODE((ca.ca_dir / CA_KEY_FILE).stat().st_mode) == 0o600
    with pytest.raises(ToolError):
        CertificateAuthority.initialize(ca.ca_dir, tool_settings)


def test_reopen_refuses_world_readable_key(
    ca: CertificateAuthority, tool_settings: ToolSettings
) -> None:
    (ca.ca_dir / CA_KEY_FILE).chmod(0o644)
    with pytest.raises(ToolError, match="readable by other users"):
        CertificateAuthority.open(ca.ca_dir, tool_settings)


def test_lab_client_cert_shape(ca: CertificateAuthority, tmp_path: Path) -> None:
    cert_path, key_path, serial = issue(ca, tmp_path / "lab", CertKind.LAB_CLIENT, "lab-2305")
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())

    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert format(cert.serial_number, "x") == serial
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "lab-2305"
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(eku) == [ExtendedKeyUsageOID.CLIENT_AUTH]
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == ["urn:lab-exam:lab:lab-2305"]


def test_ca_decides_subject_not_the_csr(ca: CertificateAuthority, tmp_path: Path) -> None:
    csr = create_tls_request("someone-else", tmp_path)
    cert_pem, _ = ca.sign_csr(csr.read_bytes(), CertKind.LAB_CLIENT, "lab-1")
    cert = x509.load_pem_x509_certificate(cert_pem)
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "lab-1"


def test_server_cert_needs_san_and_valid_names(ca: CertificateAuthority, tmp_path: Path) -> None:
    csr = create_tls_request("dist", tmp_path).read_bytes()
    with pytest.raises(ToolError, match="at least one"):
        ca.sign_csr(csr, CertKind.SERVER, "dist")
    with pytest.raises(ToolError, match="invalid DNS"):
        ca.sign_csr(csr, CertKind.SERVER, "dist", dns_names=["bad name"])
    with pytest.raises(ToolError):
        ca.sign_csr(csr, CertKind.SERVER, "dist", ip_addresses=["999.1.1.1"])


def test_lab_client_rejects_bad_lab_id_and_sans(ca: CertificateAuthority, tmp_path: Path) -> None:
    csr = create_tls_request("x", tmp_path).read_bytes()
    with pytest.raises(ValueError, match="pattern"):
        ca.sign_csr(csr, CertKind.LAB_CLIENT, "../lab")
    with pytest.raises(ToolError):
        ca.sign_csr(csr, CertKind.LAB_CLIENT, "lab-1", dns_names=["lab.example"])


def test_rejects_non_p256_and_garbage_csr(ca: CertificateAuthority) -> None:
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(rsa_key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    with pytest.raises(ToolError, match="P-256"):
        ca.sign_csr(rsa_csr, CertKind.LAB_CLIENT, "lab-1")
    p384 = ec.generate_private_key(ec.SECP384R1())
    p384_csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(p384, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    with pytest.raises(ToolError, match="P-256"):
        ca.sign_csr(p384_csr, CertKind.LAB_CLIENT, "lab-1")
    with pytest.raises(ToolError, match="not a valid"):
        ca.sign_csr(b"-----BEGIN CERTIFICATE REQUEST-----\nAAAA\n", CertKind.LAB_CLIENT, "lab-1")


def test_second_issue_refused_unless_replace(ca: CertificateAuthority, tmp_path: Path) -> None:
    _, _, first = issue(ca, tmp_path / "a", CertKind.LAB_CLIENT, "lab-1")
    with pytest.raises(ToolError, match="--replace"):
        issue(ca, tmp_path / "b", CertKind.LAB_CLIENT, "lab-1")
    _, _, second = issue(ca, tmp_path / "c", CertKind.LAB_CLIENT, "lab-1", replace=True)

    records = {c.serial: c for c in ca.list_certs()}
    assert records[first].revocation_reason is RevocationReason.SUPERSEDED
    assert records[second].revoked_at is None
    assert _load_crl(ca).get_revoked_certificate_by_serial_number(int(first, 16)) is not None


def test_revoke_updates_crl_and_is_idempotent(
    ca: CertificateAuthority, tmp_path: Path, tool_settings: ToolSettings
) -> None:
    _, _, serial = issue(ca, tmp_path / "a", CertKind.LAB_CLIENT, "lab-1")
    assert _load_crl(ca).get_revoked_certificate_by_serial_number(int(serial, 16)) is None

    ca.revoke(serial, RevocationReason.KEY_COMPROMISE)
    crl_number_after_first = ca.index.crl_number
    ca.revoke(serial, RevocationReason.KEY_COMPROMISE)
    assert ca.index.crl_number == crl_number_after_first

    crl = _load_crl(ca)
    assert crl.get_revoked_certificate_by_serial_number(int(serial, 16)) is not None
    assert crl.is_signature_valid(ca.cert.public_key())

    reopened = CertificateAuthority.open(ca.ca_dir, tool_settings)
    assert reopened.list_certs()[0].revoked_at is not None


def test_revoke_subject_and_unknown_serial(ca: CertificateAuthority, tmp_path: Path) -> None:
    issue(ca, tmp_path / "a", CertKind.LAB_CLIENT, "lab-1")
    assert (
        len(
            ca.revoke_subject(CertKind.LAB_CLIENT, "lab-1", RevocationReason.CESSATION_OF_OPERATION)
        )
        == 1
    )
    assert (
        ca.revoke_subject(CertKind.LAB_CLIENT, "lab-1", RevocationReason.CESSATION_OF_OPERATION)
        == []
    )
    with pytest.raises(ToolError, match="no cert"):
        ca.revoke("abc123", RevocationReason.KEY_COMPROMISE)
