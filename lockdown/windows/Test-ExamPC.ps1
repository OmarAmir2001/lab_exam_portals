#Requires -Version 5.1
<#
.SYNOPSIS
  Checks a lab PC is ready for an exam. Run as administrator. Exit code 0 only if all pass.

.DESCRIPTION
  Account, launcher, kiosk shell and restrictions, Edge policies, the CA, the firewall rules;
  the master's portal reachable; and, in exam mode, the internet NOT reachable.
#>
param([string]$ConfigPath = (Join-Path $PSScriptRoot 'lab-pc.config.psd1'))
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
Assert-Administrator
$config = Get-ExamConfig $ConfigPath
$user = $config.ExamUser
$results = New-Object System.Collections.Generic.List[bool]
function Check([string]$Name, [bool]$Ok, [string]$Detail = '') { $results.Add((Write-Check $Name $Ok $Detail)) }

$sid = Get-ExamUserSid $user
Check "account '$user' exists" ($null -ne $sid)
if ($sid) {
    $admins = @(Get-LocalGroupMember -SID 'S-1-5-32-544' | ForEach-Object { $_.SID.Value })
    Check "'$user' is not an administrator" (-not ($admins -contains $sid))
}
Check 'kiosk launcher installed' (Test-Path -LiteralPath (Join-Path $InstallDir 'Start-ExamKiosk.ps1'))
$acl = & icacls.exe $InstallDir 2>$null | Out-String
Check 'students cannot change the launcher' ($acl -notmatch 'S-1-5-32-545:\(OI\)\(CI\)\(F\)|BUILTIN\\Users:\(OI\)\(CI\)\(F\)|BUILTIN\\Users:\(OI\)\(CI\)\(M\)')
try { $null = Get-EdgePath; Check 'Microsoft Edge installed' $true } catch { Check 'Microsoft Edge installed' $false }

if ($sid) {
    try {
        Invoke-InExamHive -UserName $user -Action {
            param($hive)
            $shell = (Get-ItemProperty "$hive\Software\Microsoft\Windows NT\CurrentVersion\Winlogon" -ErrorAction SilentlyContinue).Shell
            Check 'exam account shell is the kiosk' ([string]$shell -like '*Start-ExamKiosk.ps1*')
            $edge = Get-ItemProperty "$hive\Software\Policies\Microsoft\Edge" -ErrorAction SilentlyContinue
            Check 'Edge: dev tools off' ($null -ne $edge -and $edge.DeveloperToolsAvailability -eq 2)
            Check 'Edge: downloads blocked' ($null -ne $edge -and $edge.DownloadRestrictions -eq 3)
            Check 'Edge: InPrivate off' ($null -ne $edge -and $edge.InPrivateModeAvailability -eq 1)
            $allow = Get-ItemProperty "$hive\Software\Policies\Microsoft\Edge\URLAllowlist" -ErrorAction SilentlyContinue
            Check 'Edge: only the master allowed' ($null -ne $allow -and [string]$allow.'1' -like "*$($config.MasterAddress)*")
            $system = Get-ItemProperty "$hive\Software\Microsoft\Windows\CurrentVersion\Policies\System" -ErrorAction SilentlyContinue
            Check 'Task Manager off for the exam account' ($null -ne $system -and $system.DisableTaskMgr -eq 1)
        }
    } catch {
        Check 'exam account restrictions readable' $false "$_"
    }
}

if ($config.ContainsKey('CaCertificate') -and $config.CaCertificate -and (Test-Path -LiteralPath $config.CaCertificate)) {
    $ca = Get-PfxCertificate -FilePath $config.CaCertificate
    Check 'Momtahan CA trusted' (Test-Path -LiteralPath "Cert:\LocalMachine\Root\$($ca.Thumbprint)")
}

$rules = @(Get-NetFirewallRule -Group $FirewallGroup -ErrorAction SilentlyContinue)
Check 'exam-mode firewall rules present' ($rules.Count -ge 2)
$examMode = ($rules | Where-Object { $_.Enabled -eq 'True' }).Count -gt 0
Write-Host ("Mode: {0}" -f $(if ($examMode) { 'EXAM' } else { 'teaching' }))

$master = Test-NetConnection -ComputerName $config.MasterAddress -Port $config.PortalPort -InformationLevel Quiet -WarningAction SilentlyContinue
Check "lab master reachable ($($config.MasterAddress):$($config.PortalPort))" $master
if ($examMode) {
    $outside = Test-NetConnection -ComputerName '1.1.1.1' -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue
    Check 'internet NOT reachable' (-not $outside)
    $usb = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\USBSTOR').Start
    if ($config.ContainsKey('BlockUsbStorage') -and $config.BlockUsbStorage) { Check 'USB storage blocked' ($usb -eq 4) }
}

$failed = @($results | Where-Object { -not $_ }).Count
Write-Host ''
if ($failed -eq 0) { Write-Host 'Ready.' -ForegroundColor Green; exit 0 }
Write-Host "$failed check(s) failed." -ForegroundColor Red
exit 1
