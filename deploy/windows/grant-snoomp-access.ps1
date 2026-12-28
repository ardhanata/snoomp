#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Gives the Snoomp monitoring account the rights that it needs on a Windows server, without making it an administrator.
.DESCRIPTION
  Adds the account to "Remote Management Users", lets it list services, and lets it read the status and settings of the
  services that you name. It cannot start, stop or change them. Run it again after you add a service.
  -Undo removes what this script added for the account, and nothing else.
.EXAMPLE
  .\grant-snoomp-access.ps1 -Account .\snoomp -Services W32Time, Spooler -WhatIf
.EXAMPLE
  .\grant-snoomp-access.ps1 -Account .\snoomp -Undo
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][string]$Account,
    [string[]]$Services = @(),
    [switch]$Undo,
    [string]$StateDir = "$env:ProgramData\Snoomp"
)

$ErrorActionPreference = 'Stop'

$name = $Account -replace '^\.\\', "$env:COMPUTERNAME\"
try {
    $sid = (New-Object Security.Principal.NTAccount($name)).Translate([Security.Principal.SecurityIdentifier]).Value
} catch {
    throw "Windows does not know the account '$name'. Use .\name for a local account, or DOMAIN\name."
}
$state = Join-Path $StateDir "added-$sid.txt"
$group = 'S-1-5-32-580'  # Remote Management Users; the SID is the same in every language

function Get-Sddl([string]$Object) {
    $sddl = ((sc.exe sdshow $Object) -join '').Trim()
    if ($sddl -notlike 'D:*') { throw "Cannot read the permissions of '$Object': $sddl" }
    $sddl
}

function Set-Sddl([string]$Object, [string]$Sddl) {
    $answer = sc.exe sdset $Object $Sddl
    if ($LASTEXITCODE -ne 0) { throw "Cannot set the permissions of '$Object': $($answer -join ' ')" }
}

if ($Undo) {
    if (-not (Test-Path $state)) { Write-Output "Nothing to undo: $state does not exist."; return }
    foreach ($entry in Get-Content $state) {
        if ($entry -eq 'group') {
            if ($PSCmdlet.ShouldProcess('Remote Management Users', "Remove $name")) {
                Remove-LocalGroupMember -SID $group -Member $sid -ErrorAction SilentlyContinue
            }
            continue
        }
        if ($entry -ne 'scmanager' -and -not (Get-Service -Name $entry -ErrorAction SilentlyContinue)) { continue }
        $old = Get-Sddl $entry
        $new = $old -replace "\(A;;[A-Z]+;;;$sid\)", ''
        if ($new -ne $old -and $PSCmdlet.ShouldProcess($entry, "Remove the entry of $name")) { Set-Sddl $entry $new }
    }
    if ($PSCmdlet.ShouldProcess($state, 'Delete the record of changes')) { Remove-Item $state }
    return
}

# "powershell -File" passes "a,b" as one string.
$Services = @($Services | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

# Check all names before the first change.
$missing = @($Services | Where-Object {
    [System.Management.Automation.WildcardPattern]::ContainsWildcardCharacters($_) -or
    -not (Get-Service -Name $_ -ErrorAction SilentlyContinue)
})
if ($missing) { throw "No service with this name: $($missing -join ', '). Nothing was changed." }

if (-not $WhatIfPreference) { New-Item -ItemType Directory -Force $StateDir | Out-Null }

if ($PSCmdlet.ShouldProcess('Remote Management Users', "Add $name")) {
    try {
        Add-LocalGroupMember -SID $group -Member $sid
        Add-Content $state 'group'
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'MemberExists*') { throw }
        Write-Output "Remote Management Users: $name is already a member."
    }
}

# CC LC RP RC: connect and list. CC LC SW LO RC: read the settings and status of one service.
$rights = [ordered]@{ scmanager = 'CCLCRPRC' }
foreach ($service in $Services) { $rights[$service] = 'CCLCSWLORC' }

foreach ($object in $rights.Keys) {
    $old = Get-Sddl $object
    if ($old.Contains(";;;$sid)")) {
        Write-Output "${object}: already has an entry for $name, not changed."
        continue
    }
    # The entry goes at the end of the permission list, which is before the audit list (S:).
    $ace = "(A;;$($rights[$object]);;;$sid)"
    $audit = [regex]::Match($old, 'S:[A-Z_]*(\(|$)')
    $new = if ($audit.Success) { $old.Insert($audit.Index, $ace) } else { $old + $ace }
    if ($PSCmdlet.ShouldProcess($object, "Add $ace")) {
        Add-Content (Join-Path $StateDir 'before.txt') "$(Get-Date -Format s) $object $old"
        Set-Sddl $object $new
        Add-Content $state $object
        Write-Output "${object}: done."
    }
}
