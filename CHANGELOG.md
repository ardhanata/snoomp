# Changelog

All notable changes to Snoomp will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Touch screens:** icon buttons are 44 px and the filter chips in the list of monitors are 36 px.
- **Check now:** the status and the newest check pulse once when the result arrives.
- **Monitor type list** in four groups.
- **Setup script for Windows servers** (`deploy/windows`): gives the monitoring account the rights to read Windows services without making it an administrator, with undo and a guide.

### Changed
- **A calmer interface.** Labels, table heads and group names are in normal letters, not in capitals. Status is a dot or a sign and a word.
- **Tags** are one neutral chip with a clear outline, the name in the normal text color, and a dot in the color of the tag. A chosen filter has a check mark, a thicker outline and a bolder name, so you do not need color to see it.
- **Numbers** have the text font with figures of equal width. The code font is for addresses, queries, commands and service names.
- **The page of a database** has no boxes inside the box. The time of each step of a website check shows once for each step, and the slowest one stands out.
- **HCP storage** shows each figure once, in one line. Before, the number of tenants was there three times.
- **The timeline in Cockpit** has no second chart above it. Charts have no color fade below the line.
- **Pause and Resume** show the new state at once. The page goes back if the server does not accept the change.
- **PDF reports** have the look of the pages: no labels in capitals, no boxes and no line under each row. A state is a dot and a word, and the colors also differ when printed in grey. Each figure stands once: the HCP reports list all tenants and buckets, largest first, in place of a separate top five.
- **PDF reports show no port numbers,** not after an address and not in the cause of an outage.
- **The PDF report of HCP storage** shows more than 100% when a quota is exceeded. Before, it stopped at 100%.
- **PDF reports are cleaner and exception-first.** The HCP cluster report shows actual free quota space, drops the internal Access column, uses plain status copy, places the tenant condition list on its own page, and summarizes empty OK tenants and buckets in one line. Fleet reports omit raw host addresses and place incidents and HCP problems ahead of the full monitor list; utilization reports omit disk filesystem type.
- **HCP alerts on Discord** show the storage first: how full the quota is, the space that is left, and the tenant. An alert for a bucket names the bucket and also shows how full its tenant is. The card is shorter on a phone. Before, it had the layout of a server alert, with "Protocol" and "UP -> CRITICAL".
- **The project rules are checked by tests and lint, not by prose.** `backend/tests/test_project_rules.py` checks the role on each endpoint, the fields that hold secrets, the change log for bulk updates, the migrations, the purge of growing tables, the periodic jobs, and that `CHANGELOG.md` is updated for code changes. Unused agent audit files (`anti-slop/`, `skills-lock.json`) were removed. `npm run lint` checks sizes, colours, dates, dialogs, chart animation, the clean-up of timers and direct requests. Problems that were already there are counted in `ui-tests/eslint-suppressions.json`, and the count can only go down.

### Fixed
- **Two alerts for one problem:** a scheduled check and "Check now" that ended together both opened an incident and sent an alert.
- **A check that stops with an error** is recorded as a warning with the reason. Before, the monitor kept its last status and stayed green.
- **New, changed and resumed monitors** are checked at once. Before, the first check came after one whole interval, up to a day, and the monitor showed "down" until then.
- **After a stop of the worker,** old checks that still waited are dropped. Before, all of them ran first and delayed the current ones.
- **Email alerts** arrive when the user name is an email address, when there is more than one recipient, when the password has characters such as `@`, `/` or `#`, and on port 465.
- **The log** no longer says that an alert was delivered when the channel refused it.
- **SSH monitors** stay up when the account may not read one of the mounts. Before, the server showed as down.
- **CPU of SSH monitors** with an interval of more than three minutes is the real CPU use. Before, it was the load average.
- **Windows servers that refuse ping** no longer get a warning for latency: the time of the whole PowerShell run counted as response time.
- **Ping monitors** show the round-trip time also when Snoomp uses the `ping` command. Before, they showed the time of the whole command, about two seconds.
- **Windows services with `$` in the name,** such as `MSSQL$PROD`, can be monitored.
- **Windows drives** that do not report their free space no longer count as full.
- **SNMP and SSH monitors** show "No data" for a CPU, memory or disk figure that the server does not send, for example without `disk /` in `snmpd.conf`. Before, they showed 0% used.
- **SSH monitors** compare the fullest disk with the limits, as Windows monitors do. Before, they used the total of all disks, so a full `/` did not show beside a large empty disk. Snaps, CDs and other read-only images do not count. A server with one almost full disk can start to alert after the update.
- **Redis and MongoDB monitors** show a warning when the server answers but the account may not read its statistics. Before, they showed "down".
- **Scheduled reports:** a report that you send by hand is a test, and the scheduled one still goes out. Before, it skipped that day, and a monthly report skipped the month. "Sent" in the list is the last scheduled report.
- **HTTP monitors with an IPv6 address** work.
- **"Active Error"** goes away when the monitor recovers, without a reload of the page.
- **Slow websites** ("degraded") are in the count of warnings.
- **Edit monitor:** a monitor keeps its shared credential when the list of credentials does not load. Before, saving any change removed it and the checks failed.
- **Edit status page:** saving a page keeps its logo and custom CSS. Before, it deleted them.
- **Edit notification channel:** saving a channel that is off does not turn it on.
- **HCP cluster report:** a scheduled report for an endpoint with one tenant shows its storage. Before, it showed 0 B and 0 tenants.
- **HCP buckets:** when HCP does not answer for one bucket, it keeps its last quota state. Before, it counted as empty, which sent a false recovery for a full bucket.
- **Import:** a monitor that an import turns off no longer keeps an open problem.
- **"Live" in the top bar** shows "Offline" when the live connection is closed.
- **Windows Services:** the column "Startup type" shows the value from the server instead of "n/a".
- **Two periodic jobs** no longer run several times in a row after a pause of the scheduler.
- **README:** the version, the chart library, the data folders and the missing section "Encryption of credentials".

## [1.8.0] - 2026-12-28

### Added
- **Windows Server monitoring via WinRM / CIM-WMI:** agentless HTTPS (port 5986) monitoring using `pypsrp` with `100 - %idle` CPU calculation, memory, logical drives, uptime, Windows Services status alerts, and shared credentials scoped by host and port. Resilient `[wmisearcher]` / `Get-WmiObject` fallback queries with sanitized error surfacing.
- **Scheduled emailed PDF reports:** recurring daily, weekly, and monthly WIB schedules for fleet, executive, monitor, utilization, HCP cluster, and HCP tenant PDFs delivered via verified TLS SMTP with admin-only recipient management and change-log auditing.
- **Custom theme & branding:** preset palettes (`Default`, `NOC Dark`, `Slate`, `Emerald`, `High Contrast`), brand name, safe PNG/WebP logo upload or URL (blocking SVG/CSS/`javascript:`), semantic color tokens with WCAG AA contrast checks, PDF masthead and public status page branding, plus per-user editable themes stored in the browser.
- **Full-page Add / Edit Monitor view:** dedicated `/monitors/new` and `/monitors/:id/edit` routes with a 2-column layout, collapsed optional CSV import, dirty-form confirmation, and sticky Test Connection / Save bar.

### Fixed
- **Sidebar filter layout & counts:** kept the `Group by` dropdown flush inside the sidebar edge and aligned the `All` status count tile with the active tag/search filter.
- **Windows Volumes display:** removed duplicate `C:` / `C:` label fallback when a drive has no volume name.
- **Button contrast:** calibrated preset primary accents so buttons use crisp white text meeting WCAG AA 4.5:1 across dark and light modes.
- **Dialog scrolling:** fixed inner wrapper height so auto-height modals scroll cleanly to the bottom.
- **Tag color saves:** preserved custom theme and branding fields when updating tag colors.
- **Security audit hardening:** closed all reported findings across authentication, secret handling, checkers, worker, reports, HCP, notifications, and deployment scripts (DB migration `0002` + `0003`).

## [1.7.0] - 2026-12-25

### Security
- **Names of HCP tenants and buckets** are examined before Snoomp uses them. A viewer could send a request with the HCP account to another address of the HCP management API.
- **An account change needs the current password.** An open screen is no longer enough to change the password or the reset address.
- **Open pages close** within a minute when the account is disabled, its role changes or its sign-in expires. Before, they continued to receive data. A token of a deleted user no longer works for a new user with the same name.
- **Credentials of monitored systems are encrypted in the database** (AES-256-GCM): passwords, private keys, communities, connection strings, HTTP headers, HCP passwords and webhooks. The master key is a file outside the database and the backups. A value that is copied to another monitor does not open. See "Encryption of credentials" in the README for the first deployment, a rollback and the change of keys.
- **The JSON export has no credentials.** An import keeps those of the same monitor and address. Items without their credentials stay off, and Snoomp names them.
- **Password reset links** are stored as a hash.

### Added
- **Snoomp names the probable cause of a problem** and gives the evidence: the error in plain words, the other checks of the same server, the monitors that failed at the same time, and the CPU, memory and disk just before. Slow answers name the slowest step. When many servers of different systems have a problem at once, Snoomp points to the network between them and itself. It shows on the Cockpit, the Incidents page, the Executive summary, monitor pages and PDF reports. In the window to set a cause it is filled in, and a person confirms or corrects it.
- **90 days** in the Executive summary and its PDF.
- **Users** (Preferences, Users): administrators add people, change roles, stop access and set a temporary password, which the person must replace at the next sign-in. At least one administrator always stays.
- **Change log** (Preferences, Change log): who changed what, when and from which address, with the old and new values, and all sign-ins. Secrets are named but never shown. It has a search, filters and a CSV download, and keeps entries for one year.
- **Shared credentials:** one SSH or SNMP credential for many monitors (Preferences, Credentials). An administrator changes a password in one place. Each credential has a list of permitted addresses, and Snoomp sends it to no other address. Editors can choose a credential for a monitor, but cannot read or change it.
- **Planned maintenance:** checks in this time do not count for the availability on any page or report, and problems send no alerts. A monitor that is still down afterwards is a new problem with its own alert. Maintenance must be entered before it starts; only an administrator can add it later (up to 7 days), with a reason that Snoomp records. Public status pages announce it 14 days ahead.
- **Incidents page:** every problem with its length, cause, note and owner. One action can give the same cause to all problems that began at the same time. The Cockpit, Executive summary, monitor pages and PDF reports show the cause and lead to this page.
- **Daily database backup:** a new `backup` container writes a full backup at 01:00 WIB to `data/backups` and keeps the newest 7 (`SNOOMP_BACKUP_DIR`, `SNOOMP_BACKUP_KEEP`). It stops before the disk is full. Preferences, Backup & Restore shows the last one, and Snoomp sends a warning at 06:00 WIB when a day is missing.
- **Certificates:** one message a day at 08:00 WIB names the HTTPS monitors whose certificate expires in 30 days or less, and again at 7 days. Monitors that ignore certificate errors are not included.
- **HTTP monitors:** the request timeout is a field in the form.

### Changed
- **The database has numbered versions** (Alembic). Snoomp changes an older database at its start, all of it or nothing. Before, a failed change could be passed over with only a line in the log. After a rollback the version before works with the changed database. `python -m app.migrate status` shows the state.
- **The interface is tested in CI** in a real browser: each page, period, filter and form, the rights of a viewer, a telephone screen and accessibility.
- **`App.tsx` is divided** from 4,159 lines into one file for each part of the page.

### Fixed
- **The report of a monitor** could show the figures of the period selected before, when that answer came last.
- **The Back button** could pass over the first page after a quick click.
- **A monitor page** showed the checks of the monitor before it until its own arrived.
- **The page of a monitor follows each change.** After Pause or Edit it kept the old state, so a second edit could write old values back.
- **An old failure no longer confirms a new one.** After a pause, maintenance or a stop of Snoomp, the count of failed checks starts again. An incident could begin days too early.
- **Utilization reports of databases** had no connections, and MongoDB had no operations.
- **Push monitors** show their CPU, memory and disk on their own page.
- **Buttons that the server refuses** are not shown: viewers do not see the actions of HCP, and only administrators see Backup & Restore, the changes of tags and the setup of notification channels.
- **HTTP monitors show the certificate** with its name, issuer and end date, also when an `http` address redirects to `https`. The daily warning before a certificate expires now includes these monitors.
- **The time of each step** comes from the request itself. A second connection was measured before, so the server got the time of the connection too and the steps did not add up to the total. Response times are some 20 ms lower, because they no longer contain the preparation inside Snoomp. Steps that were not measured are no longer estimated.
- **The Incidents page stopped with an error** when another period was selected.
- **The utilization report of 90 days** needed 1.5 GB of memory for one server, enough to stop Snoomp. It now needs 64 MB and is ten times faster.
- **Reports of one monitor agree with the other pages.** Availability and outages come from the same counts and the same incidents, with their cause. A monitor without checks showed 100% and now shows that it has no checks. A monitor younger than the period shows since when. An outage without an error text showed an invented "Connection timeout".
- **The utilization report uses the limits of the monitor**, not fixed ones. One long time above a limit counts once, not once per check. Database monitors no longer show their connections as memory and their queries as CPU.
- **SSH and SNMP monitors of `127.0.0.1` or `localhost`** showed invented CPU, memory and disk figures. Snoomp checks these addresses like any other now.
- **PDF reports** showed all times in UTC without saying so. They now show WIB.
- **HCP access logs:** a read that ended while the page asked for its state could be shown as "Snoomp restarted during this task".
- **A monitor in state Critical** showed "Off" on its own page.
- **`scripts/restore.sh`** reported success also when the restore failed, and skipped the steps that TimescaleDB needs. It now restores into a new database and changes to it only when it is complete. The previous database stays as `<name>_old`. CI restores a backup in each run.
- **New monitor defaults** (interval, timeout, type, environment tag) were saved but never used.
- **Problems without an end:** a warning that became an outage stayed open in the database, and so did a problem of a monitor that was paused or deleted. Old records are corrected at the first start.
- **Editing a monitor** deleted settings that the form does not show, such as HTTP headers set through the API.
- **Export and import:** HCP endpoints are included, and imported monitors are checked at once instead of after a restart.
- **One address for all links:** alerts and password emails use the address in Preferences, else `APP_URL`. `SNOOMP_PUBLIC_URL` is gone; it never reached the containers. A localhost address is not used.

### Security
- **Password reset links (`routes/auth.py`):** the link is built from `APP_URL` only. It used to fall back to the `Origin` or `Host` header, so a forged request could send a user a link to another site with a valid token. **Set `APP_URL`**: without it no reset email is sent.
- **Tokens in logs:** reset links are no longer logged when email fails, and `token=` values are masked in the uvicorn access log.
- **Webhook addresses in logs:** the `api` and `worker` logs no longer contain Discord, Slack or Telegram addresses, which include their token. They were written in full with every alert, and could appear in the error of a failed channel test. **Replace webhooks whose logs were shared.**
- **Sessions end when the password changes:** new `users.token_version` column (added at start-up). Changing or resetting a password revokes every earlier token, for the API and for new WebSocket connections. The browser that changed the password stays signed in. Existing sessions survive the upgrade.
- **More secrets hidden from viewers:** webhook and Apprise URLs of notification channels, and `notifications[].apprise_uri` and `headers` of monitors.
- **Stored credentials stay with their host:** changing the host, port or HTTP scheme of a monitor, or the host or port of an HCP endpoint, now needs the password (community string, headers) again. Otherwise an editor could point it at their own server and read the credential. HCP probe names are checked for the same reason.
- **nginx access log (`deploy/nginx/*.conf`):** URLs with a `token=` are logged without their query string, and the Referer is not logged.

### Added
- **HCP storage figures are synced every 30 minutes.** They only changed when someone pressed Sync Now. The page shows how old they are, warns when no sync has succeeded for 75 minutes, and refreshes itself. A failed sync no longer counts as an update.
- **HCP quota alerts** to Discord and the default notification channels when a tenant or bucket passes its soft quota or 95% of its hard quota, and when it has space again. Quotas already passed are reported once, at the first sync after this upgrade. A tenant or bucket that HCP did not answer for causes no alert; there is one when the figures have not been updated for 75 minutes.
- **HCP tenants and buckets open by their name.** A tenant name shows its buckets and replaces the Inspect button; a bucket name shows the space left before its quotas, ingested volume, average object size and settings.
- **HCP buckets show their share of the tenant quota**, on the HCP page and in the tenant PDF report. A bucket without a quota of its own had an empty bar and read 0%.
- **Selecting several monitors** is back: Select above the monitor list, then edit, pause or delete them together. The button was lost in the October redesign.
- **Snoomp reports when it stops checking.** If no check is recorded for five minutes, the dashboard shows a warning and the default notification channels get an alert, repeated every 12 hours, with a message when checks resume. The API sends it directly, so it works when the worker or Redis is down. In November and December the worker had stopped for 33 days without anyone being told.
- **`GET /api/health`:** 200 while checks are recorded, 503 when they have stopped, for a monitoring tool on another machine.
- **CI (`.github/workflows/ci.yml`):** tests with PostgreSQL and Redis, the frontend build, and a run of the real image in which one check must pass through API, Redis, worker and database.

### Changed
- **One menu item, Reports,** on the page of a monitor. The two items before opened the same window.
- **Preferences is a page** with an address for each section. The save bar stays in view and says if there are changes that are not saved. Those changes stay when you open another page.
- **Messages** show at the bottom right, also above an open dialog. Errors are red and stay longer.
- **You type the number of failed checks before an alert**, from 1 to 100, in Preferences and in each monitor.
- **New Executive summary**, in the order of the Core System page: status now, one card per system, trends. Each card shows how much of the downtime that the SLA permits is used, and the change from the period before. Periods are 7 days, 30 days, a quarter or the year, also in the PDF. The page also shows the longest outages, the status of the Core Systems and HCP storage.
- **One rule for availability** in the Cockpit, the Executive summary, the monitor reports and all PDF files: only a monitor that is down counts against it, and each monitor has the same weight. A critical limit no longer counts as an outage. The Executive summary showed the share of monitors that were green at that moment, and paused monitors made it lower; it now shows the last 30 days. Months are calendar months in Jakarta.
- **HCP storage is part of the whole.** Problems with quotas, nodes and data show in the Cockpit, the Executive summary and their PDF files.
- **Alerts link to Snoomp** when its address is set in Preferences or in `SNOOMP_PUBLIC_URL`.
- **Status pages and monitors know each other.** A page shows its state and the monitors that cause it, and has its own PDF. A monitor shows the pages it is on. When you delete a monitor, Snoomp names those pages and removes it from them.
- **The PDF of the Cockpit** has the period and the monitors that are on the screen.
- **Alerts can wait for more failed checks in a row**, for all monitors in Preferences or for one monitor in its settings. "Retries before down" was in Preferences before, but it had no effect. The first of the failed checks is the start of the incident. A recovery alert is sent at once.
- **The Cockpit is a fleet dashboard.** It shows what is wrong now and for how long, and an availability timeline of 24 hours, 7 days or 30 days per system or site, in which problems with one cause line up. The bar of a system shows the share of its monitors that had a problem. It also shows response times (on a scale in powers of ten), the fullest hosts with their warning limits, and earlier problems. The filters of the sidebar apply to all of it.
- **Public status pages** give one answer first, then up to 90 days of availability per service and the outages of the last 14 days. A monitor above a limit shows as degraded and no longer as an incident, and paused monitors are not shown. `/status` lists the public pages, or opens the page if there is only one.
- **Checks are counted per hour** in the new table `heartbeat_hours`, kept for 400 days, so long periods do not read the heartbeats. The first start after the upgrade counts the existing ones.
- **HCP access logs are read each day at 02:00 WIB**, for every enabled endpoint that uses a system account. If a read fails, Snoomp tries again at 03:00 and 04:00. If all fail, it sends one warning at 06:00. "Yesterday" and "today" are now the days in WIB; between 00:00 and 07:00 WIB the previous day was used.
- **HCP access log data in Snoomp is kept for 90 days.** It was never deleted. The logs on HCP do not change.
- **Texts in the interface** are shorter and use the rules of ASD-STE100 Simplified Technical English. One word has one meaning: "bucket" replaces "namespace". The HTTP step chart no longer shows its formula and engine.
- **Node traffic** was 1,024 times too low, so it showed 0 MB/s. HCP reports it in KB per second, not in bytes. Small rates now show in KB/s.
- **Deleting asks in a window that names what is deleted** and says what is lost with it.
- **Secondary buttons** have a normal size and show a background and shadow when pointed at. Buttons next to each other have the same height.
- **Dates and times** have one format: 24 Dec 2026, 15:26.
- **HCP probes send no credentials.** The management account was refused about 62,000 times a day. The probe now only checks whether HCP answers, and how fast.
- **HCP probe results and node readings are kept for 14 days.** They were never deleted. After the upgrade older rows are removed, up to 200,000 per table each hour.
- **HCP access logs are read in the background**, also when the page is closed, and only editors can start it. A connection that HCP drops is tried again for five minutes. The requests now have the format HCP expects: it refused them, and the page waited for a package that was never made. After reading, Snoomp removes the package it prepared from HCP, because HCP would offer the same one again; one prepared in the HCP console is left alone. Only the days asked for are counted. **Figures from logs read before this upgrade are deleted at start-up**, because they were wrong; read the logs again under Probes & access logs.
- **New brand identity.** The double o in the logo is now an infinity. It appears in the header, on the sign-in page, on public status pages, in PDF reports and as the favicon, and it switches between the full logo, the interface version and the infinity alone by available width. Dark and light theme colours follow the logo; `#2563eb` stays the accent.
- **4 px grid.** Every distance and element size in the web interface is a multiple of 4 px, and line heights are too. Text sizes are 12, 14, 16, 20, 28 and 44 px, so the former 9 to 11 px text is easier to read.
- **Colours written into components** now come from the theme tokens, so tints, badges and code blocks fit the light theme.
- **Dependencies are locked completely.** `backend/requirements.txt` now holds every package with its hash and is generated from `requirements.in` by `scripts/update-deps.py`, which ignores releases younger than 14 days. Only the direct dependencies were fixed before; a newer `kombu` arrived with a rebuild and stopped the worker. pytest is no longer installed in the image, and npm install scripts are not run.
- **SSH checks finish within 20 seconds.** Opening the connection is limited to 4 seconds (retried once), so an unreachable host no longer holds a worker for about two minutes. Sign-in keeps its 15 seconds for slow hosts. Timeouts now report a reason instead of an empty error.
- **Database checks:** default timeout 4 seconds. PostgreSQL stops a verification query that runs longer, and gathers server statistics within 8 seconds in total; a statistic that fails no longer blanks the others. MongoDB connections have connect and read timeouts and are closed after a failure.
- A check that is stuck for 180 seconds is ended by the worker.
- **Dashboard, live updates and public status pages** read all monitors in a few statements instead of four per monitor, and count uptime in the database. With 52 monitors and 30 days of data the monitor list took 38 ms instead of 796 ms. Monitor data on a public page is kept for 15 seconds.


### Fixed
- **Icon buttons in the light theme** (edit, delete, copy, close, more) were almost invisible.
- **The HCP page was cut off on phones, tablets and small laptops**, with no way to scroll to the rest. The Add HCP Tenant window opened in the corner.
- **Back and Forward** move between pages, monitors and HCP views. Back used to leave Snoomp. Reloading or sharing the address keeps the HCP view that is open.
- **Escape no longer throws away a form** that was filled in; it asks first.
- **Resources of a server that reported nothing** read "No data" and not 0%.
- **The cause of an outage** in the Cockpit is shown in full.
- **Accessibility:** names for form fields without one, heading order, contrast of labels, a main landmark and title on public status pages, and focus returns to the button that opened a window.
- **Full-page screenshots** by browser extensions stopped at the height of the window, because only a panel inside the page scrolled. The page itself scrolls now; the menu and the monitor list stay in view.
- **HCP Data Streams & Node Health showed invented and wrong figures.**
  - Nodes: the address on the card was made up (`10.200.0.<node>`), the label always said ONLINE, and the overview left out nodes beyond the eighth reading. Cards show the real front-end address, when the node was read, whether it still reports, and its peaks in the chosen period.
  - Reachability: a refusal (HTTP 403) counted as a failure and only the last 100 probes were used, which gave about 2% for a cluster that answered 99.8%. Any answer below 500 now counts, over all probes. A probe without an answer no longer shows an invented HTTP 500 with "Endpoint OK".
  - Without data the page says so. It showed 100% success.
  - Access logs: reading the same logs twice doubled the figures, management API calls counted as traffic, a whole day was put in one hour, S3 requests lost their bucket name, and 413 errors were hidden among 403. Percentiles come from the requests instead of averages of averages.
  - Times were 7 hours behind, and the page never refreshed itself. It now loads only the open tab, every minute.
- **Tenants to look at** gives the reason (quota, no access, could not be read) instead of a made-up HTTP status.
- **SNMP CPU cores** were always shown as 1, because replies were read in the format of an older pysnmp. Hosts with more than 64 cores are counted too.
- **Worker log:** the `Task was destroyed but it is pending!` lines after every SNMP check are gone.
- **PDF reports** failed when a monitor name, host or error text contained markup such as `<b>`.
- **HCP polling:** one endpoint whose data could not be saved stopped the rest of that run.
- **Charts:** live updates (and "Check now") added the newest point seven hours in the past, drawing a long straight line, because times were sent without a time zone.
- **Discord test button** reported success even when Discord refused the message or could not be reached. It now sends to the critical and the warning webhook and shows the result of each.
- **Discord recovery messages** go to the channel that carried the alarm. A recovery from a warning went to the critical channel. After an outage it still goes to the critical channel, also when the monitor passed through a warning first.
- **Web interface:**
  - HCP: buckets and tenants at 95% or more were left out of the warning count, so the page could say that everything was below the threshold.
  - Batch edit can no longer be applied without a change; "Replace All" with no tags removed every tag.
  - Icons in small buttons (close, edit, delete) were drawn at 18% opacity and hard to see.
  - On narrow screens the navigation has a row of its own; the last links, the theme switch and the account menu could not be reached. Status page cards no longer run off a phone screen.
  - The "Group by" list in the sidebar shows the selected value.
  - The connection phase profiler is shown for HTTP monitors (it was placed where it could never appear).
  - Public status pages show their own title and description.
  - The utilisation report no longer shows the previous monitor or period.
  - CSV import no longer sends an empty extra request, and a new monitor no longer starts with the thresholds of the last edited one.
  - Changing tags on many monitors reports the ones the server refused and restores the list.
  - All copy buttons work over plain HTTP.
  - HCP log processing no longer hangs on "Processing..." after an error, and stops when the page is left.
- **HTTP monitors with a DNS failure** crashed the check, so the monitor kept its last status and sent no alert. They now go down.
- **Push monitors:**
  - A push with CPU, memory and disk stored a broken status such as `(critical,"...")` and never opened an incident. Statuses are now correct, follow the configured thresholds, and send alerts. Existing rows are repaired at start-up.
  - A host that stops pushing now goes down after two intervals (at least two minutes). Before, the worker recorded it as up on every check.
  - Non-numeric metrics return 400 instead of 500, and `0` is accepted for every metric name.
- **Live updates** stopped until a restart after one Redis disconnect. The listener now reconnects and refreshes open dashboards.

## [1.6.1] - 2026-12-08

### Security
- **Path traversal in the frontend route (`backend/app/main.py`):** an encoded `../` (`/%2e%2e/...`) let anyone read any file the app user can read, including `/proc/self/environ` with the JWT secret, database password and AppMan API key. The requested path is now resolved and must stay inside the frontend build folder. After upgrading, rotate `JWT_SECRET`, `POSTGRES_PASSWORD` and the AppMan API key if the logs show such requests.
- **Login lockout could be bypassed (`backend/app/net.py`, `routes/auth.py`):** `X-Forwarded-For` / `X-Real-IP` were believed from any client, so a made-up address per attempt avoided the per-address limit. They are now believed only from `TRUSTED_PROXIES` (empty by default). Failed logins are also limited per username (10 per 15 minutes) whatever the address, and an unknown username is checked against a dummy hash so response time does not reveal which usernames exist.
- **Security headers on every response (`backend/app/security_headers.py`):** Content-Security-Policy (inline scripts allowed by SHA-256 hash only), X-Frame-Options, X-Content-Type-Options, Referrer-Policy, Permissions-Policy, Cross-Origin-Opener-Policy.
- **Less exposed:** `/docs`, `/redoc` and `/openapi.json` are off unless `SNOOMP_API_DOCS=true`; uvicorn no longer sends a `Server` header; `/api/system/check-updates` needs a signed-in user.
- **Passwords:** at least 8 characters with a letter and a number (was 6, no rule), at most 72 bytes (bcrypt limit), checked in the API and the UI.
- **Dependencies:** FastAPI 0.165 / Starlette 1.x, uvicorn 0.56, python-multipart 0.0.34, PyJWT 2.15, asyncssh 2.24, apprise 1.13, pyasn1 0.6.5 with `pysnmp` 7.1 (replaces `pysnmp-lextudio`), dnspython 2.9, pymongo 4.20, pydantic 2.12; pip and setuptools upgraded in the image. `pip-audit` and `npm audit` report no known vulnerabilities.

### Changed
- **Core System TV page, status strip (`backend/app/coresystem/static/index.html`):** the strip above the system cards is now neutral (white) and shorter (64 px instead of 104 px). It says how many systems are normal ("3 dari 4 sistem normal"), and only the affected system gets a colored label ("GAJIWEB CRITICAL"), so one critical system no longer turns the whole strip red as if every service were critical. The pulsing alarm moved from the strip to that label. The freed height goes to the trend charts.

### Added
- HTTPS reverse proxy for the vulnerability test, done by IP before the official certificate exists: `deploy/nginx/snoomp-vt.conf` (TLS 1.2/1.3, AEAD ciphers, HSTS, HTTP→HTTPS, optional Vaultwarden on 8443), `scripts/make-selfsigned-cert.sh`, and the steps in `deploy/nginx/VT.md`.
- `TRUSTED_PROXIES` and `SNOOMP_API_DOCS` in `.env.example` and `docker-compose.yml`.
- Tests: `tests/test_security_hardening.py` (headers, docs off, path traversal, proxy trust, per-username lockout, password rules).

### Fixed
- `tests/routes/test_system_updates.py` mocked `httpx` Response.json() as async, so the update check test always failed.

## [1.6.0] - 2026-12-03

### Added
- **Core System TV dashboard (`backend/app/coresystem/`, `docker-compose.yml`):**
  - Public, read-only page at `/dashboard/coresystem/` summarising SPAN, SAKTI, MPN and GAJIWEB utilisation from ManageEngine Applications Manager. The page is the existing standalone TV dashboard, served as-is (Indonesian copy, its own styling).
  - Collector runs inside the API process (one uvicorn process) and only starts when `APPMAN_APIKEY` is set; it never blocks Snoomp start-up.
  - Long-term history in the `coresystem` schema of the Snoomp database: per-server hourly and daily facts (`fact_server`, monthly partitions), per-system summary (`fact_system`), server membership, and an import log. Per-system summaries are recomputed with the dashboard rules (sample-weighted average, disk only below 80%).
  - Archive CSVs dropped into `data/coresystem/import/` are imported automatically (per-server or per-system format) and renamed `.selesai` or `.gagal`.
  - Live recording: every minute the newly polled CPU, memory and disk values are added to hourly and daily rows (`src = 'l'`, hours and days in WIB), so the trend keeps growing without manual exports. Archive imports replace live rows in their range; live recording never changes archived rows. Disable with `"recordHistory": false` in `config.json`.
  - Disk trend is shown in percent like CPU and memory, with the comparison period as a dashed line, so it reads the same way as the other two charts. Each period uses a fixed set of servers (those below 80% at the period start): value = starting average of that set + average change of the servers read at each point. Servers crossing 80% or added later no longer create jumps (`/api/trend` returns `diskLevel` with `series` and `compare`). The disk axis follows the data range so small changes stay visible.
  - Alarm delay against false alarms: a monitor that becomes down, critical or warning is shown only after it stays that way for `alarmDelaySeconds` (default 600); until then it counts as normal. The timer starts when the monitor leaves normal, keeps running if it changes between warning and critical, and resets when it recovers. `alarmPendingAs: "warning"` shows pending problems as warnings instead.
  - Live (8-hour) disk uses the same fixed server set (`liveDiskLevel` in `/api/data`), so servers not yet read after a restart no longer appear as a spike.
  - Start-up warm-up: after a restart, no live history point is written until every disk server of every system has been read once (managed, not down; failures count as read), with a `warmupSeconds` safety limit (default 600). The live disk baseline stays the pre-restart point, so the line continues where it stopped.
  - Status words follow AppMan: NORMAL / WARNING / CRITICAL on the status strip and cards, Down / Critical / Warning per monitor. Each trend chart shows the AppMan thresholds from `config.json` (`thresholds`, default Warning 90–95%, Critical >95% for CPU, memory and disk) in its title corner. Operator-only details (the alarm delay, the 80% disk rule, start-up waits, raw errors, import hints) are not shown on the page.
  - Faster loading. Fonts and logos are separate files under `/dashboard/coresystem/assets/` with content hashes in their names, cached by the browser for a year; the page itself is about 50 KB and revalidated with an ETag (304 when unchanged). `/api/data` and `/api/trend` are gzip-compressed, and the page sends `?since=<last history point>` so the 8-hour history is only resent when a new point exists (normal poll about 2 KB instead of about 280 KB).
  - Restart without a blank screen: the last status and metrics are saved to `data/coresystem/state.json` every minute (`stateSaveSeconds`) and loaded at start-up (if newer than `stateMaxAgeHours`, default 24), so the cards show the last values right away while fresh data is fetched. Restored values are not counted as fresh, not written to history, and not recorded again in the database; the alarm timers continue across the restart.
  - Tests: `tests/test_coresystem.py` (import, summary rules, trend query, live recording, disk level, alarm delay, start-up wait, restart state, history-only-when-changed, gzip, assets and caching, route validation).

### Changed
- `docker-compose.yml`: shared app environment moved to an `x-app-env` anchor so the API can receive `APPMAN_APIKEY` without passing it to the worker; the API mounts `data/coresystem`.

## [1.5.1] - 2026-10-20

### Added
- **Tag Colours System (`TagChip.tsx`, `PreferencesTagsTab.tsx`, `lib/settings.ts`, `routes/settings.py`):**
  - Six accessible presets (Violet, Teal, Magenta, Indigo, Sky, Slate) with WCAG AA >= 6.3:1 contrast in both light and dark themes.
  - Character code modulo 6 auto-assignment with explicit exceptions for `prod` (Violet) and `mis-bpdlh` (Teal).
  - Instance-wide tag colour storage (`tag_colors` in `AppearanceSettings` and `settings_store.py`).
  - User Preferences tag colour picker with `<TagChip>`, "Auto" button, and 6 round swatches featuring check marks on selection for non-color-dependent accessibility.

### Changed
- **Monitor Detail Screen Rebuild (`App.tsx`, `MonitorRow.tsx`, `styles/dashboard.css`):**
  - Header: Status chip (8px dot + status), 28px/600 host name, mono meta line (latency and `<TagChip>` list), primary "Check now", secondary "Pause" / "Resume", and 36px "More actions" icon button.
  - More actions dropdown menu: Standardized with min-width 264px, `white-space: nowrap`, keyboard `Escape` closing with focus return to trigger button, and danger-styled delete monitor action.
  - Last 60 checks: Full-width 60-block timeline (`flex: 1`, 28px tall, 2px gap, 2px radius), title "Last 60 checks" with `${up} of ${total} up`, "Oldest" and "Now" labels, and deduplicated interval.
  - Resources & Volumes panels: Side-by-side grid (`minmax(340px, 1fr)`). Resources panel with CPU, Memory, Disk meters (<80% `--bar`, 80-89% `--warn`, >=90% `--down`), divider, and Uptime since last reboot. Volumes panel with clean table (bold mount + muted mono filesystem, 6px meter + %, mono size), with hidden volumes moved to heading tooltip.
  - Resource History: Segmented 24 hours, 7 days, 30 days toggle (`aria-pressed`) with line-swatch legend (`--c1`, `--c2`, `--c3`) and lazy-loaded chart.
  - SSH Diagnostics: Latency phase diagnostics collapsed inside disclosure only when latency >= 1000ms.
- **Sign-in Screen Redesign (`App.tsx`, `routes/auth.py`, `dashboard.css`):**
  - Left-aligned, frameless layout with SnoompLogo mark (34x22px) and 20px/800 "snoomp" wordmark.
  - Full-width 60-block reactive strip with 20ms filling animation responding to all 9 auth states.
  - Standardized all-English authentication and password reset copy across frontend and backend.
  - Footer displaying `snoomp v1.5.1` (read from `VERSION`) and 36px theme toggle button.
- **Top Bar & Sidebar Navigation (`App.tsx`):**
  - Clean text links ("Cockpit" active on `--panel2` weight 600, "Executive summary", "Status pages", "HCP storage"), static 8px live dot, and 36px theme toggle.
  - Sidebar: Full-width "Add monitor" button, 36px search input, 4 equal status buttons (All, Up, Down, Warn) with 20px mono counts, single-row "Filters" disclosure and "Group by" select.
- **Design Tokens & Theme Consistency (`dashboard.css`):**
  - Replaced legacy tokens with approved shared token set across `:root` and `[data-theme="light"]`, ensuring >=4.5:1 text contrast and >=3:1 input border contrast.
  - Zero inline literal hex colors across rebuilt screens (`npm run lint:colors` clean).

### Removed
- Removed legacy `login-visual-pane`, `.liquid-glass-web-approx` (blur, glow, infinite animations), and Indonesian/English language mixing.
- Removed RadialGauge cards, hardware specs strip, and nested disk panel in host details.
- Removed mini-heartbeat SVG bars and uptime % badges from sidebar monitor rows.

- **UI/UX Audit Remediation (Anti-Slop & Ponytail Cleanups):**
  - **Pass 1 (T1, T2, T7):**
    - Refactored monitor detail header actions (`App.tsx`): Replaced 8 rainbow icon-only action buttons with one primary action button ("Check now") and an accessible dropdown overflow menu (`MoreVertical`), with neutral icons, text labels, and a separated danger-styled delete action.
    - Host detail metric deduplication (`App.tsx`): Deduplicated Total Disk (kept in hardware specs strip, removed from volume panel header) and check interval (kept in Heartbeat header, removed from Resource title).
    - KPI card label cleanup (`App.tsx`): Removed redundant explanatory sub-captions in global overview cards that repeated card titles.
  - **Pass 2 (T3, T4, T5, T6):**
    - SSH diagnostic phase disclosure (`App.tsx`): Hidden on healthy checks (< 1000ms), collapsed behind `<details>` only when slow (>= 1000ms), and stripped of internal system process fork text.
    - Radial gauge visual noise reduction (`App.tsx`): Stripped redundant "user + sys" and "used / total" captions from CPU and Memory gauges.
    - Minimalist sidebar monitor rows (`MonitorRow.tsx`): Removed 20-bar mini heartbeat SVG from the sidebar list. Sidebar rows now strictly show status dot, monitor name, and a single metric value (latency ms or uptime %).
    - Sidebar filter unification (`App.tsx`): Consolidated grouping dropdown into the collapsible Filters panel; removed redundant toggle row.
  - **Pass 3 (V1, V2, V3, V4 & Icon Foundation):**
    - Unified card language (`dashboard.css`): Flattened double-bezel card styling across Executive and HCP dashboards into a single, cohesive card language.
    - Design tokens & radii (`dashboard.css`): Standardized on `--radius-sm` (4px), `--radius-md` (8px), `--radius-lg` (12px), and established a strict 4-step type scale (`--text-xs: 12px`, `--text-sm: 14px`, `--text-md: 18px`, `--text-lg: 28px`).
    - Icon modernization (`Icon.tsx`, `MonitorRow.tsx`, `UserPreferencesModal.tsx`): Introduced unified `<Icon>` wrapper using `@phosphor-icons/react` as base set, accompanied by attribution credits for Phosphor and Iconamoon.
  - **Pass 4 (C1, C2):**
    - Anti-slop correctness (C1): Eliminated all visible em dashes (`—`) across dashboard views, empty states, MTTR cards, and share text in favor of "n/a" or standard hyphens.
    - Dark mode contrast (C2): Increased dark mode `--text-muted` to `#8c95b3` and `--color-off` to `#8593a3`, guaranteeing WCAG AA >= 4.5:1 across dark card backgrounds.
  - **Pass 5 (T8, T9, V5, V6, V7, V8):**
    - Cockpit vs Executive role clarity (T8): Renamed navigation and overview headers to "Live Cockpit" (operational telemetry and incident response) and "Executive Summary" (high-level SLA compliance and MTTR tracking).
    - HCP dashboard table condensation (T9): Condensed Tenant and Namespace tables down to 5 clean columns, consolidating capacity and quota metrics into a single progress-enabled column.
    - Motion & depth noise reduction (V7, V8): Removed infinite `pulse-up` animations, eliminated fullscreen grain overlays, and removed decorative box-shadow glows.

## [1.5.0] - 2026-10-15

### Added
- **Hitachi Content Platform (HCP) Storage & Quota Monitoring:**
  - **HCP Management REST API (MAPI) Integration (`backend/app/services/hcp_service.py`):** Native asynchronous client querying HCP tenant storage statistics, tenant-level hard/soft quotas, namespace enumeration, and per-namespace capacity and ingestion metrics over HTTP/HTTPS with `HCP base64(username):md5(password)` authentication and sub-second timeout guards.
  - **Cluster-Wide Auto-Discovery:** System administrators can toggle "Cluster-Wide Mode" (`is_cluster: true`) to automatically discover all active tenants on the HCP cluster via `GET /mapi/tenants`, aggregating cluster-level capacity and listing all namespaces across every tenant in a single unified view with per-tenant filtering.
  - **Tenant & Namespace Data Models (`backend/app/models/hcp.py`, `backend/app/database.py`):** Created `HcpTenant` model with credential redaction (`••••••••`), metric caching, and automatic schema initialization on startup.
  - **REST API Endpoints (`backend/app/routes/hcp.py`):** Added endpoints under `/api/hcp` for CRUD operations, live test connection validation (`POST /api/hcp/test`), and on-demand synchronization (`POST /api/hcp/tenants/{id}/sync`).
  - **Storage Dashboard View (`frontend/src/components/HcpStorageDashboard.tsx`, `HcpTenantModal.tsx`):** Added dedicated "HCP Storage" section to Snoomp navigation bar with double-bezel KPI overview cards, soft/hard quota warning indicators, searchable and sortable namespace/bucket table with quota utilization progress bars, S3 endpoint helper copy buttons, and accessible tenant management dialogs.
- **Site location tags (DC / DRC):** `dc` and `drc` are reserved tags. The monitor form gets a single-select Site picker, and the sidebar gets a Site filter synced to `?site=`. Site tags no longer show up as System Group chips. Stored as ordinary tags, so no schema change (`frontend/src/utils/tags.ts`, `App.tsx`, `MonitorModal.tsx`).

## [1.4.4] - 2026-10-05

### Added
- **Password Recovery via Email (Forgot Password Flow):**
  - **Email Service (`backend/app/services/email_service.py`):** Zero-dependency email dispatch utilizing Python standard library `smtplib` and `email.message.EmailMessage` supporting STARTTLS and SSL port 465 with responsive HTML/text email templates.
  - **Auth API Endpoints (`backend/app/routes/auth.py`):** Added `POST /api/auth/forgot-password` with rate-limiting and uniform security messaging against account enumeration attacks, `GET /api/auth/verify-reset-token` for token pre-validation, `POST /api/auth/reset-password` for password resets, and `PUT /api/auth/me` for profile and recovery email updates.
  - **Database Migration (`backend/app/models/user.py`, `backend/app/database.py`):** Added `email`, `reset_token`, and `reset_token_expires` columns to `User` model with automatic non-destructive column verification in `init_db()`.
  - **Frontend UI (`frontend/src/App.tsx`, `frontend/src/styles/dashboard.css`, `frontend/src/components/UserPreferencesModal.tsx`):** Added "Lupa password?" flow, reset password view, and dedicated Account profile tab in User Preferences for email management.
  - **Configuration (`.env.example`, `docker-compose.yml`):** Added SMTP environment variables (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS`, `APP_URL`, `SNOOMP_ADMIN_EMAIL`).

## [1.4.3] - 2026-09-17

### Fixed
- **System Uptime Normalization & Formatting (`ssh.py`, `utilization_report.py`, `App.tsx`):**
  - **SSH Checker Uptime Command & Output Parsing:** Updated SSH checker metric gathering command to prefer `(uptime -p 2>/dev/null || uptime)`. Replaced dumping raw standard `uptime` output lines (which previously included server time-of-day clock timestamps, user counts, and load averages) with `parse_uptime_str()`.
  - **SNMP-Aligned Output Format:** Uptime values are now normalized to simple, human-readable strings (`X days, Y hours` or pretty uptime `up 1 week, 23 hours, 27 minutes`) matching the clean convention of SNMP monitors.
  - **Frontend Regex Demangling:** Replaced fragile frontend regex replacements in `App.tsx` with a robust `formatUptime()` parser, preventing mangled clock timestamp prefixes (e.g. `8 hours, 55 minutes:09 up 209 days...`) in dashboard metric cards and utilization dialogs.
  - **Database Historical Backfill:** Sanitized and normalized existing historical uptime records in `SystemMetrics` and check results.

## [1.4.2] - 2026-09-16

### Fixed
- **Anti-Slop Audit 002 & Backend Resilience (`websockets.py`, `dashboard.py`, `targets.py`, `ssh.py`, `http.py`):**
  - **Push Monitor 500 NameError:** Added unified `publish_update` helper in `app/websockets.py` with safe synchronous Redis pub/sub client and in-memory fallback. Fixed HTTP 500 error in `receive_push_heartbeat` (`app/routes/dashboard.py`) caused by uninstantiated `redis_client`.
  - **Target Reload Event Broadcasting:** Fixed silent failure in `app/routes/targets.py` during target creation, update, and deletion, restoring WebSocket `{"type": "reload"}` signals so client browsers refresh without manual reloads.
  - **SSH Multi-Worker CPU Utilization Cache:** Added missing `import redis` in `app/checkers/ssh.py`, resolving `NameError` and restoring multi-worker shared delta CPU calculation across check intervals.
  - **Anti-Slop Copywriting Hard Gate (`R-02`):** Removed raw em dashes (`—`) from operator UI text in `UserPreferencesModal.tsx` and `ErrorBoundary.tsx`.
  - **IPv6 Pre-Flight Socket Probes:** Updated socket inspection in `app/checkers/http.py` to dynamically detect address family (`AF_INET` / `AF_INET6`), eliminating probe socket errors on IPv6 endpoints. Replaced deprecated `datetime.utcnow()` with timezone-aware UTC datetime.
  - **Architecture Import Cleanup:** Replaced circular re-export import `from app.main import compile_initial_data` with direct `from app.services.dashboard import compile_initial_data` in `app/routes/targets.py`.
- **Repository Optimization & Code Hygiene:**
  - Removed dead in-process WebSocket broadcast fallback in Celery worker task (`worker/tasks.py`).
  - Deleted obsolete 1-line empty stylesheet `frontend/src/styles/theme.css` and its unreferenced import in `main.tsx`.
  - Removed legacy SQLite database file `backend/snoomp.db` from repository.
- **SNMP Checker Multi-Core CPU Discovery Bug (`backend/app/checkers/snmp.py`, `backend/tests/test_snmp_checker.py`):**
  - Fixed an issue where the SNMP monitor and dashboard always reported all SNMP targets as having `1 Core` regardless of actual server hardware specifications.
  - Resolved PySNMP type error in `hrProcessorLoad` table traversal where `varBind[0]` returned an `ObjectType` instance instead of an `ObjectIdentity`. Passing `ObjectType(varBind[0])` raised an unhandled `SmiError` on the second iteration, which caused the checker exception handler to silently fall back to `cores = 1`.
  - Upgraded CPU core discovery to use fast asynchronous SNMP `bulkCmd` (GETBULK) querying `1.3.6.1.2.1.25.3.3.1.2` with up to 64 repetitions in a single network round-trip, drastically accelerating polling speed while eliminating worker pool starvation.
  - Implemented multi-tier fallback mechanism: clean string-based OID extraction for `nextCmd` (GETNEXT), followed by `hrDeviceProcessor` entry counting in `hrDeviceTable` (`1.3.6.1.2.1.25.3.2.1.2`) if load tables are inaccessible.
- **Storage Partition Telemetry & PDF Report Generation (`backend/app/checkers/ssh.py`, `backend/app/services/utilization_report.py`, `backend/app/reports/pdf.py`, `frontend/src/App.tsx`):**
  - **Used Space & Utilization Display Bug:** Fixed issue where the PDF report's "Storage partitions" table rendered all partitions with `0.0%` utilization and `—` for used space. Resolved property key mismatch where the SSH checker produced `used_percent` while the reporting service expected `use_pct`.
  - **Dynamic Fallback Calculation:** Partition extraction in `utilization_report.py` now accepts `use_pct`, `percent`, or `used_percent` and dynamically computes `used_gb` (`size_gb * (use_pct / 100)`) when not explicitly stored, guaranteeing accurate metrics for all legacy and active heartbeats.
  - **Sub-Gigabyte Partition Precision:** Fixed truncation where small mounts (e.g. `/run/lock` under 100 MB) rounded to `0.0` and evaluated to `None` via falsy operators, displaying `—`. Added `_fmt_storage` helper in `pdf.py` which formats values into clean MB units (e.g. `5 MB`, `154 MB`) or `< 100 MB` when small.
  - **POSIX `df -h -P` Parsing:** Added `_parse_df_size_to_gb` to parse both total size and used size columns directly from POSIX `df` output across Linux and Windows hosts.
  - **Frontend Volume Breakdown:** Updated volume cards in `App.tsx` to handle `0.0` used space and utilization values cleanly without dropping to empty dashes or omitting used space.
  - **Multi-Page PDF LayoutError (500 Error):** Fixed 500 Internal Server Error occurring when generating 7-day reports (`hours=168`) with multi-page table overflow. In two-pass ReportLab rendering, flowables postponed to page 2 retained `_postponed = 1` from pass 1 across shallow copies, triggering `LayoutError` on pass 2. Resolved by isolating passes with deep copies and clearing deferred pagination flags.

## [1.4.1] - 2026-09-16

### Changed
- **Unified Two-Tone SVG Icon Buttons (`frontend/src/components/IconButton.tsx` & `frontend/src/styles/dashboard.css`):**
  - Standardized all icon buttons across the application (monitor detail header, status pages, modal close triggers, and tag management) using a new reusable `IconButton` component and `.icon-btn` design system tokens.
  - Implemented semantic two-tone SVG iconography (Tone 1: solid crisp stroke in `currentColor`; Tone 2: translucent `fill-opacity: 0.18` fill for enclosed geometry).
  - Added semantic color-coded variants (`accent`, `success`, `danger`, `warning`, `purple`, `cyan`, `neutral`) with matching soft translucent button surfaces and subtle glowing hover borders.
  - Replaced ad-hoc inline styles and inconsistent Unicode `✕` characters in modals (`MonitorModal`, `StatusPageModal`, `ReportModal`, `UserPreferencesModal`, `UpdateModal`, `NotificationDialog`, `BatchEditModal`) with accessible, keyboard-operable SVG icon buttons.
  - Maintained full WCAG AA contrast standards across both Light and Dark themes, with strict adherence to Anti-Slop UI guidelines.

## [1.4.0] - 2026-09-16

### Added
- **Metric Utilization Report Feature:**
  - **Server-Side Metrics Aggregation (`backend/app/services/utilization_report.py` & `backend/app/routes/dashboard.py`):** Added `GET /api/dashboard/targets/{target_id}/utilization-report` endpoint aggregating telemetry from `SystemMetrics`. Computes statistical figures (Current, Average, Minimum, Peak/Max, 95th Percentile) for CPU, Memory, and Disk volumes, evaluates storage partition allocations, tracks peak occurrence timestamps, downsamples trend intervals, and diagnoses capacity saturation thresholds (> 80% warning, > 90% critical).
  - **Server-Side PDF Utilization Report Generator (`backend/app/reports/pdf.py` & `backend/app/routes/reports.py`):** Added `GET /api/reports/targets/{target_id}/utilization.pdf` endpoint generating print-ready ReportLab documents featuring a capacity verdict banner (Optimal Headroom, Elevated Load, Critical Saturation), executive KPI summary blocks, multi-resource sparkline trends with 80% threshold markers, detailed statistical metrics breakdown, filesystem volume tables, and high-utilization incident logs.
  - **Enhanced Multi-Tab Report Modal (`frontend/src/App.tsx` & `frontend/src/styles/dashboard.css`):** Upgraded the monitor report modal with a segmented tab switcher between "Availability & SLA" and "Metric Utilization". Provides an interactive preview of capacity status, resource metrics (Avg & Peak), volume breakdown, saturation counts, and direct one-click PDF downloads.
  - **Dedicated Toolbar Shortcut:** Added `<Activity />` quick-action button on monitor detail headers for instant 1-click access to the Metric Utilization Report.
  - **Anti-Slop & UI Invariant Compliance:** Designed with AAA light/dark theme contrast, tabular numerical alignment, zero emojis in source code, and full keyboard navigation (Escape modal dismissal, tab key focus indicators).

## [1.3.0] - 2026-09-09

### Added
- **Check for Update Feature:**
  - **Backend Release Checking (`backend/app/routes/system.py`):** Added `GET /api/system/check-updates` endpoint querying official GitHub releases (`ardhanata/snoomp`) with in-memory 15-minute TTL caching to respect rate limits, semver comparison logic, and custom upgrade instructions for Docker Compose and the Turnkey Linux installer.
  - **Interactive Software Updates Modal (`UpdateModal.tsx`):** Dedicated double-bezel modal displaying current version, latest version, update availability indicators, formatted release notes, and one-click copyable upgrade commands.
  - **Dashboard & Navigation Integration:** Added clickable interactive version badge in the sidebar footer with update indicator dots, a "Check for Updates" shortcut in the user profile avatar menu, and a dedicated "Updates" tab in User Preferences (`UserPreferencesModal.tsx`).
  - **Silent Background Detection:** Automatically inspects update status on dashboard load and signals when newer releases are published.

---

## [1.2.0] - 2026-09-07

### Added
- **Turnkey Linux Installer (`install.sh`):** Interactive and unattended automated installer with GitHub auto-bootstrap capability (`curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash`). Automatically clones the repository if run standalone, validates Docker Engine and Compose v2, auto-generates 48-byte cryptographic `JWT_SECRET` and `POSTGRES_PASSWORD`, configures network interfaces and `ALLOWED_ORIGINS`, launches the stack, and outputs initial admin credentials.
- **Remote Push Deployment (`scripts/deploy-remote.sh`):** Single-command deployment from administrator workstation directly to remote servers over SSH.
- **Self-Contained Deployment Packager (`scripts/package.sh`):** Builds standalone release bundles (`snoomp-deploy.tar.gz`) for offline and air-gapped environments.
- **Instance Migration Suite (`scripts/backup.sh` & `scripts/restore.sh`):** Automates full database dumps (including TimescaleDB hypertables) and configuration migration between servers.
- **Production Hardening (`deploy/`):** Added systemd unit file (`deploy/systemd/snoomp.service`), production Nginx reverse proxy template with WebSocket support (`deploy/nginx/snoomp.conf`), and Caddy configuration (`deploy/caddy/Caddyfile`).
- **Production Deployment Guide (`docs/DEPLOYMENT.md`):** Complete operations guide covering fresh installs, remote deployments, server migrations, SSL setups, and maintenance.

### Changed
- **Network Interface Binding (`docker-compose.yml` & `.env.example`):** Added `SNOOMP_BIND_IP` to support binding to `127.0.0.1` when operating behind reverse proxies.

---

## [1.1.1] - 2026-09-06

### Improved
- **Backup Export UX (`UserPreferencesModal.tsx`):** Clearly display file save destination, exact downloaded filename, and file size upon backup generation. Added pre-export save destination notice informing users that exports are delivered directly to their local machine's `Downloads` folder, alongside a keyboard shortcut prompt (`Ctrl + J` / `Cmd + Option + L`) to view the file.

---

## [1.1.0] - 2026-09-06

### Changed
- **Unified Containerized Architecture:** Switched to a multi-stage Docker build packaging both the compiled React SPA and FastAPI backend into a single container (`snoomp:local`), eliminating host-level Node.js dependencies and version drift.
- **Same-Origin Delivery:** Frontend is served directly by FastAPI from `/app/frontend_dist` with content-hashed assets marked as immutable and dynamic `index.html` cache suppression.
- **Database Upgrade:** Upgraded default database image to TimescaleDB PostgreSQL 16 (`timescale/timescaledb:2.17.2-pg16`) with strict parameter validation guards (`:?`).
- **Enhanced Network Capabilities:** Added `NET_RAW` capabilities to both API and worker containers for ICMP ping probing under non-root execution.

### Removed
- **Windows Host Runtime Scripts & Fallbacks:** Removed `start-windows.*`, `start-native-windows.*`, `deploy-frontend.ps1`, `scripts/{install,build-windows,update-snoomp}.ps1`, `backend/snoomp_server.py`, `backend/snoomp.spec`, and `frontend/Dockerfile`.
- **In-Process Fallbacks:** Removed SQLite engine fallback and silent threadpool scheduler fallback; Celery broker unavailability now fails explicitly.
- **UI Updater:** Removed `UpdateModal.tsx` and the `/api/system/check-updates` endpoint.

### Preserved
- **Windows Target Monitoring:** Retained OpenSSH PowerShell CIM queries (`Win32_Processor`, `Win32_OperatingSystem`, `Win32_LogicalDisk`) in `backend/app/checkers/ssh.py` for monitoring remote Windows target servers.

---

## [1.0.0] - 2026-09-06

### Added
- **Automated 1-Click Dependency Provisioning (`scripts/install.ps1`):**
  - Automated installation of **PostgreSQL 15** via Windows Package Manager (`winget`) or direct unattended EnterpriseDB silent installer fallback with automatic database (`snoomp_db`) and role (`snoomp_admin`) provisioning.
  - Automated installation of native **Redis Windows Service** (`SnoompRedis` on TCP 6379) via `winget` or direct standalone pre-compiled binary distribution.
- **Smart Pre-Flight Network Engine (`scripts/install.ps1`):**
  - Automatic Hyper-V / Host Network Reserved Range collision detection (`netsh interface ipv4 show excludedportrange`).
  - Active listener detection and process inspection (`PID`, process name, executable path).
  - Pre-flight status table rendering with zero-friction auto-adoption of free port 8008 and automated conflict resolution.
- **GitHub Release Distribution:**
  - Published official standalone Windows executable distribution package (`snoomp-windows-x64.zip`) attached to GitHub Release `v1.0.0` for 1-liner native server installations (`irm https://raw.githubusercontent.com/ardhanata/snoomp/main/scripts/install.ps1 | iex`).

### Changed
- Graduated versioning scheme to SemVer `v1.0.0` (Enterprise GA Release) across frontend, backend API metadata, `VERSION`, and documentation.

---

## [0.3.1] - 2026-09-05

### Added
- **Windows Standalone Native Executable (`dist/snoomp-windows-x64`):** Packaged Snoomp into a standalone Windows binary (`snoomp.exe`) bundling FastAPI, Uvicorn, Celery, Psycopg2, PySNMP, AsyncSSH, and pre-compiled React SPA assets. Runs completely independently of Python or system dependencies.
- **Interactive PowerShell Installer (`scripts/install.ps1`):** Complete interactive one-liner deployment script (`irm https://<host>/install.ps1 | iex`):
  - **Port Collision Detection & Process Inspection:** Detects occupied ports, identifies conflicting process name/PID/path, and offers custom port choice, auto-assignment, or process termination.
  - **Full Production Enterprise Package:** Interactive configuration for TimescaleDB / PostgreSQL + Redis, pre-flight TCP verification handshakes, schema auto-initialization via `snoomp.exe --test-db`, and worker thread tuning.
  - **Zero-Dependency Fallback:** Embedded SQLite with automatic WAL mode and in-process asynchronous task scheduler.
  - **24/7 Windows Service:** Automated Windows Scheduled Task (`SnoompServer`) with automatic restart on failure and Windows Defender Firewall inbound rule creation.
  - **Management Helper Scripts:** Installs `status-snoomp.ps1`, `start-snoomp.ps1`, `stop-snoomp.ps1`, `restart-snoomp.ps1`, and `view-logs.ps1`.

### Fixed
- **SSH Checker Flapping & Handshake Timeouts (`backend/app/checkers/ssh.py`):** Added explicit `config=None` and `agent_path=None` to avoid Windows OpenSSH agent contention. Implemented immediate single-retry on handshake timeouts and increased default login timeout to 15s.
- **ICMP Ping Latency Masking (`backend/worker/tasks.py`):** Removed ping latency override on SSH checks that was disguising connection timeouts with 6ms ICMP roundtrips.

---

## [0.3.0] - 2026-08-07

### Added
- **E2E Testing Framework:** Integrated `testcontainers` for PostgreSQL and Redis to run fully isolated backend tests. Added 11 comprehensive tests covering Auth, Targets lifecycle, SSH Checkers, and WebSocket connectivity.

### Changed
- **Backend Architecture Decoupling:** Refactored the God-object `main.py` into dedicated modules. Extracted dashboard data aggregation into `app.services.dashboard` and realtime infrastructure into `app.websockets`. The core `main.py` now purely handles FastAPI orchestration and lifecycle management.

---

## [0.2.1] - 2026-07-30

### Fixed & Improved
- **Database 24h Time-Series Metrics Logging (`worker/tasks.py` & `App.tsx`):** Fixed database checker metric persistence bug. Database monitors (`db`, `mongodb`, `redis`) now save `queries_per_sec`, `ops_per_sec`, `active_connections`, and `cache_hit_ratio` into `system_metrics` time-series table, rendering 24h Database Performance charts accurately.
- **User Preferences Modal Mounting (`App.tsx`):** Mounted `<UserPreferencesModal>` in `App.tsx` so clicking "User Preferences" in profile menu opens the preferences dialog with full SLA, theme, sound, and check interval controls.
- **Stateful Delta `/proc/stat` CPU Calculation (`app/checkers/ssh.py`):** Replaced load-average estimate with stateful delta `/proc/stat` calculations stored in Redis (`ssh_cpustat:{target_id}`) matching `sar`/`nmon` Idle% precision.
- **UI & Accessibility Audit Compliance (`UI-REVIEW-2026-07-30.md`):** Resolved all 6 parts of the UI & Rev 3 audit:
  - **WebSocket Reconnection & Status Pill (`App.tsx`):** Added automatic exponential backoff WebSocket reconnection with live status badge (`LIVE` / `RECONNECTING` / `OFFLINE`) in top navbar and debounced stats fetching (1.5s window).
  - **Light Theme & Contrast Polish (`dashboard.css` & `App.tsx`):** Defined distinct light surfaces (`#E2E8F0` / `#F8FAFC` / `#F1F5F9` / `#FFFFFF`), elevated stat card backgrounds, boosted `--color-off` contrast to `4.8:1`, hardened chart gridlines with `var(--border)`, and tuned `--chart-2` contrast in light mode.
  - **Semantic Controls Sweep (`App.tsx` & `PublicStatusPage.tsx`):** Upgraded logo link, filter chips, monitor rows, group headers, and public status page accordions to keyboard-navigable `<button>` elements with `aria-pressed`, `aria-selected`, and `aria-expanded`.
  - **Modal Dialog Semantics (`MonitorModal.tsx`, `UserPreferencesModal.tsx`, `App.tsx`):** Added `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, Escape key handlers, and backdrop dismissal across all modals.
  - **Unified Accent Palette (`App.tsx` & `UserPreferencesModal.tsx`):** Unified accent swatches across `App.tsx` and `UserPreferencesModal.tsx` (Azure Blue, Emerald Green, Cyan Tech, Purple Ray).
  - **Database Diagnostics Columns (`dashboard.py` & `App.tsx`):** Added `Client IP` and `App Name` columns to slow/idle queries table with scrollable query block and one-click copy.

---

## [0.2.0] - 2026-07-27

### Added
- **User SLA Preferences Modal (`UserPreferencesModal.tsx`):** Users can now configure custom SLA threshold preferences for **Normal Target (%)**, **Warning Threshold (%)**, and **Critical Threshold (%)**.
- **Dynamic SLA Classification:** Global Executive Availability SLA Scorecard, monitor detail badges, and uptime indicators now evaluate dynamically based on user SLA preferences stored in `localStorage`.
- **Expanded Multi-Disk Storage UI:** Dedicated Attached Storage & Volume Breakdown panel displaying Mounts (`/`, `/u01`, `/data`, `/mnt/nfs`), NFS badges, progress bars, and device paths.
- **Windows Host & Platform Compatibility:** Added Windows OpenSSH & PowerShell CIM metric query fallback to `backend/app/checkers/ssh.py` (queries `Win32_OperatingSystem`, `Win32_Processor`, and `Win32_LogicalDisk`). Created [`start-windows.ps1`](file:///d:/Project/snoomp/start-windows.ps1) and [`start-windows.bat`](file:///d:/Project/snoomp/start-windows.bat) for one-click deployment on Windows hosts.
- **Standalone Native Windows Deployment (No Docker Required):** Added native SQLite engine support in `backend/app/database.py` and threadpool job execution fallback in `backend/app/scheduler/runner.py`. Created [`start-native-windows.ps1`](file:///d:/Project/snoomp/start-native-windows.ps1) and [`start-native-windows.bat`](file:///d:/Project/snoomp/start-native-windows.bat) to run Snoomp directly on Windows with Python + Node.js without requiring Docker Desktop.

---

## [0.1.1] - 2026-07-26

### Added
- **Multi-Disk & NFS SSH Monitoring:** Updated SSH metric gathering command to `df -h -P -x tmpfs -x devtmpfs -x squashfs -x overlay`. Snoomp now captures all physical, SAN, and NFS mount points (e.g. `/u01`, `/data`, `/mnt/nfs`).
- **Disk Alert Evaluation:** Overall system disk usage percentage is now calculated as the maximum usage percentage across all mounted disks so any full partition triggers alert status.
- **System Versioning:** Added `/api/version` endpoint and `v0.1.1` badge display across frontend UI footer.

### Changed
- **Scheduler Check Interval Synchronization:** Verified that target checks execute precisely according to user-configured `check_interval` (seconds).
- **Diagnostics Isolation:** Isolated live engine diagnostic requests to user manual trigger and initial selection, preventing unneeded polling loop overhead.

---

## [0.1.0-patch1] - 2026-07-26

### Fixed
- **DB Engine Query Storm:** Removed `monitors` from the React `useEffect` dependency array in `App.tsx`. Fixed bug where WebSocket status updates caused 1-second DB engine query loops on target databases.
- **Frontend Syntax & Style Errors:** Resolved missing `TrendingUp` import and corrected `justifyContent` style property in `PublicStatusPage.tsx`.

### Added
- **Executive Command Center:** Added full-bleed widescreen landscape C-Suite Overview Dashboard featuring TCO Savings Index, Global 99.99% Availability SLA Scorecard, MTTR Incident Velocity, and Domain Health Breakdown.

---

## [0.1.0] - 2026-07-25

### Added
- **Snoomp Clean Enterprise SaaS Branding:** Custom `sn[oo]mp` squircle twin-node SVG logo mark, Double-Bezel hardware card enclosures, and refined Light/Dark theme color tokens.
- **Deep Database Engine Monitoring:** PostgreSQL, MongoDB, and Redis live engine status metrics.
- **Public Status Pages:** Collapsible tag-grouped category accordions and responsive grid views.
