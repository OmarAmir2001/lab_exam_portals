# How Momtahan decides who may do what

For lab IT, the exam coordinator and anyone reviewing the system. What each person or machine
proves, how, and what ends their access. The attempts we made against this are in
[BREAK_IT.md](BREAK_IT.md); locking down the lab PCs is in [LOCKDOWN.md](LOCKDOWN.md).

## At a glance

| Who | Where | Proves it with | Session | Ends at once when |
|---|---|---|---|---|
| Doctor, coordinator | Distributor web pages | Username + password (Argon2id; lockout per account and per address) | 15-minute JWT + rotating refresh token, both HttpOnly, Secure, SameSite=Strict cookies | Sign out, *Remove access*, password reset, too many wrong password re-checks |
| Coordinator, sensitive actions | Same | Password re-entered within 5 minutes | (same) | (same) |
| Proctor | Lab master's proctor screen (admin port, only from the proctor station's address) | Username + password from the coordinator's People page (or a local emergency account) | 12-hour JWT naming a session row, HttpOnly, Secure, SameSite=Strict | Sign out, *Remove access* or lab unassigned (on the master's next sync) |
| Student | Lab PC's kiosk (portal port, only from approved lab PCs) | Student ID + exam password, or the proctor checks them in | JWT naming their exam session, bound to one browser | Signing in again elsewhere at the same seat, the proctor moving or reconnecting them |
| Lab master | Distributor sync API (internet-facing, mutual TLS) | TLS client certificate from our CA **and** every request signed with the lab's enrolled Ed25519 key, single-use nonce, clock window | none (each request stands alone) | Revoking the lab's enrollment or certificate |

## JWT details

- **Library and algorithm:** PyJWT, HS256 only (the algorithm is pinned; `none` and others are
  refused). Each service signs and checks its own tokens, so no key is shared between services.
- **Required claims:** issuer, audience, subject, issued-at, expiry, token ID. Audiences keep
  tokens from crossing over: `distributor-web`, `proctor`, `student`.
- **Secrets:** the distributor's is the `DISTRIBUTOR_JWT_SECRET` setting (at least 43 random
  characters). Each master's is `DATA_DIR/token-secret.key`, 32 random bytes made on the first
  start, readable only by the master's user (startup refuses a group- or world-readable file).
  Changing a secret signs everyone out of that service.
- **A token never stands alone.** It names a server-side session (`sid`), and every request also
  checks that the session still exists and the account is still active. That is what makes sign
  out and *Remove access* immediate, even though tokens themselves can't be withdrawn.
- **Cookies, not page storage.** HttpOnly so no script on the page can read them; SameSite=Strict
  so no other site can send them; Secure so they only travel over HTTPS (switch off only for a
  plain-http demo: `DISTRIBUTOR_SESSION_COOKIE_SECURE`, `MASTER_PROCTOR_COOKIE_SECURE`,
  `MASTER_PORTAL_COOKIE_SECURE`). Forms also carry the session's own CSRF token.

### Distributor: refresh tokens

The 15-minute access JWT is renewed by a refresh token (random, stored only as a SHA-256 hash).
Every renewal issues a new refresh token. If an *old* one is used again more than 30 seconds
later, only a copy can be doing it: the whole session ends and the audit log records
`refresh_token_reused`.

### Lab master: proctors

The master downloads its proctors (usernames, names, Argon2id hashes; never passwords) over the
signed sync API. The list replaces the synced accounts as a whole; removed accounts and changed
passwords end those proctors' sessions on the master. Syncs pause while a wave runs, so a change
made during a wave reaches the lab after it. Lab IT can add a local emergency account with
`lab-master-admin proctor add`; syncs never remove it, so remove it when it's no longer needed.
Every event a proctor causes records their username, and the sealed results carry the events.

### Lab master: students

A lab PC is identified by its network address and must be approved on the Lab PCs page. That
alone is weak on a shared network, so each exam session is also bound to one browser:

- Signing in at the PC (ID + exam password) binds the session to that browser.
- A student checked in by the proctor is bound by the first request from that seat's PC.
- Every call that reads or changes the exam (start, paper, answers, time, submit, pictures) needs
  the token. A browser without it sees only "Sign in again" (no name, no exam).
- Moving a student to another seat, or *reconnecting* (moving them to the same seat), makes the
  old token useless; the PC at the seat binds on its next request.
- Answers the kiosk couldn't save while it had to sign in again stay on the PC and are sent
  once the student is back.

## Backups

Database backups leave the servers, so each archive is encrypted to restore keys whose private
halves are kept offline, and signed by the service that made it; restores check the signature
before decrypting anything. Details: [BACKUPS.md](BACKUPS.md).

## Not covered by tokens (by design)

- **Master ↔ distributor:** mutual TLS plus per-request Ed25519 signatures and single-use nonces
  bind each request to the lab's certificate and enrolled key. A bearer token would be weaker:
  whoever copied it could use it from anywhere until it expired.
- **What a student does on the PC itself** (switching apps, USB, the network): the lockdown in
  LOCKDOWN.md and the proctors.
