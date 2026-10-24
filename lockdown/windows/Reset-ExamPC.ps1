#Requires -Version 5.1
<#
.SYNOPSIS
  Wipe between waves: signs the exam account out and deletes everything its browser kept.
  Run as administrator on the PC (or remotely: see docs/LOCKDOWN.md).

.DESCRIPTION
  The next student must find no trace of the previous one: Edge's profile (history, cache,
  site storage, including the kiosk's local copy of unsaved answers), downloads and temp files
  of the exam account are deleted. Answers live on the lab master, not on the PC.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param([string]$ConfigPath = (Join-Path $PSScriptRoot 'lab-pc.config.psd1'))
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
Assert-Administrator
$config = Get-ExamConfig $ConfigPath
$user = $config.ExamUser

# 1. sign the exam account out (quser lists sessions; the ID is the number before the state)
$sessions = @(& quser.exe 2>$null | Select-Object -Skip 1 | Where-Object { $_ -match "^\s*>?$([regex]::Escape($user))\s" })
foreach ($line in $sessions) {
    if ($line -match '\s(\d+)\s+\S+\s') {
        $id = $Matches[1]
        if ($PSCmdlet.ShouldProcess("$user (session $id)", 'Sign out')) { & logoff.exe $id }
    }
}
Start-Sleep -Seconds 3

# 2. delete what the browser and the session left behind
$sid = Get-ExamUserSid $user
$profilePath = $null
if ($sid) {
    $profilePath = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid" -ErrorAction SilentlyContinue).ProfileImagePath
}
if (-not $profilePath) { Write-Warning "No profile for '$user': nothing to wipe."; return }

$targets = @(
    'AppData\Local\Microsoft\Edge\User Data',
    'AppData\Local\Temp',
    'Downloads'
)
foreach ($relative in $targets) {
    $path = Join-Path $profilePath $relative
    if (Test-Path -LiteralPath $path) {
        if ($PSCmdlet.ShouldProcess($path, 'Delete contents')) {
            Get-ChildItem -LiteralPath $path -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
$left = @(Get-ChildItem -LiteralPath (Join-Path $profilePath 'AppData\Local\Microsoft\Edge\User Data') -Force -ErrorAction SilentlyContinue)
if ($left.Count -gt 0) {
    Write-Warning "Some browser files are still in use: sign the exam account out and run this again."
    exit 1
}
Write-Host "Wiped: '$user' is signed out and its browser data is gone. Ready for the next wave." -ForegroundColor Green
