#Requires -Version 5.1
<#
.SYNOPSIS
  Removes Momtahan from a lab PC: teaching mode, firewall rules, the exam account and its
  profile, and the launcher. The CA certificate stays trusted unless -RemoveCa is given.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [string]$ConfigPath = (Join-Path $PSScriptRoot 'lab-pc.config.psd1'),
    [switch]$RemoveCa
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
Assert-Administrator
$config = Get-ExamConfig $ConfigPath
$user = $config.ExamUser

if ($PSCmdlet.ShouldProcess('this PC', 'Remove Momtahan')) {
    Get-NetFirewallRule -Group $FirewallGroup -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Set-NetFirewallProfile -All -DefaultOutboundAction Allow
    Set-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\USBSTOR' -Name Start -Value 3

    $sid = Get-ExamUserSid $user
    if ($sid) {
        Get-CimInstance Win32_UserProfile -Filter "SID='$sid'" | Remove-CimInstance
        Remove-LocalUser -SID $sid
    }
    if (Test-Path -LiteralPath $InstallDir) { Remove-Item -LiteralPath $InstallDir -Recurse -Force }
    if ($RemoveCa -and $config.CaCertificate -and (Test-Path -LiteralPath $config.CaCertificate)) {
        $ca = Get-PfxCertificate -FilePath $config.CaCertificate
        Remove-Item -LiteralPath "Cert:\LocalMachine\Root\$($ca.Thumbprint)" -ErrorAction SilentlyContinue
    }
}
Write-Host 'Momtahan removed from this PC.' -ForegroundColor Green
