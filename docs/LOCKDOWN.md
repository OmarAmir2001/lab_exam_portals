# Locking down a lab for a Momtahan exam

For lab IT, proctors and the exam coordinator. The lab PCs run **Windows**; the scripts are in
`lockdown/windows/`. The break-it checklist and its results are in [BREAK_IT.md](BREAK_IT.md).

> **Status:** the scripts parse with Windows PowerShell 5.1 and their read-only parts were run on
> Windows 11, but they have **not yet been run on a lab PC**. Do the [one-PC trial](#one-pc-trial)
> before using them on a whole lab.

## How the protection is layered

No single layer is enough; a student at a PC they control can defeat any browser on its own.

1. **The master decides everything.** Time, locking and which questions a student may answer are
   enforced on the lab master. A tampered kiosk gains nothing (see BREAK_IT.md, server side).
2. **The lab network** has no route to the internet. Student PCs reach only the master's portal.
3. **Each PC in exam mode** blocks all outbound traffic except to the master, and USB storage.
4. **The exam account** has no desktop: its only program is Edge in full-screen kiosk mode, which
   can open the master and nothing else.
5. **Procedure:** proctors in the room, ID cards checked at the PCs, PCs wiped between exams.

Who may sign in where, and how sessions end: [SECURITY.md](SECURITY.md).

## 1. The lab network (once, by lab IT)

- Put the lab on its **own network segment** (VLAN or switch) with **no route to the internet**.
- Give the **lab master a fixed IP address** (e.g. `10.23.5.1`); the kiosk uses the address, not a
  name, so the exam network needs no DNS.
- **Student PCs** may reach only the master's **portal port** (e.g. 8443). Block everything else,
  including PC-to-PC traffic if your switch can.
- The **proctor station** reaches the master's **admin port** (e.g. 9443). The master also refuses
  the admin port from any other address (`MASTER_ADMIN_ALLOWED_ADDRESSES`).
- The **master alone** may reach the **distributor** on the institute network, outbound, on the
  sync port. It never needs to accept connections from there.
- Set the master's **lab network** (`MASTER_PC_NETWORKS`), then open the exam screen once on each
  PC and **approve** it on the proctor screen's **Lab PCs** page with the seat number on its desk
  label. Mark broken PCs *out of service*.

## 2. Each lab PC (once, by lab IT)

You need: the `lockdown/windows` folder, our CA certificate `ca.crt` (from the coordinator), and an
administrator account on the PC. Works on Windows 10/11 Pro, Education or Enterprise.

1. Copy `lockdown/windows` to the PC (e.g. `C:\Momtahan\scripts`) and `ca.crt` to `C:\Momtahan\ca.crt`.
2. Edit `lab-pc.config.psd1`: the master's address and portal port, `UseHttps`, the CA path, the
   exam account's name.
3. Open **PowerShell as administrator** in that folder and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\Install-ExamPC.ps1
   ```
   It creates the `exam` account (asks for its password), installs the launcher and trusts the CA.
4. **Sign in once as `exam`**, then sign out (Windows creates its profile). You'll see a normal
   desktop this one time.
5. Run `Install-ExamPC.ps1` again: it locks the `exam` account down (kiosk shell, Edge and Windows
   restrictions). Other accounts on the PC are not changed.
6. Run `.\Test-ExamPC.ps1`: every line should say PASS (the internet check runs in exam mode only).

What the `exam` account gets: no desktop, taskbar or Start menu; Edge full screen on the master,
reopened if closed; no dev tools, downloads, printing, InPrivate, sign-in, sync, extensions, screen
capture or sidebar (Copilot); no Task Manager, Run box, command prompt, registry editor, Win-key
shortcuts, locking or password change.

**If your PCs are Windows Education or Enterprise**, Windows' own *Assigned Access* (single-app
kiosk) or *Shell Launcher* is the stronger, Microsoft-supported way to give the account a single
app; the Edge and network settings above still apply. Tell the developers and we'll adapt the
install script.

## 3. Exam day

**Before the first wave** (each PC, as administrator):
```powershell
.\Set-ExamMode.ps1 -Mode Exam     # network: master only; USB storage blocked
.\Test-ExamPC.ps1                  # all PASS, including "internet NOT reachable"
```
Sign every PC into the `exam` account. Each kiosk shows **Welcome, seat N**: check N matches the
desk label.

**Each wave:** the proctor opens the wave with its code; students sign in at any free PC with their
student ID and exam password and press Start. Proctors check ID cards at the PCs (the password
proves who typed it only as well as students keep it to themselves) and check in by hand anyone
who can't sign in. Everything else is on the proctor screen; see the master README.

**Waves roll:** after the proctor closes a wave (no new starts), the next wave opens and each
PC takes its next student a minute after its own student finishes. The kiosk clears the previous
student's local copies itself, and their answers are already on the master. For a full wipe of a
PC before its next student (recommended between exams, optional within one):
```powershell
.\Reset-ExamPC.ps1    # signs the exam account out and deletes its browser data
```
Then sign the PC into `exam` again. Answers are on the master, not the PC, so
wiping loses nothing. With PowerShell remoting enabled (`Enable-PSRemoting`), lab IT can wipe the
whole lab from one PC:
```powershell
Invoke-Command -ComputerName (Get-Content .\lab-pcs.txt) -FilePath .\Reset-ExamPC.ps1
```

**After the last wave:**
```powershell
.\Set-ExamMode.ps1 -Mode Teaching
```

**Removing everything** from a PC: `.\Uninstall-ExamPC.ps1` (add `-RemoveCa` to untrust the CA).

## 4. What this does not stop (be honest with proctors)

- **The sign-in screen's Ctrl+Alt+Del menu** stays available. *Sign out* only ends the student's
  own kiosk session: their answers are already on the master and their time keeps running. The
  proctor can sign them back in.
- **Physical access:** booting from a USB stick, or opening the PC. Set a **BIOS/UEFI password**
  and boot only from the internal disk. Lock the cases if you can.
- **Phones, smart watches, notes, a neighbour's screen:** only proctors stop these.
- **A second device** on the lab network: network ports should be in the lab VLAN only, and the
  master serves only PCs approved on its Lab PCs page (a new device waits for approval; anything
  off the lab network is refused).
- **Screen photos** with a phone: proctors.

## 5. Open question: Safe Exam Browser instead of our kiosk scripts?

The brief asks whether the **Safe Exam Browser (SEB) client** can run against our master with no
SEB Server and no LMS, from a locally prepared configuration file, with no internet. **Not tested
yet** (it needs a Windows PC). To test, on one lab PC:

1. Install the SEB client (Windows) from the official site (on a PC with internet, then move the
   installer).
2. With the SEB Config Tool, make a configuration: start URL = the master's portal URL; no quit
   password prompts for students; URL filter allowing only the master; save as a `.seb` file.
3. Disconnect the PC from the internet (lab network only). Open the `.seb` file.
4. Record: does it start without contacting any server? Does the kiosk load and run a full exam
   (start, answer, submit)? Does the master's HTTPS certificate need extra steps? Can the
   student leave it?

If yes, SEB could replace `Start-ExamKiosk.ps1` and the Edge restrictions (the network rules,
exam account and wipe procedure still apply). If not, we keep our scripts. Record the answer in
BREAK_IT.md.

## One-PC trial

Before a whole lab, on one PC, with a test exam on a master:

1. Install (both runs) and `Test-ExamPC.ps1` all PASS.
2. Sign in as `exam`: the kiosk opens full screen on the master; no taskbar or desktop.
3. Close Edge (Alt+F4): it reopens within seconds.
4. Try every item in BREAK_IT.md's "PC side" list and record the result there.
5. Run one full exam on that PC: Start, answer, submit; the proctor screen shows it.
6. `Reset-ExamPC.ps1`, sign in again: no trace of the previous session (no history, the kiosk
   shows Welcome).
7. `Set-ExamMode.ps1 -Mode Teaching`: the PC is normal again for other accounts.
8. Note anything that behaved differently and tell the developers (Windows edition and version too).
