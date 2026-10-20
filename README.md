# Lab Exam System

Secure midterm exams in offline computer labs. A central **distributor** prepares sealed exam
packages and grades results; a **lab master** in each lab runs the exam in waves for the
**student portal** PCs and uploads sealed results. The master always calls out, so nothing can
connect into a lab.

## Layout

```
packages/exam_core/   shared models, grading, crypto helpers, file formats (no web/DB code)
tools/                exam-tools CLI: keys, enrollment, private CA, sample data
tests/                pytest suite
scripts/check.sh      CI-style gate (lockfile, format, lint, tests)
```

The distributor (`apps/distributor`), master (`apps/master`) and portal (`apps/portal`) are added
in later phases.

## Develop

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13.

```bash
uv sync
scripts/check.sh
```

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
exam-tools enroll add --registry var/distributor/registry.json --bundle public.json \
    --signing-fingerprint XXXX-... --encryption-fingerprint YYYY-...
```

**Lost or stolen master:** revoke both its certificate and its enrollment, then copy the new
`crl.pem` to the distributor.

```bash
exam-tools ca revoke --dir var/ca --lab-id lab-2305
exam-tools enroll revoke --registry var/distributor/registry.json --lab-id lab-2305
```

The CRL expires after 30 days (`EXAM_TOOLS_CRL_VALIDITY_DAYS`). An expired CRL makes the
distributor refuse **every** lab, so refresh it regularly with `exam-tools ca crl --dir var/ca`.

**Sample data:** `exam-tools sample-bank --out var/sample_bank.json` writes a synthetic bank
(JSON, answer keys included). `--xlsx-subject CS101 --out var/cs101.xlsx` writes the same
questions as a filled upload template. Never commit either.

## Question bank (`exam_core`)

- `exam_core.questions`: the question-type registry (`mcq`, `true_false`, `word_bank`). Each
  type module holds its student-facing model, answer-key model, answer model, grader,
  template sheet and row parser. Student-facing models never hold a correct answer.
- `exam_core.spreadsheet`: `build_template(...)` makes the Excel template for chosen types (or
  exports an existing bank to edit). `parse_question_file(...)` returns the accepted drafts,
  one report of every problem (sheet / row / column / message, with stable codes) and a
  workbook of rejected rows to fix.
- `exam_core.images`: validates the images zip (PNG/JPEG/WebP only, no SVG; safe entry
  names; size, count and pixel limits).
- `exam_core.questions.grade(question, key, answer)`: pure scoring; unanswered scores 0.

To add a question type, write one module like `questions/true_false.py` and register it in
`questions/registry.py`. Import-time checks fail if a step is missed.
