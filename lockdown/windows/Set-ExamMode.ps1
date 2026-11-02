#Requires -Version 5.1
<#
.SYNOPSIS
  Switches a lab PC between exam mode and teaching mode. Run as administrator.

.DESCRIPTION
  Exam mode: all outbound network traffic is blocked except to the lab master's portal (and
  DHCP), for every account on the PC; USB storage is blocked (if BlockUsbStorage is set).
  Teaching mode: back to normal (outbound allowed, USB storage allowed).

  The lab network itself should also block the internet (see docs/LOCKDOWN.md): this is the
  second layer, on the PC.

.EXAMPLE
  .\Set-ExamMode.ps1 -Mode Exam
  .\Set-ExamMode.ps1 -Mode Teaching
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][ValidateSet('Exam', 'Teaching')][string]$Mode,
    [string]$ConfigPath = (Join-Path $PSScriptRoot 'lab-pc.config.psd1')
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ExamPC.psm1') -Force
Assert-Administrator
$config = Get-ExamConfig $ConfigPath

$rules = @(Get-NetFirewallRule -Group $FirewallGroup -ErrorAction SilentlyContinue)
if ($rules.Count -eq 0) { throw 'The exam-mode firewall rules are missing: run Install-ExamPC.ps1 first.' }
$usbKey = 'HKLM:\SYSTEM\CurrentControlSet\Services\USBSTOR'

if ($Mode -eq 'Exam') {
    if ($PSCmdlet.ShouldProcess('this PC', 'Exam mode')) {
        $rules | Enable-NetFirewallRule
        Set-NetFirewallProfile -All -Enabled True -DefaultOutboundAction Block
        if ($config.ContainsKey('BlockUsbStorage') -and $config.BlockUsbStorage) {
            Set-ItemProperty -LiteralPath $usbKey -Name Start -Value 4  # USB storage driver off
        }
    }
    Write-Host "Exam mode: only $($config.MasterAddress):$($config.PortalPort) is reachable." -ForegroundColor Yellow
} else {
    if ($PSCmdlet.ShouldProcess('this PC', 'Teaching mode')) {
        $rules | Disable-NetFirewallRule
        Set-NetFirewallProfile -All -DefaultOutboundAction Allow
        Set-ItemProperty -LiteralPath $usbKey -Name Start -Value 3  # USB storage back to normal
    }
    Write-Host 'Teaching mode: network and USB storage back to normal.' -ForegroundColor Green
}
