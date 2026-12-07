<#
.SYNOPSIS
Produces harmless Windows security events for the Wazuh laboratory acceptance.

.DESCRIPTION
Run on a laboratory Windows computer that has the Wazuh agent installed, in an elevated
PowerShell. Every test is reversible and uses no real credentials or malware:

  FailedLogon  Six failed network logons to this computer with a random, non-existent
               account (Security event 4625). Wazuh groups: authentication_failed; several
               failures in a short time also raise a "multiple logon failures" alert.
  LocalUser    Creates a disabled local account with a random password and deletes it again
               (Security events 4720 and 4726). Wazuh groups: adduser / account_changed.
  Eicar        Writes the EICAR antivirus test file to %TEMP%; Microsoft Defender detects
               and removes it (Defender event 1116/1117). Wazuh only sees this when the agent
               collects the "Microsoft-Windows-Windows Defender/Operational" channel; see
               docs/wazuh.md.

Then look for the alerts in the ALLSAFE panel (Wazuh page, filtered to this device) and in
the Wazuh Dashboard. Alerts usually appear within one minute.

.EXAMPLE
.\scripts\wazuh-test-events.ps1                 # all tests, asks before each one
.\scripts\wazuh-test-events.ps1 -Test FailedLogon -Confirm:$false
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [ValidateSet('FailedLogon', 'LocalUser', 'Eicar')]
    [string[]]$Test = @('FailedLogon', 'LocalUser', 'Eicar')
)
$ErrorActionPreference = 'Stop'

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal $identity).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function New-RandomSecret {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [Convert]::ToBase64String($bytes)
}

if (-not (Test-Administrator)) {
    throw 'Run this script in an elevated (Administrator) PowerShell on a laboratory computer.'
}
$service = Get-Service -Name WazuhSvc -ErrorAction SilentlyContinue
if ($null -eq $service -or $service.Status -ne 'Running') {
    Write-Warning 'The Wazuh agent service (WazuhSvc) is not running; events will not reach Wazuh.'
}
$started = Get-Date
Write-Host "Started $($started.ToString('u')) on $env:COMPUTERNAME"

if ($Test -contains 'FailedLogon' -and $PSCmdlet.ShouldProcess($env:COMPUTERNAME, 'Six failed logons with a non-existent account')) {
    $account = 'allsafe-wazuh-test-' + (Get-Random -Maximum 99999)
    foreach ($attempt in 1..6) {
        # A logon to the local IPC$ share with an unknown account fails and is audited (4625).
        $null = & net.exe use \\127.0.0.1\IPC$ (New-RandomSecret) /user:$account 2>&1
        Start-Sleep -Milliseconds 300
    }
    & net.exe use \\127.0.0.1\IPC$ /delete /y 2>&1 | Out-Null
    Write-Host "FailedLogon: 6 attempts as '$account'. Expect Security 4625 and a Wazuh alert in group 'authentication_failed'."
}

if ($Test -contains 'LocalUser' -and $PSCmdlet.ShouldProcess($env:COMPUTERNAME, 'Create and delete a disabled local test account')) {
    $name = 'allsafe-wz-' + (Get-Random -Maximum 99999)
    $password = ConvertTo-SecureString (New-RandomSecret) -AsPlainText -Force
    New-LocalUser -Name $name -Password $password -Disabled -Description 'ALLSAFE Wazuh acceptance test' | Out-Null
    Start-Sleep -Seconds 2
    Remove-LocalUser -Name $name
    Write-Host "LocalUser: created and deleted '$name'. Expect Security 4720/4726 and Wazuh alerts in groups 'adduser' / 'account_changed'."
}

if ($Test -contains 'Eicar' -and $PSCmdlet.ShouldProcess($env:TEMP, 'Write the EICAR antivirus test file')) {
    # The standard harmless test string, assembled at run time so this script is not flagged.
    $eicar = 'X5O!P%@AP[4\PZX54(P^)7CC)7}$' + 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
    $path = Join-Path $env:TEMP ('allsafe-eicar-' + (Get-Random -Maximum 99999) + '.txt')
    try {
        [IO.File]::WriteAllText($path, $eicar, [Text.Encoding]::ASCII)
    } catch {
        Write-Host 'Eicar: Defender blocked the write (expected on some systems).'
    }
    Start-Sleep -Seconds 5
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        Write-Warning 'Eicar: the file was not removed by Defender; real-time protection may be off.'
    } else {
        Write-Host 'Eicar: Defender removed the test file. Expect Defender event 1116 and, when the channel is collected, a Wazuh alert in group "windows_defender".'
    }
}

Write-Host "Done. Search alerts from $($started.ToString('u')) for agent $env:COMPUTERNAME."
