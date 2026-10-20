"""Real TLS handshakes on localhost: the distributor accepts only valid, unrevoked lab certs."""

import socket
import ssl
import threading
from pathlib import Path
from typing import Any

import pytest
from exam_core.tls import mtls_client_context, mtls_server_context
from exam_tools.ca import CA_CERT_FILE, CRL_FILE, CertificateAuthority, CertKind, RevocationReason
from exam_tools.settings import ToolSettings

from tests.conftest import issue

HANDSHAKE_TIMEOUT_S = 5
SERVER_NAME = "distributor.test"


class Pki:
    def __init__(self, root: Path, settings: ToolSettings) -> None:
        self.ca = CertificateAuthority.initialize(root / "ca", settings)
        self.ca_cert = root / "ca" / CA_CERT_FILE
        self.crl = root / "ca" / CRL_FILE
        self.server_cert, self.server_key, _ = issue(
            self.ca, root / "server", CertKind.SERVER, "distributor", dns=[SERVER_NAME]
        )
        self.lab_cert, self.lab_key, self.lab_serial = issue(
            self.ca, root / "lab", CertKind.LAB_CLIENT, "lab-2305"
        )

    def server_context(self) -> ssl.SSLContext:
        return mtls_server_context(
            cert=self.server_cert, key=self.server_key, ca_cert=self.ca_cert, crl=self.crl
        )

    def lab_context(self) -> ssl.SSLContext:
        return mtls_client_context(cert=self.lab_cert, key=self.lab_key, ca_cert=self.ca_cert)


@pytest.fixture
def pki(tmp_path: Path, tool_settings: ToolSettings) -> Pki:
    return Pki(tmp_path / "main", tool_settings)


@pytest.fixture
def rogue(tmp_path: Path, tool_settings: ToolSettings) -> Pki:
    return Pki(tmp_path / "rogue", tool_settings)


def handshake(server_ctx: ssl.SSLContext, client_ctx: ssl.SSLContext) -> dict[str, Any]:
    """Serve one TLS connection; return what the server saw and what the client received."""
    outcome: dict[str, Any] = {"server_error": None, "peer": None, "client_data": b""}
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]

        def serve() -> None:
            conn, _ = listener.accept()
            conn.settimeout(HANDSHAKE_TIMEOUT_S)
            try:
                with server_ctx.wrap_socket(conn, server_side=True) as tls:
                    outcome["peer"] = tls.getpeercert()
                    tls.sendall(b"ok")
            except (ssl.SSLError, OSError) as exc:
                outcome["server_error"] = exc

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with (
                socket.create_connection(("127.0.0.1", port), timeout=HANDSHAKE_TIMEOUT_S) as raw,
                client_ctx.wrap_socket(raw, server_hostname=SERVER_NAME) as tls,
            ):
                outcome["client_data"] = tls.recv(2)
        except (ssl.SSLError, OSError) as exc:
            outcome["client_error"] = exc
        thread.join(HANDSHAKE_TIMEOUT_S)
    return outcome


def _common_name(peer: dict[str, Any]) -> str:
    return dict(item for rdn in peer["subject"] for item in rdn)["commonName"]


def test_valid_lab_cert_is_accepted(pki: Pki) -> None:
    result = handshake(pki.server_context(), pki.lab_context())
    assert result["server_error"] is None
    assert result["client_data"] == b"ok"
    assert _common_name(result["peer"]) == "lab-2305"


def test_revoked_lab_cert_is_refused(pki: Pki) -> None:
    pki.ca.revoke(pki.lab_serial, RevocationReason.KEY_COMPROMISE)
    result = handshake(pki.server_context(), pki.lab_context())
    assert isinstance(result["server_error"], ssl.SSLError)
    assert "revoked" in str(result["server_error"]).lower()
    assert result["client_data"] != b"ok"


def test_cert_from_another_ca_is_refused(pki: Pki, rogue: Pki) -> None:
    client = mtls_client_context(cert=rogue.lab_cert, key=rogue.lab_key, ca_cert=pki.ca_cert)
    result = handshake(pki.server_context(), client)
    assert isinstance(result["server_error"], ssl.SSLError)
    assert result["client_data"] != b"ok"


def test_no_client_cert_is_refused(pki: Pki) -> None:
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cafile=pki.ca_cert)
    result = handshake(pki.server_context(), client)
    assert isinstance(result["server_error"], ssl.SSLError)
    assert result["client_data"] != b"ok"


def test_master_refuses_a_server_not_from_the_pinned_ca(pki: Pki, rogue: Pki) -> None:
    result = handshake(rogue.server_context(), pki.lab_context())
    assert isinstance(result.get("client_error"), ssl.SSLCertVerificationError)
    assert result["client_data"] == b""


def test_lab_client_cert_cannot_act_as_server(pki: Pki) -> None:
    impostor = mtls_server_context(
        cert=pki.lab_cert, key=pki.lab_key, ca_cert=pki.ca_cert, crl=pki.crl
    )
    result = handshake(impostor, pki.lab_context())
    assert isinstance(result.get("client_error"), ssl.SSLCertVerificationError)
