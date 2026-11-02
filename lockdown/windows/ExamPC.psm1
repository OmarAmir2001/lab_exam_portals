# Shared helpers for the Momtahan lab PC scripts (Windows PowerShell 5.1 or later).
Set-StrictMode -Version Latest

$script:InstallDir = Join-Path $env:ProgramData 'Momtahan'
$script:FirewallGroup = 'Momtahan exam mode'

function Get-ExamConfig {
    param([string]$Path = (Join-Path $PSScriptRoot 'lab-pc.config.psd1'))
    if (-not (Test-Path -LiteralPath $Path)) { throw "Config not found: $Path" }
    $config = Import-PowerShellDataFile -LiteralPath $Path
    foreach ($key in 'MasterAddress', 'PortalPort', 'UseHttps', 'ExamUser') {
        if (-not $config.ContainsKey($key)) { throw "Config is missing '$key': $Path" }
    }
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse($config.MasterAddress, [ref]$ip)) {
        throw "MasterAddress must be an IP address (no DNS on the exam network): $($config.MasterAddress)"
    }
    if ($config.ExamUser -notmatch '^[A-Za-z0-9_-]{1,20}$') { throw "ExamUser is not a plain account name" }
    return $config
}

function Get-KioskUrl {
    param([hashtable]$Config)
    $scheme = 'http'
    if ($Config.UseHttps) { $scheme = 'https' }
    return '{0}://{1}:{2}/' -f $scheme, $Config.MasterAddress, $Config.PortalPort
}

function Get-EdgePath {
    foreach ($base in ${env:ProgramFiles(x86)}, $env:ProgramFiles) {
        if (-not $base) { continue }
        $candidate = Join-Path $base 'Microsoft\Edge\Application\msedge.exe'
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    throw 'Microsoft Edge was not found'
}

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this from an elevated PowerShell (Run as administrator).'
    }
}

function Get-ExamUserSid {
    param([string]$UserName)
    $user = Get-LocalUser -Name $UserName -ErrorAction SilentlyContinue
    if ($null -eq $user) { return $null }
    return $user.SID.Value
}

function Invoke-InExamHive {
    <#
      Runs $Action with the exam account's registry hive (its HKEY_CURRENT_USER) as the
      argument, e.g. 'Registry::HKEY_USERS\S-1-5-21-...'. Loads NTUSER.DAT when the account
      isn't signed in, and unloads it afterwards. The account must have signed in once.
    #>
    param([string]$UserName, [scriptblock]$Action)
    $sid = Get-ExamUserSid $UserName
    if ($null -eq $sid) { throw "No local account '$UserName'" }
    $loaded = "Registry::HKEY_USERS\$sid"
    if (Test-Path -LiteralPath $loaded) { & $Action $loaded; return }

    $profilePath = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid" -ErrorAction SilentlyContinue).ProfileImagePath
    if (-not $profilePath) {
        throw "'$UserName' has never signed in: sign in once as $UserName, sign out, then run this again."
    }
    $hiveFile = Join-Path $profilePath 'NTUSER.DAT'
    $mount = 'HKU\MomtahanExamHive'
    & reg.exe load $mount $hiveFile | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not load $hiveFile (is $UserName signed in elsewhere?)" }
    try {
        & $Action 'Registry::HKEY_USERS\MomtahanExamHive'
    } finally {
        [gc]::Collect(); [gc]::WaitForPendingFinalizers()  # release handles before unloading
        & reg.exe unload $mount | Out-Null
    }
}

function Set-RegistryValues {
    <# $Values: @{ 'Name' = value } ; ints become DWORD, strings REG_SZ. Creates the key. #>
    param([string]$Key, [hashtable]$Values)
    if (-not (Test-Path -LiteralPath $Key)) { New-Item -Path $Key -Force | Out-Null }
    foreach ($name in $Values.Keys) {
        $value = $Values[$name]
        $type = 'String'
        if ($value -is [int]) { $type = 'DWord' }
        New-ItemProperty -LiteralPath $Key -Name $name -Value $value -PropertyType $type -Force | Out-Null
    }
}

function Set-RegistryList {
    <# Edge list policies: a key with values '1', '2', ... (replaces the whole list). #>
    param([string]$Key, [string[]]$Items)
    if (Test-Path -LiteralPath $Key) { Remove-Item -LiteralPath $Key -Recurse -Force }
    New-Item -Path $Key -Force | Out-Null
    $i = 1
    foreach ($item in $Items) {
        New-ItemProperty -LiteralPath $Key -Name ([string]$i) -Value $item -PropertyType String -Force | Out-Null
        $i++
    }
}

function Write-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = '')
    $mark = 'FAIL'
    $color = 'Red'
    if ($Ok) { $mark = 'PASS'; $color = 'Green' }
    Write-Host ('[{0}] {1}' -f $mark, $Name) -ForegroundColor $color -NoNewline
    if ($Detail) { Write-Host "  ($Detail)" } else { Write-Host '' }
    return $Ok
}

Export-ModuleMember -Function * -Variable InstallDir, FirewallGroup
