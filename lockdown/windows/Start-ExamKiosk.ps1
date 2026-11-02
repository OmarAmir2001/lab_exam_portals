#Requires -Version 5.1
<#
.SYNOPSIS
  The exam account's shell: Edge in full-screen kiosk mode on the lab master, reopened if it
  closes. Installed by Install-ExamPC.ps1 into C:\ProgramData\Momtahan (read-only for students).
#>
$ErrorActionPreference = 'Continue'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
$log = Join-Path $env:LOCALAPPDATA 'Momtahan\kiosk.log'
New-Item -ItemType Directory -Path (Split-Path $log) -Force | Out-Null

function Write-Log([string]$Text) {
    Add-Content -LiteralPath $log -Value ('{0:u} {1}' -f (Get-Date), $Text)
}

try {
    $config = Get-ExamConfig (Join-Path $PSScriptRoot 'lab-pc.config.psd1')
    $url = Get-KioskUrl $config
    $edge = Get-EdgePath
} catch {
    Write-Log "cannot start: $_"
    throw
}

$arguments = @(
    '--kiosk', $url,
    '--edge-kiosk-type=fullscreen',
    '--no-first-run'
)
while ($true) {
    Write-Log "starting Edge on $url"
    try {
        $process = Start-Process -FilePath $edge -ArgumentList $arguments -PassThru
        $process.WaitForExit()
        Write-Log "Edge exited with code $($process.ExitCode); reopening"
    } catch {
        Write-Log "Edge failed to start: $_"
    }
    Start-Sleep -Seconds 2  # never a busy loop, even if Edge fails at once
}
