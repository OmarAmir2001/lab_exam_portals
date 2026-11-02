# Break-it checklist

Things a student, a curious outsider or a failure might do to an exam, how each was attempted,
and what happened. **Server side** attempts are automated tests: they run with every change
(`scripts/check.sh`) and were last run on **2026-10-24**: all held. **PC side** attempts need a
real lab PC and are **pending the one-PC trial** ([LOCKDOWN.md](LOCKDOWN.md#one-pc-trial)).

Result key: **Held** = the attempt failed as it should. **Pending** = not yet attempted.

## Server side (attempted, automated)

| # | Attempt | Result | Evidence (test) |
|---|---|---|---|
| S1 | A PC that isn't one of the lab's PCs uses the portal | Held: refused (`wrong_seat`) | `tests/master/test_portal_and_timer.py::test_unknown_pcs_are_refused`, `tests/master/test_lab_pcs.py::test_a_pc_off_the_lab_network_is_refused_and_not_recorded` |
| S1b | A student's own laptop plugged into the lab network | Held: it waits for approval, gets nothing | `tests/master/test_lab_pcs.py::test_a_new_pc_on_the_lab_network_waits_for_approval` |
| S2 | A PC claims to be another seat with `X-Forwarded-For`, `X-Real-IP` or `Forwarded` | Held: still its own seat | `tests/master/test_break_it.py::test_a_forwarded_address_header_does_not_make_a_pc_another_seat` |
| S3 | Read the answer keys from the paper the kiosk receives | Held: no key in the paper or the package | `test_break_it.py::test_the_paper_carries_no_answer_keys`, `tests/exam_core/test_package.py::test_no_answer_keys_or_wave_codes_in_the_file` |
| S4 | Answer a question that isn't on my paper (another student's) | Held: refused (`unknown_question`) | `test_break_it.py::test_answering_a_question_from_someone_elses_paper_is_refused` |
| S5 | Answer with option IDs from another question | Held: refused (`invalid_answer`) | same test |
| S6 | Change answers after submitting | Held: refused | `test_break_it.py::test_changing_answers_after_submitting_or_after_time_is_refused` |
| S7 | Edit the kiosk's timer and keep writing after the deadline | Held: refused after the grace seconds; the session locks | same test; `test_portal_and_timer.py::test_answers_timer_grace_and_lock` |
| S8 | Change the master PC's clock to get more time (backwards or forwards) | Held: no extra time | `test_portal_and_timer.py::test_changing_the_system_clock_gives_no_extra_time`; `tests/integration/test_simulation.py` (2-hour jump mid-wave) |
| S9 | Crash or restart the master mid-wave to get more time or a new paper | Held: same paper, same deadline, nothing lost | `test_portal_and_timer.py::test_restart_mid_wave_loses_nothing_and_clock_set_back_gives_nothing`; `test_simulation.py` |
| S10 | Re-send an old answer to overwrite a newer one | Held: ignored (`stale`) | `test_simulation.py` (every student, 138 runs) |
| S11 | Oversized or malformed answers | Held: refused, the session unharmed | `test_break_it.py::test_an_oversized_or_malformed_answer_is_refused_without_harm` |
| S12 | Freeze the PC so it never "times out" | Held: the master locks it at the deadline itself | `test_portal_and_timer.py::test_a_frozen_pc_is_locked_by_the_sweep` |
| S13 | See another student's question pictures | Held: only the seat whose paper uses them, only while writing | `tests/master/test_portal_contract.py::test_a_student_sees_only_their_own_papers_pictures` |
| S14 | Use the proctor screen from a student PC | Held: refused (address allowlist), forms need a CSRF token and same origin | `tests/master/test_admin.py` |
| S15 | Open a wave with a guessed or wrong code | Held: refused; codes are 80-bit random, stretched with Argon2id | `tests/exam_core/test_wavecode.py`, `test_package.py::test_wave_code_is_per_wave_and_typed_forms_work` |
| S16 | Use a copied, tampered, expired, replayed or other lab's package | Held: rejected | `test_package.py` (tampered, foreign, expired, weak KDF), `tests/master/test_packages_and_waves.py` (replay) |
| S17 | Forge or tamper with results, or file them under another exam, package or wave | Held: rejected | `tests/exam_core/test_results.py::test_rejections`; `tests/integration/test_results_marking.py::test_results_for_a_package_or_wave_never_issued_to_the_lab_are_refused` |
| S18 | Send the same results twice / different results for the same wave | Held: stored once, same receipt / refused | `tests/integration/test_master_distributor.py::test_full_loop_over_the_network` |
| S19 | Pull another lab's package, or sync without a valid certificate, signature or fresh nonce | Held: refused | `tests/distributor/test_sync_api.py` |
| S20 | Cut the network during and after a wave | Held: the wave runs; results wait in the outbox and arrive later | `test_simulation.py`; `test_master_distributor.py::test_results_wait_in_the_outbox_while_the_link_is_down` |
| S21 | Script injection through question text or names | Held: shown as text | `tests/distributor/test_web_banks.py` (report and preview escape `<script>`); kiosk renders text only (guard rail forbids raw HTML) |
| S22 | A doctor opens another doctor's subject or results | Held: not found (404) | `tests/distributor/test_web_banks.py`, `tests/integration/test_results_marking.py::test_only_owners_and_the_coordinator_see_results` |
| S23 | Guess a coordinator's password through a stolen session | Held: the password check shares the sign-in lockout and ends the session | `tests/distributor/test_web_confirm.py::test_too_many_wrong_passwords_end_the_session` |
| S24 | Delete a question or exam that marks depend on | Held: refused (also by the database) | `tests/distributor/test_lifecycle.py` |
| S25 | A spreadsheet that unpacks to gigabytes, or has macros (questions or rosters) | Held: refused before opening | `tests/exam_core/test_spreadsheet.py`, `tests/distributor/test_exams_packages.py::test_roster_files_get_the_same_container_checks_as_question_files` |
| S27 | Guess a student's exam password at a PC (one ID many passwords, or one PC many IDs) | Held: locked out after a few tries per ID and per PC; unknown ID and wrong password look the same | `tests/master/test_sign_in.py::test_guessing_is_stopped_and_the_proctor_can_still_check_in`, `::test_wrong_password_unknown_id_and_bad_id_look_the_same` |
| S28 | Sign in as a student already writing at another PC, or take a PC someone is using | Held: refused (`already_signed_in`, `seat_taken`) | `test_sign_in.py::test_one_student_one_pc` |
| S29 | Read students' passwords from a package or the distributor's logs | Held: packages carry Argon2id hashes only; passwords from the roster source are never stored readable; the coordinator's download is password-checked and audited | `tests/distributor/test_exams_packages.py::test_students_get_exam_passwords_that_travel_only_as_hashes` |
| S30 | Get students' passwords from the lab master (proctor screen, portal, results file) | Held: the master has only hashes and offers no page, download or field for them | `tests/master/test_sign_in.py::test_the_master_never_shows_or_sends_students_passwords` |
| S31 | Use the proctor screen without signing in, with a forged token, or after signing out | Held: sign-in required; forged, expired or ended sessions refused | `tests/master/test_proctors.py` |
| S32 | Guess a proctor's password | Held: same answer for unknown user and wrong password; lockout per username and per address | `test_proctors.py::test_wrong_username_and_password_look_the_same_and_guessing_is_locked` |
| S33 | Submit a proctor form with another session's form token, or redirect sign-in to another site | Held: refused / only our own paths | `test_proctors.py` |
| S34 | Act for a student from another browser at the same PC address (spoofed or a second device) | Held: "sign in again", no student data; exam calls refused | `tests/master/test_seat_access.py` |
| S35 | Reuse a student's old token after a seat move, or carry it to another PC | Held: refused (seat and version in the token) | `test_seat_access.py::test_moving_or_reconnecting_rebinds_at_the_seat` |
| S36 | Keep using a distributor sign-in after access is removed, or reuse a stolen refresh token | Held: ended at once; a reused refresh token ends the whole session (audited) | `tests/distributor/test_web_auth.py` |
| S37 | Tokens with `alg: none`, another secret, audience or issuer, or tampered | Held: refused | `tests/exam_core/test_tokens.py` |
| S26 | The kiosk loads anything from the internet | Held: no external URL in the built kiosk (checked at every build); CSP `'self'` only | `apps/kiosk/scripts/verify-build.mjs`; headless browser run (no request off the master) |

## PC side (pending the one-PC trial)

Attempt each on a lab PC signed in as `exam`, in exam mode. Write the result and the date.

| # | Attempt | Expected | Result |
|---|---|---|---|
| P1 | Alt+Tab, Alt+Esc, Win key, Win+R, Win+D, Win+E | Nothing but Edge | Pending |
| P2 | Alt+F4 / closing Edge | Edge reopens within seconds | Pending |
| P3 | Ctrl+Shift+Esc, Ctrl+Alt+Del → Task Manager | Task Manager disabled | Pending |
| P4 | Ctrl+Alt+Del → Lock / Switch user / Change password | Not offered (Sign out is: see LOCKDOWN §4) | Pending |
| P5 | F12, Ctrl+Shift+I, right-click → Inspect | Dev tools blocked | Pending |
| P6 | Ctrl+N, Ctrl+Shift+N (InPrivate), Ctrl+T, typing an address | No other site opens; InPrivate disabled | Pending |
| P7 | Ctrl+P (print), Ctrl+S (save), drag a file into the window | Blocked | Pending |
| P8 | Plug in a USB stick | Not mounted (exam mode) | Pending |
| P9 | Open the Edge sidebar / Copilot, translate the page | Not available | Pending |
| P10 | Reach the internet (another site, `ping 8.8.8.8` if anything runs) | Unreachable | Pending |
| P11 | Pull the network cable mid-exam, plug it back | Kiosk shows "kept on this PC, retrying", then saves | Pending |
| P12 | Reboot the PC mid-exam | Back in the kiosk after sign-in; same paper and remaining time | Pending |
| P13 | After `Reset-ExamPC.ps1`, look for the previous student's traces | None (no history, kiosk shows Welcome) | Pending |
| P14 | Boot from a USB stick | Blocked by BIOS/UEFI password and boot order | Pending |
| P15 | Safe Exam Browser with a local `.seb` file, no internet (brief's open question) | Record whether it works | Pending |
