from pathlib import Path

import pytest
from exam_tools.ca import CertificateAuthority, CertKind, create_tls_request
from exam_tools.settings import ToolSettings


@pytest.fixture
def tool_settings() -> ToolSettings:
    return ToolSettings()


@pytest.fixture
def ca(tmp_path: Path, tool_settings: ToolSettings) -> CertificateAuthority:
    return CertificateAuthority.initialize(tmp_path / "ca", tool_settings)


def issue(
    ca: CertificateAuthority,
    workdir: Path,
    kind: CertKind,
    subject: str,
    *,
    dns: list[str] | None = None,
    ips: list[str] | None = None,
    replace: bool = False,
) -> tuple[Path, Path, str]:
    """Make a key + CSR in `workdir`, have the CA sign it; return (cert, key, serial)."""
    csr = create_tls_request(subject, workdir)
    cert_pem, record = ca.sign_csr(
        csr.read_bytes(), kind, subject, dns_names=dns, ip_addresses=ips, replace=replace
    )
    cert_path = workdir / "tls.crt"
    cert_path.write_bytes(cert_pem)
    return cert_path, workdir / "tls.key", record.serial
