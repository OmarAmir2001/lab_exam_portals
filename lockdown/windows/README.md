# Momtahan: Windows lab PC scripts

Windows PowerShell 5.1+ (built into Windows 10/11). Run as administrator. Full procedure, what
each script does and what it can't stop: [docs/LOCKDOWN.md](../../docs/LOCKDOWN.md).

| Script | When |
|---|---|
| `lab-pc.config.psd1` | Edit first: master address and port, HTTPS, CA path, exam account |
| `Install-ExamPC.ps1` | Once per PC (run, sign in once as `exam`, sign out, run again) |
| `Test-ExamPC.ps1` | After installing, and on exam day (exit code 0 = ready) |
| `Set-ExamMode.ps1 -Mode Exam` / `-Mode Teaching` | Before the first wave / after the last |
| `Reset-ExamPC.ps1` | Between waves: signs `exam` out and wipes its browser data |
| `Start-ExamKiosk.ps1` | Not run by hand: the `exam` account's shell (Edge kiosk) |
| `Uninstall-ExamPC.ps1` | Removes everything from a PC |

Every script supports `-WhatIf` (except the self-check), to see what it would change. They are
not yet tried on a lab PC: do the one-PC trial in LOCKDOWN.md first.
