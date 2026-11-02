# Operations

For IT: setting up keys and certificates, enrolling labs, sample data and simulated students.
Backups are in [BACKUPS.md](BACKUPS.md), monitoring in [MONITORING.md](MONITORING.md), running a lab in
[LOCKDOWN.md](LOCKDOWN.md).

## Operator tools (`uv run exam-tools ...`)

Keep CA directories, private keys and registries outside the repo or under `var/` (gitignored).

**1. Private CA (once, on an offline admin machine)**

```bash
exam-tools ca init --dir var/ca            # ca.key stays offline; ca.crt goes to every master
```

**2. Distributor**

```bash
exam-tools keygen --role distributor --out var/distributor/keys
exam-tools tls-request --name distributor --out var/distributor/tls
exam-tools ca sign --dir var/ca --csr var/distributor/tls/tls.csr --kind server \
    --subject distributor --dns exams.institute.local --out var/distributor/tls/tls.crt
```

**3. Each lab master (keys and TLS key are generated on the master itself)**

```bash
exam-tools keygen --role lab_master --lab-id lab-2305 --out /etc/exam-master/keys
exam-tools tls-request --name lab-2305 --out /etc/exam-master/tls
# carry tls.csr and public.json to the admin; the private files never leave the master
exam-tools ca sign --dir var/ca --csr tls.csr --kind lab_client --subject lab-2305 --out tls.crt
```

**4. Enroll the lab at the distributor (fingerprints read from the master's screen, in person)**

```bash
distributor-admin add-lab --id lab-2305 --name "Lab 2305" --seats 48
distributor-admin enroll-lab --bundle public.json \
    --signing-fingerprint XXXX-... --encryption-fingerprint YYYY-...
```

**Lost or stolen master:** revoke both its certificate and its enrollment, then copy the new
`crl.pem` to the distributor.

```bash
exam-tools ca revoke --dir var/ca --lab-id lab-2305
distributor-admin revoke-lab --id lab-2305
```

The CRL expires after 30 days (`EXAM_TOOLS_CRL_VALIDITY_DAYS`). An expired CRL makes the
distributor refuse **every** lab, so refresh it regularly with `exam-tools ca crl --dir var/ca`.

**Sample data:** `exam-tools sample-bank --out var/sample_bank.json` writes a synthetic bank
(JSON, answer keys included). `--xlsx-subject CS101 --out var/cs101.xlsx` writes the same
questions as a filled upload template. Never commit either.

## Simulated students (`exam-tools simulate-students`)

Many student PCs writing at once against a real master, each from its own address (from a
`lab.yaml`-style seat list)
(open the wave and check students in first). Each behaves like the kiosk, including replayed and
duplicate writes; some can walk away without submitting (`--abandon N`). Prints a per-seat table
and fails if any PC hit a problem.

```bash
exam-tools simulate-students --portal https://10.23.5.1:8443 --lab-config /etc/exam-master/lab.yaml \
    --ca /etc/exam-master/tls/ca.crt --abandon 4
```

The acceptance run (48 seats x 3 waves, crash, clock jumps, link outage, every mark checked) is
`tests/integration/test_simulation.py`.
