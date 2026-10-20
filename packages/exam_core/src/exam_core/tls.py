"""TLS contexts for the master -> distributor link (mutual TLS, private CA only).

Both sides trust only our private CA, never the system trust store. The distributor
requires a client certificate and checks it against the CA's revocation list, so a
revoked lab certificate is refused during the handshake.
"""

import ssl
from pathlib import Path


def mtls_server_context(*, cert: Path, key: Path, ca_cert: Path, crl: Path) -> ssl.SSLContext:
    """Distributor side: demand a client cert issued by our CA and not revoked."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile=cert, keyfile=key)
    ctx.load_verify_locations(cafile=ca_cert)
    ctx.load_verify_locations(cafile=crl)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF | ssl.VERIFY_X509_STRICT
    return ctx


def mtls_client_context(*, cert: Path, key: Path, ca_cert: Path) -> ssl.SSLContext:
    """Lab master side: present the lab cert, trust only our CA (pinned), check hostname."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile=cert, keyfile=key)
    ctx.load_verify_locations(cafile=ca_cert)
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    return ctx
