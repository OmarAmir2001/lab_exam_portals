"""A small private certificate authority for the exam system.

It issues two kinds of leaf certificate, both from a CSR so private keys never leave the
machine that uses them:

- `lab_client`: a lab master's identity for mutual TLS to the distributor (clientAuth).
- `server`: HTTPS server certs for the distributor and for each master's lab-side port.

The CA, not the CSR, decides subject, SANs, usage and lifetime; the CSR only proves
possession of the key. Revocation is published as a CRL that the distributor enforces.

On-disk layout of a CA directory:
    ca.key  (0600)  ca.crt  index.json  crl.pem  issued/<serial>.pem
"""

import ipaddress
import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from exam_core.ids import validate_lab_id
from pydantic import BaseModel, Field

from exam_tools.fsutil import (
    PRIVATE_DIR_MODE,
    ToolError,
    ensure_private_dir,
    read_private,
    write_atomic,
    write_new,
    write_private_new,
)
from exam_tools.settings import ToolSettings

CA_INDEX_FORMAT_VERSION = 1
CA_KEY_FILE = "ca.key"
CA_CERT_FILE = "ca.crt"
CA_INDEX_FILE = "index.json"
CRL_FILE = "crl.pem"
ISSUED_DIR = "issued"
TLS_KEY_FILE = "tls.key"
TLS_CSR_FILE = "tls.csr"

LAB_URI_PREFIX = "urn:lab-exam:lab:"
CLOCK_SKEW_ALLOWANCE = timedelta(minutes=5)
DNS_NAME_PATTERN = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?)+$")


class CertKind(StrEnum):
    LAB_CLIENT = "lab_client"
    SERVER = "server"


class RevocationReason(StrEnum):
    KEY_COMPROMISE = "key_compromise"
    SUPERSEDED = "superseded"
    CESSATION_OF_OPERATION = "cessation_of_operation"


_REASON_FLAGS = {
    RevocationReason.KEY_COMPROMISE: x509.ReasonFlags.key_compromise,
    RevocationReason.SUPERSEDED: x509.ReasonFlags.superseded,
    RevocationReason.CESSATION_OF_OPERATION: x509.ReasonFlags.cessation_of_operation,
}


class IssuedCert(BaseModel):
    serial: str = Field(pattern=r"^[0-9a-f]+$")
    kind: CertKind
    subject: str
    dns_names: list[str] = Field(default_factory=list)
    ip_addresses: list[str] = Field(default_factory=list)
    not_before: datetime
    not_after: datetime
    sha256: str
    revoked_at: datetime | None = None
    revocation_reason: RevocationReason | None = None

    def is_active(self, now: datetime) -> bool:
        return self.revoked_at is None and self.not_after > now


class CaIndex(BaseModel):
    format_version: Literal[1] = CA_INDEX_FORMAT_VERSION
    crl_number: int = Field(0, ge=0)
    certs: list[IssuedCert] = Field(default_factory=list)


def _cert_sha256(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex()


def _validate_dns_names(names: list[str]) -> list[str]:
    for name in names:
        if not DNS_NAME_PATTERN.fullmatch(name):
            raise ToolError(f"invalid DNS name: {name!r}")
    return names


def _validate_ips(ips: list[str]) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(ip) for ip in ips]
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _leaf_key_usage() -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )


def _ca_key_usage() -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )


def create_tls_request(common_name: str, out_dir: Path) -> Path:
    """On the machine that will use the cert: make a P-256 key (0600) and a CSR for the CA."""
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    csr_path = out_dir / TLS_CSR_FILE
    if csr_path.exists():
        raise ToolError(f"{csr_path} already exists; refusing to overwrite")
    write_private_new(out_dir / TLS_KEY_FILE, key_pem)
    write_new(csr_path, csr.public_bytes(serialization.Encoding.PEM))
    return csr_path


class CertificateAuthority:
    def __init__(
        self,
        ca_dir: Path,
        settings: ToolSettings,
        key: ec.EllipticCurvePrivateKey,
        cert: x509.Certificate,
        index: CaIndex,
    ) -> None:
        self.ca_dir = ca_dir
        self.settings = settings
        self.key = key
        self.cert = cert
        self.index = index

    # ---- lifecycle -------------------------------------------------------------------

    @classmethod
    def initialize(cls, ca_dir: Path, settings: ToolSettings) -> "CertificateAuthority":
        """Create a new CA in an empty or missing directory."""
        if (ca_dir / CA_KEY_FILE).exists() or (ca_dir / CA_CERT_FILE).exists():
            raise ToolError(f"a CA already exists in {ca_dir}; refusing to overwrite")
        ensure_private_dir(ca_dir)

        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, settings.CA_COMMON_NAME)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - CLOCK_SKEW_ALLOWANCE)
            .not_valid_after(now + timedelta(days=settings.CA_VALIDITY_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_ca_key_usage(), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False
            )
            .sign(key, hashes.SHA256())
        )
        key_pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        write_private_new(ca_dir / CA_KEY_FILE, key_pem)
        write_new(ca_dir / CA_CERT_FILE, cert.public_bytes(serialization.Encoding.PEM))
        ca = cls(ca_dir, settings, key, cert, CaIndex())
        ca.write_crl()
        return ca

    @classmethod
    def open(cls, ca_dir: Path, settings: ToolSettings) -> "CertificateAuthority":
        key = serialization.load_pem_private_key(read_private(ca_dir / CA_KEY_FILE), None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ToolError("CA key is not an EC key")
        cert_path = ca_dir / CA_CERT_FILE
        index_path = ca_dir / CA_INDEX_FILE
        if not cert_path.is_file() or not index_path.is_file():
            raise ToolError(f"{ca_dir} is not a complete CA directory")
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        index = CaIndex.model_validate_json(index_path.read_bytes())
        return cls(ca_dir, settings, key, cert, index)

    # ---- issuing ---------------------------------------------------------------------

    def sign_csr(
        self,
        csr_pem: bytes,
        kind: CertKind,
        subject: str,
        dns_names: list[str] | None = None,
        ip_addresses: list[str] | None = None,
        replace: bool = False,
    ) -> tuple[bytes, IssuedCert]:
        """Issue a cert for the key in `csr_pem`. Subject, SANs and usage come from the CA.

        Refuses if an active cert of the same kind already exists for the subject, unless
        `replace` is set, in which case the old ones are revoked as superseded.
        """
        dns_names = _validate_dns_names(dns_names or [])
        ips = _validate_ips(ip_addresses or [])
        public_key = self._load_csr_public_key(csr_pem)

        if kind is CertKind.LAB_CLIENT:
            validate_lab_id(subject)
            if dns_names or ips:
                raise ToolError("lab_client certs take no DNS names or IP addresses")
            sans: list[x509.GeneralName] = [
                x509.UniformResourceIdentifier(f"{LAB_URI_PREFIX}{subject}")
            ]
            usage = ExtendedKeyUsageOID.CLIENT_AUTH
        else:
            if not subject.strip():
                raise ToolError("server certs need a name")
            if not dns_names and not ips:
                raise ToolError("server certs need at least one --dns or --ip")
            sans = [x509.DNSName(n) for n in dns_names] + [x509.IPAddress(ip) for ip in ips]
            usage = ExtendedKeyUsageOID.SERVER_AUTH

        now = datetime.now(UTC)
        existing = self._active(kind, subject, now)
        if existing and not replace:
            serials = ", ".join(c.serial for c in existing)
            raise ToolError(
                f"an active {kind.value} cert for {subject!r} exists (serial {serials}); "
                "pass --replace to supersede it"
            )

        not_after = min(
            now + timedelta(days=self.settings.LEAF_VALIDITY_DAYS), self.cert.not_valid_after_utc
        )
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
            .issuer_name(self.cert.subject)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - CLOCK_SKEW_ALLOWANCE)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_leaf_key_usage(), critical=True)
            .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False
            )
            .sign(self.key, hashes.SHA256())
        )
        cert_pem = cert.public_bytes(serialization.Encoding.PEM)
        record = IssuedCert(
            serial=format(cert.serial_number, "x"),
            kind=kind,
            subject=subject,
            dns_names=dns_names,
            ip_addresses=[str(ip) for ip in ips],
            not_before=cert.not_valid_before_utc,
            not_after=cert.not_valid_after_utc,
            sha256=_cert_sha256(cert),
        )

        write_new(self.ca_dir / ISSUED_DIR / f"{record.serial}.pem", cert_pem)
        for old in existing:
            self._mark_revoked(old, RevocationReason.SUPERSEDED, now)
        self.index.certs.append(record)
        if existing:
            self.write_crl()  # saves the index too
        else:
            self._save_index()
        return cert_pem, record

    @staticmethod
    def _load_csr_public_key(csr_pem: bytes) -> ec.EllipticCurvePublicKey:
        try:
            csr = x509.load_pem_x509_csr(csr_pem)
        except ValueError as exc:
            raise ToolError("not a valid PEM certificate request") from exc
        if not csr.is_signature_valid:
            raise ToolError("certificate request signature is invalid")
        key = csr.public_key()
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(
            key.curve, ec.SECP256R1
        ):
            raise ToolError("certificate request must use an EC P-256 key")
        return key

    # ---- revocation ------------------------------------------------------------------

    def revoke(self, serial: str, reason: RevocationReason) -> IssuedCert:
        """Revoke one cert by serial. Revoking an already revoked cert is a no-op."""
        serial = serial.lower().removeprefix("0x")
        record = next((c for c in self.index.certs if c.serial == serial), None)
        if record is None:
            raise ToolError(f"no cert with serial {serial} was issued by this CA")
        if record.revoked_at is None:
            self._mark_revoked(record, reason, datetime.now(UTC))
            self.write_crl()
        return record

    def revoke_subject(self, kind: CertKind, subject: str, reason: RevocationReason) -> list[str]:
        """Revoke every active cert of `kind` for `subject` (e.g. a lost lab master)."""
        now = datetime.now(UTC)
        active = self._active(kind, subject, now)
        for record in active:
            self._mark_revoked(record, reason, now)
        if active:
            self.write_crl()
        return [c.serial for c in active]

    def write_crl(self) -> Path:
        """(Re)publish the CRL. Run it again before it expires: an expired CRL fails closed."""
        now = datetime.now(UTC)
        self.index.crl_number += 1
        builder = (
            x509.CertificateRevocationListBuilder()
            .issuer_name(self.cert.subject)
            .last_update(now)
            .next_update(now + timedelta(days=self.settings.CRL_VALIDITY_DAYS))
            .add_extension(x509.CRLNumber(self.index.crl_number), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False
            )
        )
        for record in self.index.certs:
            if record.revoked_at is None or record.revocation_reason is None:
                continue
            revoked = (
                x509.RevokedCertificateBuilder()
                .serial_number(int(record.serial, 16))
                .revocation_date(record.revoked_at)
                .add_extension(x509.CRLReason(_REASON_FLAGS[record.revocation_reason]), False)
                .build()
            )
            builder = builder.add_revoked_certificate(revoked)
        crl = builder.sign(self.key, hashes.SHA256())
        path = self.ca_dir / CRL_FILE
        write_atomic(path, crl.public_bytes(serialization.Encoding.PEM))
        self._save_index()
        return path

    # ---- helpers ---------------------------------------------------------------------

    def list_certs(self) -> list[IssuedCert]:
        return list(self.index.certs)

    def _active(self, kind: CertKind, subject: str, now: datetime) -> list[IssuedCert]:
        return [
            c
            for c in self.index.certs
            if c.kind is kind and c.subject == subject and c.is_active(now)
        ]

    @staticmethod
    def _mark_revoked(record: IssuedCert, reason: RevocationReason, now: datetime) -> None:
        record.revoked_at = now
        record.revocation_reason = reason

    def _save_index(self) -> None:
        self.ca_dir.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
        write_atomic(self.ca_dir / CA_INDEX_FILE, self.index.model_dump_json(indent=2).encode())
