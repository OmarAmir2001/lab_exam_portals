#Requires -Version 5.1
<#
.SYNOPSIS
  Prepares one Windows lab PC for Momtahan exams. Run as administrator. Safe to run again.

.DESCRIPTION
  1. Creates the local standard account students use (default 'exam'); asks for its password.
  2. Installs the kiosk launcher in C:\ProgramData\Momtahan (students can read, not change it).
  3. Trusts our private CA (so the master's HTTPS certificate is accepted).
  4. Creates the "exam mode" firewall rules, switched off (Set-ExamMode.ps1 turns them on).
  5. Locks down the exam account only (other accounts on the PC are untouched):
     - its "shell" is the kiosk launcher: no desktop, taskbar or Start menu, just Edge in
       full-screen kiosk mode on the master, reopened if closed;
     - Edge may open the master only; dev tools, downloads, printing, InPrivate, sign-in, sync,
       extensions, screen capture and the sidebar (Copilot) are off;
     - Task Manager, Run, the command prompt, registry tools, Win-key shortcuts, locking and
       changing the password are off.
  Step 5 needs the account to have signed in once: the first run tells you when.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Install-ExamPC.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param([string]$ConfigPath = (Join-Path $PSScriptRoot 'lab-pc.config.psd1'))

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
Assert-Administrator
$config = Get-ExamConfig $ConfigPath
$user = $config.ExamUser
$url = Get-KioskUrl $config

# ---- 1. the exam account ----------------------------------------------------------------------
if ($null -eq (Get-ExamUserSid $user)) {
    Write-Host "Creating the local account '$user' (standard user)."
    $first = Read-Host "Password for '$user'" -AsSecureString
    $second = Read-Host 'Repeat it' -AsSecureString
    $plain1 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($first))
    $plain2 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($second))
    if ($plain1 -ne $plain2) { throw 'The passwords differ.' }
    $plain1 = $null; $plain2 = $null
    if ($PSCmdlet.ShouldProcess($user, 'Create local account')) {
        New-LocalUser -Name $user -Password $first -FullName 'Exam' -Description 'Momtahan exam kiosk' `
            -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires | Out-Null
        Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $user  # Users (any Windows language)
    }
}

# ---- 2. the launcher, where students can't change it ----------------------------------------
if ($PSCmdlet.ShouldProcess($InstallDir, 'Install the kiosk launcher')) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    foreach ($file in 'Start-ExamKiosk.ps1', 'ExamPC.psm1') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $InstallDir -Force
    }
    Copy-Item -LiteralPath $ConfigPath -Destination (Join-Path $InstallDir 'lab-pc.config.psd1') -Force
    # Administrators and SYSTEM: full control; Users: read and run. No inheritance from ProgramData.
    & icacls.exe $InstallDir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed on $InstallDir" }
}

# ---- 3. trust our CA --------------------------------------------------------------------------
if ($config.ContainsKey('CaCertificate') -and $config.CaCertificate) {
    if (-not (Test-Path -LiteralPath $config.CaCertificate)) { throw "CA certificate not found: $($config.CaCertificate)" }
    if ($PSCmdlet.ShouldProcess($config.CaCertificate, 'Trust the Momtahan CA')) {
        Import-Certificate -FilePath $config.CaCertificate -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    }
} elseif ($config.UseHttps) {
    Write-Warning 'UseHttps is on but no CaCertificate is set: the kiosk will refuse the master.'
}

# ---- 4. exam-mode firewall rules (created switched off) ------------------------------------
if ($PSCmdlet.ShouldProcess($FirewallGroup, 'Create firewall rules')) {
    Get-NetFirewallRule -Group $FirewallGroup -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName 'Momtahan: lab master' -Group $FirewallGroup -Direction Outbound `
        -Action Allow -Protocol TCP -RemoteAddress $config.MasterAddress -RemotePort $config.PortalPort `
        -Profile Any -Enabled False | Out-Null
    New-NetFirewallRule -DisplayName 'Momtahan: DHCP' -Group $FirewallGroup -Direction Outbound `
        -Action Allow -Protocol UDP -RemotePort 67 -LocalPort 68 -Profile Any -Enabled False | Out-Null
}

# ---- 5. lock down the exam account ------------------------------------------------------------
$sid = Get-ExamUserSid $user
$profileKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid"
if (-not (Test-Path -LiteralPath $profileKey)) {
    Write-Warning "Next: sign in once as '$user' (so Windows creates its profile), sign out, and run this script again to finish."
    return
}

$edge = Get-EdgePath
$launcher = Join-Path $InstallDir 'Start-ExamKiosk.ps1'
$shell = 'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $launcher
$origin = $url.TrimEnd('/')

if ($PSCmdlet.ShouldProcess($user, 'Apply kiosk shell and restrictions')) {
    Invoke-InExamHive -UserName $user -Action {
        param($hive)
        # The shell: only the kiosk launcher (no Explorer desktop, taskbar or Start menu).
        Set-RegistryValues "$hive\Software\Microsoft\Windows NT\CurrentVersion\Winlogon" @{ Shell = $shell }

        # Edge, for this account only.
        $edgeKey = "$hive\Software\Policies\Microsoft\Edge"
        Set-RegistryValues $edgeKey @{
            DeveloperToolsAvailability   = 2   # never
            DownloadRestrictions         = 3   # block all downloads
            InPrivateModeAvailability    = 1   # disabled
            PrintingEnabled              = 0
            BrowserSignin                = 0
            SyncDisabled                 = 1
            PasswordManagerEnabled       = 0
            AutofillAddressEnabled       = 0
            AutofillCreditCardEnabled    = 0
            BrowserAddProfileEnabled     = 0
            BrowserGuestModeEnabled      = 0
            HideFirstRunExperience       = 1
            TranslateEnabled             = 0
            ScreenCaptureAllowed         = 0
            AllowFileSelectionDialogs    = 0
            HubsSidebarEnabled           = 0   # the sidebar, including Copilot
            EdgeShoppingAssistantEnabled = 0
            KioskDeleteDownloadsOnExit   = 1
        }
        Set-RegistryList "$edgeKey\URLBlocklist" @('*')
        Set-RegistryList "$edgeKey\URLAllowlist" @("$origin/*")
        Set-RegistryList "$edgeKey\ExtensionInstallBlocklist" @('*')

        # Windows, for this account only.
        Set-RegistryValues "$hive\Software\Microsoft\Windows\CurrentVersion\Policies\System" @{
            DisableTaskMgr          = 1
            DisableRegistryTools    = 1
            DisableChangePassword   = 1
            DisableLockWorkstation  = 1
        }
        Set-RegistryValues "$hive\Software\Microsoft\Windows\CurrentVersion\Policies\Explorer" @{
            NoRun     = 1
            NoWinKeys = 1
        }
        Set-RegistryValues "$hive\Software\Policies\Microsoft\Windows\System" @{ DisableCMD = 1 }
    }
}

Write-Host ''
Write-Host "Done. Kiosk address: $url" -ForegroundColor Green
Write-Host "Edge: $edge"
Write-Host 'Next: run Test-ExamPC.ps1, then sign in as the exam account to see the kiosk.'
Write-Host 'On exam day: Set-ExamMode.ps1 -Mode Exam (and -Mode Teaching afterwards).'
