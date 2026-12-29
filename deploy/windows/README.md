# Prepare a Windows server for Snoomp

Snoomp checks a Windows server through WinRM. Do these steps once on each server, in PowerShell as administrator.
The monitoring account does not have to be an administrator.

## 1. Make the account

For a domain account, skip this step.

```powershell
New-LocalUser -Name snoomp -Password (Read-Host -AsSecureString 'Password') -PasswordNeverExpires
```

## 2. Open WinRM over HTTPS

Skip this step if the server already has an HTTPS listener (`winrm enumerate winrm/config/listener`).

```powershell
Enable-PSRemoting -SkipNetworkProfileCheck -Force
$cert = New-SelfSignedCertificate -DnsName $env:COMPUTERNAME -CertStoreLocation Cert:\LocalMachine\My
New-Item WSMan:\localhost\Listener -Transport HTTPS -Address * -CertificateThumbPrint $cert.Thumbprint -Force
New-NetFirewallRule -DisplayName 'WinRM HTTPS (Snoomp)' -Direction Inbound -Protocol TCP -LocalPort 5986 -RemoteAddress 192.0.2.10 -Action Allow
```

Replace `192.0.2.10` with the address of your Snoomp server. With a self-signed certificate, select
**Ignore TLS certificate errors** on the monitor. Snoomp then cannot tell if another machine answers in place of the
server, so use a certificate from your certificate authority where you can.

## 3. Give the account its rights

Copy `grant-snoomp-access.ps1` to the server. Name the services that the monitor will watch, by their service name
(`Get-Service` shows it in the column `Name`). Use `-WhatIf` first to see the changes without making them.

```powershell
powershell -ExecutionPolicy Bypass -File .\grant-snoomp-access.ps1 -Account .\snoomp -Services "W32Time,Spooler" -WhatIf
powershell -ExecutionPolicy Bypass -File .\grant-snoomp-access.ps1 -Account .\snoomp -Services "W32Time,Spooler"
```

Without `-Services`, the account can list services but Snoomp shows each service that it cannot read as `NotFound`.
Run the script again when you add a service to the monitor, or after an update or a reinstall resets its permissions.

## 4. Add the monitor

In Snoomp, add a monitor of the type **Windows Server (WinRM / WMI)**. Enter the account, and the same service names in
**Windows Services to monitor**. A named SQL Server instance has a `$` in its service name: write it in single
quotes in step 3, such as `-Services 'W32Time,MSSQL$PROD'`, or PowerShell reads `$PROD` as a variable.

## Undo

```powershell
powershell -ExecutionPolicy Bypass -File .\grant-snoomp-access.ps1 -Account .\snoomp -Undo
```

This removes what the script added for the account. The permissions from before each change are also kept in
`C:\ProgramData\Snoomp\before.txt`.

## Problems

| Snoomp shows | Cause |
| --- | --- |
| `NotFound` for a service that runs | The account has no right to read it. Run step 3 with its name. |
| No Windows Services section | The monitor has no service names. |
| Sign-in or connection error | Wrong account or password, no HTTPS listener, or the firewall blocks port 5986. |
