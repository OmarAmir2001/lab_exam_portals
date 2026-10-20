"""`exam-tools`: operator commands for keys, enrollment, the private CA and sample data."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from exam_core.keys import KeyRole
from pydantic import ValidationError

from exam_tools import ca as ca_mod
from exam_tools import enroll, keygen, sample_bank
from exam_tools.fsutil import ToolError, write_new
from exam_tools.settings import get_settings

EXIT_USAGE_ERROR = 2


def _cmd_keygen(args: argparse.Namespace) -> None:
    public = keygen.generate_keys(KeyRole(args.role), args.lab_id, args.out)
    print(f"keys written to {args.out} ({keygen.PRIVATE_KEYS_FILE} is secret, mode 0600)")
    print(f"owner:                  {public.owner_id}")
    print(f"signing fingerprint:    {public.signing_fingerprint}")
    print(f"encryption fingerprint: {public.encryption_fingerprint}")


def _cmd_tls_request(args: argparse.Namespace) -> None:
    csr = ca_mod.create_tls_request(args.name, args.out)
    print(f"key: {args.out / ca_mod.TLS_KEY_FILE} (secret, mode 0600)")
    print(f"request to send to the CA: {csr}")


def _cmd_ca_init(args: argparse.Namespace) -> None:
    authority = ca_mod.CertificateAuthority.initialize(args.dir, get_settings())
    print(
        f"CA created in {args.dir}; distribute {ca_mod.CA_CERT_FILE}, "
        f"keep {ca_mod.CA_KEY_FILE} offline"
    )
    print(f"CA cert sha256: {authority.cert.fingerprint(ca_mod.hashes.SHA256()).hex()}")


def _cmd_ca_sign(args: argparse.Namespace) -> None:
    authority = ca_mod.CertificateAuthority.open(args.dir, get_settings())
    if not args.csr.is_file():
        raise ToolError(f"{args.csr} not found")
    cert_pem, record = authority.sign_csr(
        args.csr.read_bytes(),
        ca_mod.CertKind(args.kind),
        args.subject,
        dns_names=args.dns,
        ip_addresses=args.ip,
        replace=args.replace,
    )
    write_new(args.out, cert_pem)
    print(f"issued {record.kind.value} cert for {record.subject!r}: serial {record.serial}")
    print(f"valid until {record.not_after.isoformat()}; written to {args.out}")


def _cmd_ca_revoke(args: argparse.Namespace) -> None:
    authority = ca_mod.CertificateAuthority.open(args.dir, get_settings())
    reason = ca_mod.RevocationReason(args.reason)
    if args.serial:
        record = authority.revoke(args.serial, reason)
        print(f"revoked serial {record.serial}")
    else:
        serials = authority.revoke_subject(ca_mod.CertKind.LAB_CLIENT, args.lab_id, reason)
        print(
            f"revoked {len(serials)} cert(s) for lab {args.lab_id!r}: {', '.join(serials) or '-'}"
        )
    print(f"CRL updated: {args.dir / ca_mod.CRL_FILE}; copy it to the distributor")


def _cmd_ca_crl(args: argparse.Namespace) -> None:
    path = ca_mod.CertificateAuthority.open(args.dir, get_settings()).write_crl()
    print(f"CRL refreshed: {path}")


def _cmd_ca_list(args: argparse.Namespace) -> None:
    for c in ca_mod.CertificateAuthority.open(args.dir, get_settings()).list_certs():
        state = f"revoked ({c.revocation_reason})" if c.revoked_at else "active"
        print(
            f"{c.serial}  {c.kind.value:<10}  {c.subject:<24}  "
            f"until {c.not_after:%Y-%m-%d}  {state}"
        )


def _cmd_enroll_add(args: argparse.Namespace) -> None:
    bundle = keygen.load_public_keys(args.bundle)
    entry = enroll.enroll_lab(
        args.registry, bundle, args.signing_fingerprint, args.encryption_fingerprint
    )
    print(f"lab {entry.lab_id!r} enrolled (since {entry.enrolled_at.isoformat()})")


def _cmd_enroll_revoke(args: argparse.Namespace) -> None:
    entry = enroll.revoke_lab(args.registry, args.lab_id)
    print(f"lab {entry.lab_id!r} enrollment revoked at {entry.revoked_at}")
    print("also revoke its TLS cert: exam-tools ca revoke --lab-id ...")


def _cmd_enroll_list(args: argparse.Namespace) -> None:
    for e in enroll.load_registry(args.registry).labs:
        state = f"revoked {e.revoked_at:%Y-%m-%d}" if e.revoked_at else "active"
        print(f"{e.lab_id:<24}  {e.keys.signing_fingerprint}  {state}")


def _cmd_sample_bank(args: argparse.Namespace) -> None:
    if args.xlsx_subject:
        count = sample_bank.write_sample_template(
            args.out, args.xlsx_subject, seed=args.seed, per_chapter=args.per_chapter
        )
    else:
        count = sample_bank.write_sample_bank(
            args.out, seed=args.seed, per_chapter=args.per_chapter
        )
    print(f"{count} synthetic questions (with answer keys) written to {args.out}; do not commit it")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="exam-tools", description=__doc__)
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("keygen", help="generate signing + encryption keys for one party")
    p.add_argument("--role", required=True, choices=[r.value for r in KeyRole])
    p.add_argument("--lab-id", help="required for lab_master")
    p.add_argument("--out", required=True, type=Path, help="directory for private.json/public.json")
    p.set_defaults(func=_cmd_keygen)

    p = sub.add_parser("tls-request", help="make a TLS key and CSR on the machine that will use it")
    p.add_argument(
        "--name", required=True, help="lab ID or server name (the CA decides the subject)"
    )
    p.add_argument("--out", required=True, type=Path)
    p.set_defaults(func=_cmd_tls_request)

    ca_parser = sub.add_parser("ca", help="private certificate authority")
    ca_sub = ca_parser.add_subparsers(required=True)

    p = ca_sub.add_parser("init", help="create a new CA")
    p.add_argument("--dir", required=True, type=Path)
    p.set_defaults(func=_cmd_ca_init)

    p = ca_sub.add_parser("sign", help="issue a cert from a CSR")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--csr", required=True, type=Path)
    p.add_argument("--kind", required=True, choices=[k.value for k in ca_mod.CertKind])
    p.add_argument("--subject", required=True, help="lab ID (lab_client) or server name")
    p.add_argument("--dns", action="append", default=[], help="server DNS name (repeatable)")
    p.add_argument("--ip", action="append", default=[], help="server IP address (repeatable)")
    p.add_argument("--replace", action="store_true", help="supersede an active cert")
    p.add_argument("--out", required=True, type=Path, help="where to write the cert PEM")
    p.set_defaults(func=_cmd_ca_sign)

    p = ca_sub.add_parser("revoke", help="revoke a cert and refresh the CRL")
    p.add_argument("--dir", required=True, type=Path)
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--serial")
    target.add_argument("--lab-id")
    p.add_argument(
        "--reason",
        default=ca_mod.RevocationReason.KEY_COMPROMISE.value,
        choices=[r.value for r in ca_mod.RevocationReason],
    )
    p.set_defaults(func=_cmd_ca_revoke)

    p = ca_sub.add_parser("crl", help="re-publish the CRL (do this before it expires)")
    p.add_argument("--dir", required=True, type=Path)
    p.set_defaults(func=_cmd_ca_crl)

    p = ca_sub.add_parser("list", help="list issued certs")
    p.add_argument("--dir", required=True, type=Path)
    p.set_defaults(func=_cmd_ca_list)

    enroll_parser = sub.add_parser("enroll", help="lab enrollment registry at the distributor")
    enroll_sub = enroll_parser.add_subparsers(required=True)

    p = enroll_sub.add_parser("add", help="enroll a lab after checking fingerprints in person")
    p.add_argument("--registry", required=True, type=Path)
    p.add_argument("--bundle", required=True, type=Path, help="the lab's public.json")
    p.add_argument("--signing-fingerprint", required=True, help="as read from the master's screen")
    p.add_argument(
        "--encryption-fingerprint", required=True, help="as read from the master's screen"
    )
    p.set_defaults(func=_cmd_enroll_add)

    p = enroll_sub.add_parser("revoke", help="revoke a lab's enrollment")
    p.add_argument("--registry", required=True, type=Path)
    p.add_argument("--lab-id", required=True)
    p.set_defaults(func=_cmd_enroll_revoke)

    p = enroll_sub.add_parser("list", help="list enrolled labs")
    p.add_argument("--registry", required=True, type=Path)
    p.set_defaults(func=_cmd_enroll_list)

    p = sub.add_parser("sample-bank", help="write a synthetic question bank (JSON) for development")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=2026)
    p.add_argument("--per-chapter", type=int, default=12)
    p.add_argument(
        "--xlsx-subject",
        choices=sorted(sample_bank.SUBJECTS),
        help="write a filled .xlsx upload for this subject instead of JSON",
    )
    p.set_defaults(func=_cmd_sample_bank)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE_ERROR
    except ValidationError as exc:
        print(f"error: invalid input\n{exc}", file=sys.stderr)
        return EXIT_USAGE_ERROR
    return 0


if __name__ == "__main__":
    sys.exit(main())
