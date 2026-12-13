# Changelog

## Unreleased

### Traffic by device: report fixes (homewan-026)

- The capture check failed with "'Pandas' object has no attribute '_time'": rows are now read by column name.
- Pi-hole's share of lookups covers the same hours as the outside lookups (from the first hour matching has data this week) and shows one decimal place.
- Volumes under 500 bytes show as "<1 KB".
- The doctor packet-spreading test no longer fails now and then: it reads the command's output once.

### Traffic by device, part 3: report sections (homewan-025)

- The Pi-hole report gains section 7, internet use by device (attributed and probable volume per device with its top domains, unattributed volume with the top addresses, and a capture check against ntopng's WAN bytes), and section 8, DNS outside Pi-hole (Pi-hole's share of lookups, and lookups per outside resolver). A failure in either section leaves the rest of the report intact and adds a warning. SPEC 8.8.5.
- The Pi-hole report job mounts `DNSFLOW_DIR` read-only and gets the report's read token when traffic by device is on.
- The flows container captures plain and PPPoE frames on every link (`ip or (pppoes and ip)`). It used `WAN_ENCAP`, and a home whose mirror test missed PPPoE captured nothing.
- Set-up keeps separate expected totals for runs that build images and runs that do not.

### Traffic by device, part 2: the hourly matching job (homewan-024)

- New `dnsflow` job (`homewan run dnsflow [--dry-run]`), run hourly at 7 minutes past by `homewan-dnsflow.timer` (SPEC 8.8.4). Each run reads new lines from Pi-hole's log (following its daily rotation), imports finished flow files with nfdump, finds the WAN address per hour (including a PPPoE address change), joins flow records into connections, and credits each new connection to the device that looked up its address: attributed, probable or unattributed. It counts DNS lookups sent to resolvers other than Pi-hole's own, writes hourly `device_traffic` and `dns_outside` points to InfluxDB, and prunes data older than `DNSFLOW_RETENTION_DAYS`.
- Detail lives in `DNSFLOW_DIR/dnsflow.sqlite`; each run's result in `DNSFLOW_DIR/last-run.json`, which `homewan doctor` checks.
- The tools image adds Debian's `nfdump` package. Rebuild with `sudo homewan apply --build`.
- Replaying the three-day trial through the job: 72.9% of bytes attributed, 16.6% probable, 10.5% unattributed.

### Step times (homewan-023)

- Set-up (`install.sh`, `homewan apply`, `homewan reconfigure`) prints each step's start time and, from the second run on, its expected duration from the last run, plus an expected total. Times are kept in `/var/log/homewan/step-times.tsv`.
- The test runner prints one line per group as it starts: start time, name, expected duration from the last run on that machine, then the result and time taken. Times are kept in `~/.cache/homewan/test-times.tsv`.

### Test fix (homewan-022)

- A Pi-hole report test failed once its fixed blocklist date fell more than 14 days behind the real clock. The test now dates the blocklist update from the real clock.

### Quick reconfigure (homewan-021)

- `homewan reconfigure` starts with a choice: keep current settings and ask only about new ones (default), or review every setting. The quick path shows only screens for settings added since the last run, failure screens, and a confirmation listing what changes. It skips information screens, the test email and the first speedtest.
- The installer records the screens answered in each completed run in `/etc/homewan/answers.asked`. Installs from before this release treat `site.conf` keys missing from the file as new.

### Traffic by device: flows container starts (homewan-020)

- The flows container exited with `mmap() failed`: nfpcapd locks a 64 MB packet ring in memory, which needs `IPC_LOCK` inside a container. The container now has it.

### Traffic by device: NTFS folder allowed after a warning (homewan-019)

- The installer refused an NTFS drive for `DNSFLOW_DIR`. It now warns and accepts the folder on confirmation: flow records and matches are short-term and rebuild themselves. The main data folder rule is unchanged.

### Traffic by device, part 1: flow capture and settings (homewan-018)

- New setting group "Traffic by device from DNS" (SPEC 8.8): `DNSFLOW`, `PIHOLE_LOG_DIR`, `DNSFLOW_DIR`, `DNSFLOW_RETENTION_DAYS`, `DNSFLOW_MATCH_MINUTES`, `DNSFLOW_STICKY_HOURS`; new secret `INFLUX_TOKEN_DNSFLOW`. Existing installs keep it off until `homewan reconfigure`.
- Installer: with layout A and the Pi-hole report on, offers the feature after the data folder question. It finds Pi-hole's log folder from the Pi-hole container's mounts, checks that the log holds DNS answers and is current, and explains the Compose line to add when Pi-hole keeps its log inside the container.
- New `flows` container (`images/flows`, nfpcapd from Debian's nfdump package) writes 5-minute flow files to `DNSFLOW_DIR/flows`, filtering PPPoE frames when the link uses PPPoE. `homewan.service` waits for `DNSFLOW_DIR`'s drive.
- `homewan doctor` and the post-install checks cover the flows container, a flow file in the last 10 minutes, and Pi-hole's log. `homewan uninstall --purge` also removes `DNSFLOW_DIR`.
- Nothing reads the flow files yet: matching and the report sections follow in later releases.

### SPEC 0.10: traffic by device from DNS (planned)

- New SPEC section 8.8: with layout A and Pi-hole on the same Pi, match each internet connection to the device that looked up its address, using flow records from a new `flows` container (nfpcapd) and Pi-hole's log. Results go into two new Pi-hole report sections: internet use by device, and DNS sent outside Pi-hole. Design only; no code yet.

### Night shading on report charts (homewan-016)

- Weekly report charts over time (speedtest, internet use, Pi usage, temperature, apps by 6 hours) shade 18:00 to 06:00 local time light grey. Spans are built from local dates, so daylight-saving changes stay on the hour.

### Pi-hole report survives odd bytes in query data (homewan-015)

- The first scheduled Pi-hole report failed with "reply is not JSON": one page of a week's queries held a byte that is not valid UTF-8 (Pi-hole 6.6 passes some names through unchecked). Replies are now decoded with invalid bytes replaced, and control characters inside strings are accepted.
- The "is this the Pi-hole web address?" hint now appears only when the reply is not JSON at all; a damaged JSON reply names the parse error instead.

### Pi-hole report fixes from the first live run (homewan-014)

- Threats were always 0: Pi-hole 6.6 records `list_id` -3 for every gravity block, not the list's ID. The report now asks Pi-hole which lists hold each blocked domain (`/api/search`), remembers the answers for a week, and counts a block as a threat when one of those lists is a chosen threat list.
- Categories no longer include the Block List Project's malware, phishing, ransomware, scam and fraud lists. They flagged domains the chosen threat lists did not, contradicting the threats section, and the malware list alone is 2.6 million lines.
- Per-device category shares now all use the device's total queries, so they add up; the email says the rest are local names and reverse lookups.

### Weekly Pi-hole report (homewan-013)

- Optional second weekly email for homes running Pi-hole 6 (SPEC 8.7): health and totals against last week, threats blocked (by the blocklists you mark as security lists), every device with its groups and blocked share, new and unnamed devices with their top 10 domains, domains each device contacted for the first time, and categories from the Block List Project and HaGeZi native tracker lists, plus your own `/etc/homewan/categories.csv`.
- Installer: asks for Pi-hole's address and password if it has one, checks it answers, suggests the threat lists, and schedules the email five minutes after the weekly report. New settings `PIHOLE_REPORT`, `PIHOLE_URL`, `PIHOLE_THREAT_LISTS`, `PIHOLE_REPORT_DAY`, `PIHOLE_REPORT_TIME`, `PIHOLE_NEW_DOMAIN_WEEKS`; new secret `PIHOLE_PASSWORD`. Existing installs keep the report off until `homewan reconfigure`.
- `homewan run pihole-report [--dry-run]`; timer `homewan-pihole-report.timer`. The job runs with host networking and no database token.
- `homewan doctor` checks that Pi-hole answers when the report is on.
- The tools image adds `tldextract` for base domains (Public Suffix List snapshot, no download).

### Faster speedtests with capture on (homewan-012)

- Linux handled each port's incoming packets on one core. With capture on, a speedtest's traffic reaches the Pi twice (its own connection and the mirrored copy), and that core saturated: a Pi 4 measured about 150 to 220 Mbps on a 740 Mbps plan. homewan now spreads packet work over every core (receive packet steering) on the capture port and the Pi's own connection. The same Pi then measured 433 Mbps.
- A udev rule reapplies the setting at boot and whenever a port reappears, for example after a USB adapter reconnects. `homewan uninstall` removes it.
- `homewan doctor` fails when a port handles packets on one core.
- The weekly report notes, under the speed table, that a Pi 4 with capture on measures up to about 450 Mbps, when the plan is faster than that.

### README, logins and USB 2 detection (homewan-011)

- README rewritten: what homewan needs, the three layouts, install, commands, file locations and a FAQ.
- `homewan secrets` shows each login as address, user and password on separate lines.
- The installer, `homewan doctor` and the weekly report detect a USB Ethernet adapter on a USB 2 connection. Such an adapter reports a gigabit link but carries roughly 200 to 300 Mbps, so the link-speed check alone missed it. The fix text covers USB 2 converters.
- The installer's slow-link advice no longer says every USB 2 adapter tops out at 100 Mbps.
- Test runs can record the installer's menu screens (`HOMEWAN_UI_TRANSCRIPT`), so tests check the text shown.

### Report polish (homewan-010)

- No more `MissingPivotFunction` warnings in the report's output and the system log.
- Dates read "9 Oct", not "09 Oct".

### Fix for re-running set-up (homewan-009)

- `homewan apply` failed at "Setting up the database" on any re-run with "token already exists": the check for ntopng's existing 1.x login read the wrong field. InfluxDB lists a 1.x login's user name under `token`; `userName` is its owner. The test stand-in now behaves like the real server, rejecting a duplicate login.
- `tests/run.sh --quiet` prints one line per test group as it goes.
- Telegraf: `skip_processors_after_aggregators` set explicitly, silencing a start-up warning.

### Set-up progress (homewan-008)

- Set-up now prints numbered steps with the time each took, one line per image downloaded and per build step (with its duration), and a live status line showing the latest output, so long builds visibly progress. `--verbose` on `install.sh` or `homewan apply` prints every line. Everything still goes to `/var/log/homewan/deploy.log`.
- On failure, the last lines of the failing step's output appear on screen.

### Weekly report and daily check (homewan-007)

- Weekly report with the previous project's six charts as attachments (speedtest, internet use, Pi usage, drive space, CPU and outdoor temperature, apps per 6 hours) and the top-10 apps table, plus: plan speed lines and an average-vs-plan table, speedtest data use, data cap status with projection, top devices (layout B), drive status, new drives, and drive health. Warnings appear at the top of the email and in the subject.
- Daily check emails once per event: a drive missing, replaced or back; drive health failing or sector counts rising; data cap at 80%, 100% or projected over.
- `homewan report [--dry-run]`; timers `homewan-report.timer` and `homewan-daily.timer`.
- Charts: day ticks now sit at local midnight, and legends sit beside the plot.

### Fixes from the first real install (homewan-006)

- The installer showed no final screen and no error messages after the setup step started: the deploy log line redirected the whole script's error output to /dev/null.
- `homewan doctor` reported missing data that was arriving: the InfluxDB CLI ignores options after the first plain argument, so a trailing `--token` was never read. The token now goes in the environment. `homewan bucket import` had the same fault.
- The installer and `homewan doctor` now warn when the Pi's own connection is slower than the plan (the speedtest cannot measure past it) or the capture port is slower than both directions of the plan together (traffic gets dropped).
- The test stand-in for InfluxDB now rejects a token passed the wrong way, as the real CLI does.

### Deployment (homewan-005)

- After the summary, the installer installs Docker if needed, prepares folders, configures the capture port (left unmanaged by NetworkManager, no addresses), renders all files from `site.conf`, builds the ntopng and tools images, sets up InfluxDB (buckets, retention, one scoped token per writer and reader, ntopng's 1.x login), writes ntopng's settings, starts the containers and installs the timers. It then checks that data arrives and offers a first speedtest.
- New `homewan` command: status, doctor, reconfigure, apply, speedtest, run, secrets, logs, bucket list/add/import, up, down, uninstall.
- Jobs: speedtest (Ookla CLI, including data used per test) and drive health (smartctl), run by systemd timers.
- `install.sh --alongside` installs next to an older stack that is still running; a later reconfigure moves homewan to its usual ports.
- Tests: rendering and Compose validation, a full deploy against stand-ins for Docker and InfluxDB (run twice, to prove repeat runs change nothing), Python unit tests. `tests/run.sh --quiet` prints only failures and exits non-zero on any.
- Not yet: the weekly report and the daily check.

### Fixes from the first preview on a Pi (homewan-004)

- Ports: when the usual ports are taken, each service now gets its own free port. Before, ntopng and Grafana could both be given the same one.
- Ticking "data cap" and then answering that the plan has no limit now drops the goal, so the report has no empty cap section.
- The shared database screen shows the port other programs must use, and warns when it is not 8086.
- In preview mode, the final screen says that saving writes settings only.

### Drives (homewan-003)

- The installer lists drives that are plugged in but not mounted, with the exact `/etc/fstab` line and commands to mount each one at boot (`nofail`, 10-second timeout, `ntfs3` for NTFS). It never edits `/etc/fstab` itself.
- The report covers every mounted drive by default, so drives mounted later appear without a reconfigure. Picking specific drives is still possible.
- Drives that should always be connected are recorded by mount point and filesystem UUID, with an option to email the day one goes missing.
- Drive health: the installer tests each drive with smartctl (installing smartmontools after asking) and offers the drives that respond.

### Installer interview (homewan-002)

- `install.sh` runs the read-only checks and the full interview (goals, network layout, mirror test, plan, data cap, report, email, outdoor temperature, Grafana, shared database, storage), shows a summary, and writes `/etc/homewan/site.conf` and `/etc/homewan/secrets.env`. It sets up no services yet.
- Every run asks every question, prefilled with the last answers. Esc saves a draft and quits; the next run offers to resume it.
- The mirror test listens on the capture port while pinging 9.9.9.9 from the management port, and reports which layout the wiring matches, plus PPPoE.
- `tests/run.sh` covers 11 installer scenarios and the mirror classifier.

Initial repository: specification, README and licence.
