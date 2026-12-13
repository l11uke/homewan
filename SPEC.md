# homewan specification

Version 0.10 (draft for review), 2026-12-13

## 1. Purpose

homewan monitors a home internet connection from a Raspberry Pi and emails a weekly report. It measures speed over time, how much data the household uses and on what, and the health of the Pi itself.

An installer interviews the user, checks their hardware and network, and produces a deployment that fits their home. A person with a Pi, basic SSH skills and an email account can install it without editing files.

## 2. Scope

### 2.1 Features

| Feature | Default | Needs |
|---|---|---|
| Weekly email report | On | An SMTP account (Gmail, Fastmail, iCloud Mail or any SMTP server) |
| Pi health: CPU, memory, temperature | On | Nothing |
| Drive space for every mounted drive, including drives added later | On | Nothing |
| Missing drive warnings, in the report and by email the same day | On when a drive other than the SD card is mounted | Nothing |
| Drive health and temperature (SMART) | Offered when a drive responds | A drive and USB adapter that pass SMART through; smartmontools |
| Speedtest | On, every 4 hours | Plan speed, to estimate the data each test uses |
| Traffic capture and protocol breakdown (ntopng) | On when a working mirror is detected | A switch or router with port mirroring, and a second network interface on the Pi |
| Per-device usage | On with layout B only | Layout B wiring |
| Traffic by device from DNS (section 8.8) | Off | Layout A, Pi-hole v6 on the same Pi with its log folder on the host, and the Pi-hole report on |
| Usage against a data cap, with warning emails between reports | On when the plan has a cap | Traffic capture (layout A or B) and the plan's cap rules (section 7.4.1) |
| Outdoor temperature on the report | Off | A town name or coordinates |
| Weekly Pi-hole report (section 8.7) | Off | Pi-hole v6 on the network |
| Grafana dashboards | Off | Nothing |
| Shared metrics store for other apps on the Pi | Off | Nothing |

### 2.2 Out of scope for version 1

1. Running the Pi inline between modem and router. A Pi fault would take the household offline.
2. Per-device usage for devices on the router's own Wi-Fi. That traffic never crosses a switch port, so it needs flow export from the router, which few home routers offer.
3. Alerts between reports other than data cap warnings, such as a speed drop. The report and `homewan doctor` cover version 1.
4. Hardware other than a Raspberry Pi 4 or 5. Other arm64 or amd64 Debian machines may work but are untested.

## 3. Supported platform

| Item | Requirement |
|---|---|
| Board | Raspberry Pi 4B or 5. 2 GB RAM minimum, 4 GB recommended with traffic capture. |
| OS | Raspberry Pi OS 64-bit, Debian 13 (trixie). Debian 12 (bookworm) supported on a best-effort basis. |
| Storage | 4 GB free for the data folder. The installer refuses NTFS and exFAT for the data folder, and warns when the data folder is on the SD card that it shortens card life. |
| Network interfaces | Layouts A and B: two. The built-in Ethernet port captures; the second interface (USB Ethernet adapter or Wi-Fi) carries the Pi's own traffic. Layout C: one. |
| Time | NTP synchronised. The installer checks `timedatectl`. |

## 4. Network layouts

The installer explains all three layouts, recommends one from the user's answers, and then tests the wiring.

### 4.1 Layout A: mirror between modem and router

```
modem ── [switch port 1, mirrored] ── [switch port 2] ── router ── home network
                    │
             [switch port 3] ── Pi capture interface (no IP address)
```

Sees every byte between the home and the internet. Reports total usage, protocol breakdown and speedtest traffic. Cannot attribute traffic to devices, because the router hides every device behind its public address.

Needs a managed switch with port mirroring between the modem and the router.

### 4.2 Layout B: mirror on the router's LAN side

```
modem ── router ── [switch port 1, mirrored] ── [switch ports 4-8] ── wired devices, access points
                                │
                         [switch port 3] ── Pi capture interface (no IP address)
```

Sees traffic between the router and everything plugged into the switch, with each device's address. Reports usage per device in addition to everything in layout A.

Misses all traffic from devices on the router's own Wi-Fi. Fits homes where the router's Wi-Fi is off and access points connect through the switch, or where most heavy users are wired. The installer states this limit in plain words before the user picks B.

### 4.3 Layout C: no capture

The Pi connects to the network normally. Reports speedtest results and Pi health. Needs no extra hardware.

### 4.4 Choosing a layout

The installer asks:

1. Do you have a managed switch, or a router, that supports port mirroring? No: layout C.
2. Do you want usage per device? No: layout A.
3. Do most devices use the router's own Wi-Fi? Yes: layout A, with the per-device limit explained. No: layout B.

The user can override the recommendation.

### 4.5 Mirror test

After wiring, the installer confirms that the mirror works and identifies which layout it matches:

1. Start `tcpdump` on the capture interface for 15 seconds.
2. Send 5 ICMP echo requests from the management interface to a fixed public address.
3. Read the capture:
   1. No packets at all: the interface has no link or the mirror is off.
   2. Packets, but none of the test echoes: the mirror is on the wrong port.
   3. Test echoes with a private source address in the LAN subnet: layout B.
   4. Test echoes with a public or carrier-grade NAT (100.64.0.0/10) source address: layout A.
   5. PPPoE frames present: record it in `site.conf` and confirm ntopng decodes them.
4. Report the result in plain words. On a mismatch with the chosen layout, offer to switch layouts, retry, or continue as layout C.

## 5. Architecture

### 5.1 Components

Everything runs in one Docker Compose project named `homewan`. The host runs Docker and two systemd timers that start one-off containers. No Python packages or other software are installed on the host, apart from Docker, `tcpdump` and `whiptail`.

| Service | Image | Profile | Network | Role |
|---|---|---|---|---|
| influxdb | `influxdb:2.7.12` | always | bridge, port 8086 published on `INFLUX_BIND` | Stores all metrics |
| telegraf | `telegraf:1.40.1` | always | bridge | Pi health metrics to the `system` bucket |
| redis | `redis:8.6.7-alpine` | capture | host, 127.0.0.1:`REDIS_PORT` | ntopng's settings and cache |
| ntopng | `homewan/ntopng`, built locally on `debian:trixie-slim` from ntop's official Raspberry Pi packages. ntop keeps only recent builds online, so the build takes the newest; `homewan status` shows the version. | capture | host | Captures traffic, writes to the `network` bucket |
| grafana | `grafana/grafana:12.4.12` | grafana | bridge, port `GRAFANA_PORT` | Optional dashboards |
| tools | `homewan/tools`, built locally on `python:3.13-slim-trixie`: Ookla CLI from Ookla's signed apt repository, smartmontools, nfdump, report package | run on demand by `homewan run JOB` | bridge | `speedtest`, `smart`, `report`, `daily`, `pihole-report` and `dnsflow` jobs |
| flows | `homewan/flows`, built locally on `debian:trixie-slim` with Debian's `nfdump` package | `DNSFLOW=yes` | host | Writes one flow record per connection every 5 minutes (section 8.8) |

### 5.1.1 Start-up and restarts

`homewan.service` starts the containers at boot after Docker, with `RequiresMountsFor=DATA_DIR`. When `DATA_DIR` is on the root filesystem, containers also carry `restart: unless-stopped`. When it is on another drive, they carry `restart: "no"`, so Docker never starts them before the drive is mounted.

Timers start jobs through `homewan-run@JOB.service`, which runs `homewan run JOB`. The command passes each job the settings from `site.conf` and only the token that job needs, and for `smart` the selected drives (`--device`) with `SYS_RAWIO` and `SYS_ADMIN`.

### 5.1.2 Packet processing across cores

With capture on, every speedtest's traffic reaches the Pi twice: on its own connection and as the mirrored copy on the capture port. Linux handles each port's incoming packets on one core by default, and on a Pi 4 that core saturates at about 200 Mbps. Deploy sets receive packet steering (`queues/rx-*/rps_cpus`) to all cores on the management and capture ports, and writes `/etc/udev/rules.d/90-homewan-rps.rules` to reapply it at boot and when a port reappears. `homewan doctor` checks it. Measured on a Pi 4 with an AX88179 USB 3 adapter: 150 to 220 Mbps before, 433 Mbps after.

### 5.1.3 Installing alongside another stack

`install.sh --alongside` installs while another monitoring stack still runs. homewan takes free ports, and both ntopng instances can capture from the same port. After the other stack is removed, `homewan reconfigure` moves homewan back to its usual ports: each port goes back to its default when that port is free.

### 5.2 Data flow

```
mirror ──► ntopng ───────────────────────► influxdb: network
homewan-speedtest.timer ──► tools speedtest ──► influxdb: network
telegraf ────────────────────────────────► influxdb: system
homewan-report.timer ──► tools report ──reads network, system──► SMTP ──► recipient
other apps (optional) ───────────────────► influxdb: their own bucket
mirror ──► flows ──► DNSFLOW_DIR/flows ─┐
Pi-hole log folder (read-only) ─────────┴► tools dnsflow (hourly) ──► DNSFLOW_DIR/dnsflow.sqlite, influxdb: network
homewan-pihole-report.timer ──► tools pihole-report ──reads Pi-hole API, dnsflow.sqlite──► SMTP
```

### 5.3 Files on the Pi

| Path | Contents | Owner and mode |
|---|---|---|
| `/opt/homewan` | Git checkout of a tagged release | root, 755 |
| `/etc/homewan/site.conf` | Every setting from the interview | root, 644 |
| `/etc/homewan/secrets.env` | Generated passwords and tokens, SMTP password | root, 600 |
| `/etc/homewan/devices.csv` | Optional MAC address to device name map, layout B | root, 644 |
| `DNSFLOW_DIR` (default `DATA_DIR/dnsflow`) | `flows/` (5-minute flow files) and `dnsflow.sqlite`, section 8.8 | root, 755 |
| `/etc/homewan/rendered/` | Files generated from templates: telegraf.conf, Grafana provisioning | root, 755 |
| `DATA_DIR` (default `/var/lib/homewan`) | influxdb, redis, ntopng and grafana data, as bind mounts | root, 755 |
| `/etc/systemd/system/homewan-*.{service,timer}` | Rendered timer units | root, 644 |
| `/usr/local/bin/homewan` | Symlink to `/opt/homewan/bin/homewan` | root |

The repo holds code and templates only. No file in the repo holds a value specific to one home.

## 6. Configuration model

### 6.1 Rules

1. Every value specific to a home comes from an answer in the interview. On a first install the installer asks every question. When `site.conf` exists, `install.sh` and `homewan reconfigure` first ask how to go through the settings:
   1. **Keep current settings, ask only about new ones** (default). A screen answered in an earlier run takes its current value without showing. Screens for settings added since then show, as do failure and retry screens and the final confirmation, which lists every setting that changes. Information screens, the test email and the first speedtest are skipped. `/etc/homewan/answers.asked` records the screens answered in completed runs; an install from before that file treats any `site.conf` key missing from the file as new.
   2. **Review every setting**: every question shows, prefilled with the current value, so pressing Enter keeps it.

   Only commands that change no settings (`apply`, `update`, `status`, `doctor`) skip the interview.
2. The installer writes `site.conf` and `secrets.env` from the answers. Hand edits survive, because `homewan apply` re-renders everything from these two files, and the next interview prefills from them.
3. Both files use `KEY=value` lines, so bash, systemd `EnvironmentFile` and Compose `--env-file` read them without a parser.
4. Every other configuration file is rendered from a template in `/opt/homewan/templates` into `/etc/homewan/rendered`.
5. Fixed names (bucket names, measurement names) live in code.
6. `site.conf` starts with `HOMEWAN_CONFIG_VERSION`. A newer release migrates older files on `homewan update`.
7. The installer generates every password and token with `openssl rand`. The user types only their SMTP password. A reinstall keeps existing generated secrets unless the user asks to rotate them.

### 6.2 site.conf keys

| Key | Example | Set by |
|---|---|---|
| `HOMEWAN_CONFIG_VERSION` | `1` | Installer |
| `GOALS` | `speed,usage,apps,cap,health` | Interview, phase 1 |
| `LAYOUT` | `wan_mirror`, `lan_mirror` or `none` | Interview |
| `CAPTURE_IFACE` | `eth0` | Interview, from detected interfaces |
| `MGMT_IFACE` | `eth1` | Interview, defaults to the interface with the lowest-metric default route |
| `LAN_SUBNET` | `192.168.1.0/24` | Detected from `MGMT_IFACE` |
| `WAN_ENCAP` | `none` or `pppoe` | Mirror test |
| `MIRROR_TEST` | `WAN`, `LAN`, `NO_PACKETS`, `NO_ECHO`, `OTHER` or `skipped` | Mirror test result |
| `TZ` | `Australia/Brisbane` | Detected, confirmed |
| `DATA_DIR` | `/var/lib/homewan` | Interview |
| `INFLUX_ORG` | `homewan` | Default, editable |
| `INFLUX_BIND` | `127.0.0.1` | Default. `0.0.0.0` when the user opts to reach InfluxDB from other machines. |
| `INFLUX_PORT` | `8086` | Default, moved when in use |
| `RETENTION_DAYS` | `90` | Interview |
| `FEATURES` | `report,health,speedtest,capture` | Interview |
| `SPEEDTEST_INTERVAL_HOURS` | `4` | Interview, with estimated monthly data use shown |
| `PLAN_DOWN_MBPS`, `PLAN_UP_MBPS` | `100`, `20` | Interview |
| `CAP_ENABLED` | `yes` or `no` | Interview |
| `CAP_COUNTS` | `down` or `down_up` | Interview |
| `CAP_PERIOD` | `monthly`, `rolling_30` or `daily` | Interview |
| `CAP_RESET_DAY` | `1`, monthly periods only | Interview |
| `CAP_START_DATE` | `2026-10-01`, `rolling_30` periods only | Interview |
| `CAP_SPLIT` | `yes` or `no` | Interview |
| `CAP_GB` | `500`. The total allowance when the plan has no peak and off-peak split. | Interview |
| `CAP_PEAK_GB`, `CAP_OFFPEAK_GB` | `100`, `200` | Interview, split plans only |
| `CAP_PEAK_HOURS` | `07:00-01:00` | Interview, split plans only |
| `CAP_OVER_ACTION` | `slowed`, `charged` or `cut_off` | Interview |
| `CAP_ADJUST_PERCENT` | `0` | Interview, optional |
| `CAP_WARNINGS` | `yes` or `no` | Interview |
| `REPORT_DAY`, `REPORT_TIME` | `Mon`, `08:00`, in `TZ` | Interview |
| `REPORT_TO` | `someone@example.com` | Interview, comma-separated list allowed |
| `SMTP_PRESET` | `gmail`, `fastmail`, `icloud` or `custom` | Interview |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_FROM` | `smtp.gmail.com`, `465`, `ssl` | Interview, from the preset or typed for custom |
| `LOCATION_NAME`, `LOCATION_LAT`, `LOCATION_LON` | `Brisbane`, `-27.47`, `153.03` | Interview, looked up from a town name through the Open-Meteo geocoding API |
| `DISK_MODE` | `all` or `selected` | Interview |
| `DISK_MOUNTS` | `/,/media/usb`, `selected` mode only | Interview, from mounted filesystems |
| `DISK_EXPECTED` | `/media/usb=1A2B3C4D5E6F7A8B` | Interview. Mount point and filesystem UUID of each drive that should always be connected. |
| `DISK_WARNINGS` | `yes` or `no` | Interview |
| `SMART_DEVICES` | `usb-Example_HDD_0001-0:0:sat` | Interview. `/dev/disk/by-id` name and smartctl device type of each drive whose health the report shows. |
| `NTOPNG_PORT` | `3001` | Default, moved when in use |
| `GRAFANA_PORT` | `3000` | Default, moved when in use |
| `REDIS_PORT` | `6380` | Default, moved when in use |
| `SHARED_BUCKETS` | `media` | `homewan bucket add` |
| `PIHOLE_REPORT`, `PIHOLE_URL`, `PIHOLE_THREAT_LISTS`, `PIHOLE_REPORT_DAY`, `PIHOLE_REPORT_TIME`, `PIHOLE_NEW_DOMAIN_WEEKS` | `yes`, `http://localhost:8080`, `2`, `Mon`, `08:05`, `4` | Interview (section 8.7.1); `PIHOLE_NEW_DOMAIN_WEEKS` by hand |
| `DNSFLOW`, `PIHOLE_LOG_DIR`, `DNSFLOW_DIR`, `DNSFLOW_RETENTION_DAYS`, `DNSFLOW_MATCH_MINUTES`, `DNSFLOW_STICKY_HOURS` | `yes`, `/srv/pihole/log`, `/media/usb/homewan/dnsflow`, `30`, `60`, `24` | Interview (section 8.8.2); the last two by hand |

### 6.3 secrets.env keys

| Key | Purpose |
|---|---|
| `INFLUX_ADMIN_PASSWORD` | InfluxDB web login for the `admin` user |
| `INFLUX_OPERATOR_TOKEN` | Full control. Used only by the `homewan` command. |
| `INFLUX_TOKEN_TELEGRAF` | Write `system` |
| `INFLUX_TOKEN_SPEEDTEST` | Write `network` |
| `INFLUX_TOKEN_REPORT` | Read `network` and `system` |
| `INFLUX_TOKEN_GRAFANA` | Read all buckets |
| `NTOPNG_INFLUX_PASSWORD` | ntopng's InfluxDB 1.x login, write `network` |
| `NTOPNG_ADMIN_PASSWORD` | ntopng web login |
| `GRAFANA_ADMIN_PASSWORD` | Grafana web login |
| `SMTP_PASSWORD` | Typed by the user |
| `PIHOLE_PASSWORD` | Typed by the user when Pi-hole has a password; empty otherwise |
| `INFLUX_TOKEN_DNSFLOW` | Write `network`. Generated when `DNSFLOW=yes`. |

`homewan secrets` prints the web logins after asking for sudo. Tokens for shared buckets print once, when created.

## 7. Installer

### 7.1 Entry point

```
sudo git clone https://github.com/l11uke/homewan /opt/homewan
sudo /opt/homewan/install.sh
```

The installer is bash with whiptail screens. whiptail ships with Raspberry Pi OS. `install.sh --answers FILE` exists for the automated test suite only: it refuses to run unless `HOMEWAN_TEST=1` is set, so no real install skips the interview.

Each phase saves answers to `/etc/homewan/answers.draft`. Quitting and rerunning resumes where the user stopped. The installer changes nothing on the system before the user confirms the summary in phase 5, apart from installing `tcpdump` for the mirror test after asking.

### 7.2 Phase 0: checks (read-only, no questions)

| Check | Fails when | Result |
|---|---|---|
| Running as root | Not root | Stop |
| Architecture | Not aarch64 or x86_64 | Stop |
| OS | Not Debian 12 or 13 based | Warn |
| RAM | Under 2 GB | Warn, and recommend layout C |
| Interfaces | Lists each with link state, addresses, default route | Shown in phase 2 |
| Docker | Absent or older than 24 | Offer install in phase 6 |
| Ports in use | Any homewan default port taken | Pick the next free port |
| Existing install | `/etc/homewan/site.conf` present | Switch to reconfigure mode |
| Old stacks | Containers named influxdb, grafana, ntopng or telegraf outside homewan | Stop and name them. The user removes them first. |
| Time sync | NTP off | Warn |
| Filesystems | Lists real mounts with type and free space | Shown in phase 4 |

### 7.3 Phase 1: goals and prerequisites

1. Ask what the user wants: speed history, usage totals, usage by app, usage by device, Pi health, a monthly cap check.
2. Map the goals to a feature set and show a checklist of what each one needs (section 2.1), with the hardware it needs and roughly what it costs.
3. The user ticks what they have. Goals whose prerequisites are missing get removed or flagged "set up later". The user can save and quit to buy hardware.

### 7.4 Phase 2: network design

1. Explain the three layouts with the diagrams in section 4 and recommend one (section 4.4).
2. Pick the capture interface. Candidates are interfaces with link and no address. Explain that the capture interface carries no IP address.
3. Pick the management interface. Default: the interface with the lowest-metric default route. Warn when two default routes exist and show which one the speedtest will measure.
4. Show wiring steps for the chosen layout, including the mirror settings for common switches (TP-Link Easy Smart, Netgear Plus) and a generic description for others.
5. Run the mirror test (section 4.5).
6. Ask the plan speeds.
7. Ask about the data cap (section 7.4.1). With layout C, the installer explains that it can't track a cap without traffic capture and skips these questions.

#### 7.4.1 Data cap questions

| # | Question | Answers |
|---|---|---|
| 1 | Does your plan have a data limit? | Yes or no. No skips the rest. |
| 2 | How is it counted? | Downloads only, or downloads plus uploads |
| 3 | What period does it reset on? | Monthly on a set day, every 30 days from a start date, or daily |
| 4 | Is the allowance split into peak and off-peak hours? | No: one total in GB. Yes: the peak allowance, the off-peak allowance and the peak hours. |
| 5 | What happens at the limit? | Slowed down, charged per extra GB, or cut off. Changes only the warning wording. |
| 6 | Optional: adjust homewan's count by a percentage? | Default 0. For users who compare with their ISP's meter and see a steady gap. |
| 7 | Send warning emails between reports? | Default yes (section 8.5) |

The installer explains that homewan's count can differ from the ISP's meter by a few percent, because the two count network overhead differently.

### 7.5 Phase 3: features and schedule

1. Speedtest interval, with the estimated monthly data use for the plan speed. Example: a 100/20 Mbps plan uses about 150 MB a test, so every 4 hours costs about 27 GB a month.
2. Report recipient, day and time.
3. Email provider: Gmail, Fastmail, iCloud Mail or custom. Outlook.com is left out: since September 2024 it requires OAuth sign-in for SMTP, which homewan does not support. Each preset fills host, port and security, and shows how to create an app password. The installer sends a test email from the host before continuing.
4. Outdoor temperature: optional, by town name.
5. Grafana: optional.
6. Shared metrics store: optional, with the InfluxDB org name and bind address.

### 7.6 Phase 4: storage

1. Show real filesystems with type and free space.
2. Recommend a USB SSD on ext4 when present, otherwise the SD card.
3. Refuse NTFS and exFAT for the data folder. For any folder under a removable mount, add a systemd mount dependency, so the stack waits for the drive and never writes into an empty mount-point folder.
4. Ask the retention period, with an estimated size.
5. Traffic by device from DNS: offered with layout A when the Pi-hole report is on (section 8.8.2). It comes after the data folder, which sets its default folder.

#### 7.6.1 Drives

1. List filesystems on attached drives that are not mounted (from `lsblk`). For each, show the commands that mount it now and at every boot: a mount folder under `/media`, an `/etc/fstab` line using the filesystem UUID with `nofail` and `x-systemd.device-timeout=10s`, and `mount -a`. NTFS uses the kernel `ntfs3` driver and the invoking user's uid and gid. The installer never edits `/etc/fstab`. The user continues, or saves and quits to mount the drives first.
2. Ask which drives the report covers: every mounted drive, including drives mounted later (default), or a chosen list.
3. Ask which drives should always be connected. Each is recorded as mount point and filesystem UUID, so a different drive mounted at the same folder counts as missing. Ask whether to email the day one goes missing.
4. List whole drives other than SD cards and eMMC. Offer a health test: install smartmontools after asking, query each drive with `smartctl` (automatic device type, then SAT for USB adapters), show health and temperature for drives that respond, and ask which to include. Drives that do not respond are listed with the reason.

### 7.7 Phase 5: summary

One screen lists every choice, the ports, the data folder and the expected data use. Confirming writes `site.conf` and `secrets.env`. Nothing else has changed up to this point.

### 7.8 Phase 6: deploy

1. Install Docker from Docker's apt repository when absent.
2. Configure the capture interface: no IP address, NetworkManager unmanaged, up at boot.
3. Render templates.
4. Build `homewan/ntopng` and `homewan/tools`. This takes several minutes on a Pi 4. The installer shows progress.
5. Start InfluxDB. Its first-start setup creates the org, the admin user and the operator token from `secrets.env`. An init script creates the `network` and `system` buckets with the chosen retention.
6. Create the scoped tokens and ntopng's 1.x login, and write the token values into `secrets.env`.
7. With capture on: start Redis, write ntopng's settings (section 8.1), then start ntopng.
8. Start Telegraf, and Grafana when enabled.
9. Install and enable the timers.

### 7.9 Phase 7: verify

| Check | Pass |
|---|---|
| Containers | Every enabled service running and healthy |
| Telegraf | A point in `system` within 60 seconds |
| ntopng | A point in `network` within 5 minutes |
| Speedtest | One run now, and its point in `network` |
| Report | `homewan report --now` sends, marked as a partial first report |
| Flows | With `DNSFLOW=yes`: a finished 5-minute flow file within 6 minutes, then one `dnsflow` run |
| Timers | Next run times shown |

The final screen shows the web addresses, where the passwords are, and `homewan doctor` for later checks.

## 8. Implementation notes

### 8.1 ntopng settings without the web interface

ntopng reads its InfluxDB settings from Redis (ntopng source, `scripts/lua/modules/timeseries/ts_utils_core.lua`). The installer sets these before ntopng's first start:

| Redis key | Value |
|---|---|
| `ntopng.prefs.timeseries_driver` | `influxdb` |
| `ntopng.prefs.ts_post_data_url` | `http://127.0.0.1:INFLUX_PORT` |
| `ntopng.prefs.influx_dbname` | `network` |
| `ntopng.prefs.influx_auth_enabled` | `1` |
| `ntopng.prefs.influx_username` | `ntopng` |
| `ntopng.prefs.influx_password` | `NTOPNG_INFLUX_PASSWORD` |
| `ntopng.user.admin.password` | MD5 of `NTOPNG_ADMIN_PASSWORD` |

ntopng supports InfluxDB 2 only through the 1.x compatibility interface. InfluxDB 2.7 maps each bucket to a 1.x database of the same name automatically.

It also sets `ntopng.prefs.admin_password_changed` to `1`, which skips the forced password change at first login (ntopng source, `scripts/lua/change_password.lua`).

ntopng copies its settings to `runtimeprefs.json` in its data folder and restores them from that file at start-up (`prefs_dump_utils.lua`). The installer deletes the file after writing new values, so a changed password is not undone at the next start.

ntopng options: `--interface=CAPTURE_IFACE`, `--http-port=NTOPNG_PORT`, `--local-networks=LAN_SUBNET`, `--redis=127.0.0.1:REDIS_PORT`, `--data-dir=/var/lib/ntopng`, `--dont-change-user`.

### 8.2 Speedtest

The `tools` image installs the Ookla CLI from Ookla's signed apt repository. Each run writes `download`, `upload`, `ping`, `jitter`, `packet_loss` and `bytes_used` to the `speedtest` measurement. The report shows speedtest traffic on its own line. nDPI labels it `Ookla`.

### 8.3 Telegraf

`hostname = "homewan"` in the agent section, so every point carries the same host tag across container rebuilds. Drives come through a read-only `/hostfs` mount with `rslave` propagation, so drives mounted after Telegraf starts appear without a restart. With `DISK_MODE=all`, `inputs.disk` reports every real filesystem (ignoring tmpfs, overlay, squashfs and similar); with `selected`, only `DISK_MOUNTS`. Telegraf runs as root so it can read mounts under `/media`. Drive health is read by the `smart` job in the tools container (hourly timer), because the Telegraf image has no smartctl. It writes measurement `smart` to the `system` bucket with the Telegraf token.

### 8.4 Report

The report is a Python package in the `tools` image (`homewan_tools.report`), run weekly by `homewan-report.timer` at `REPORT_DAY REPORT_TIME` in `TZ` (`Persistent=true`, so a report missed while the Pi was off is sent at the next boot). It covers the 7 days before it runs.

Charts are PNG attachments, numbered in reading order: `1-speedtest`, `2-internet-use`, `3-pi-usage`, `4-drive-space`, `5-temperature`, `6-apps-by-6-hours`. The email body holds the summary tables and, at the top, any warnings. Volumes are in decimal gigabytes (10^9 bytes), as providers count them. Day ticks sit at local midnight. Charts over time shade night, 18:00 to 06:00 local, light grey.

Before the job starts, the `homewan` command writes `DATA_DIR/state/host.json`: each expected drive's status (by filesystem UUID), mounted drives that are not on the expected list, and the link speeds of both ports. The container cannot see these itself.

`homewan report --dry-run` builds the report and saves the email and charts to `DATA_DIR/state/report-preview/` without sending.

Each section runs only when its feature is on:

| Section | Feature |
|---|---|
| Speed trend against plan speed | speedtest |
| WAN usage, cumulative, with the speedtest share shown separately | capture |
| Data cap: usage this period, allowance left, days left, projected usage at reset from the last 7 days, and speedtest data this period. Peak and off-peak on separate lines for split plans. Labelled "measured by homewan". For plans that count downloads only, the figure still counts both directions and says so: on a mirror between modem and router, ntopng cannot reliably tell the two apart. | capture, cap set |
| Protocol breakdown by 6-hour window, and the top-10 table | capture |
| Top 10 devices by usage | capture, layout B |
| CPU, memory and disk use | health |
| Storage per disk | health |
| CPU temperature, with outdoor temperature when enabled | health |
| Missing drives: each expected drive that is absent, or replaced by a different filesystem | `DISK_EXPECTED` set |
| New drives: mounted drives that are not on the expected list, with the command to add them | always |
| Drive health: SMART status and temperature per drive, and a warning for any failing attribute | `SMART_DEVICES` set |

SMTP settings come from `site.conf`. Charts carry the local time zone from `TZ`.

Flux rules carried over from the previous project:

1. Counter totals use `difference(nonNegative: true) |> sum()` with no daily `aggregateWindow`, which splits at UTC midnight and drops data.
2. A bare `group()` goes directly before `top()`.
3. The InfluxDB client timeout is 60 seconds.

### 8.5 Daily check

A daily timer, `homewan-daily.timer`, runs the `daily` job at 07:00 in `TZ` when `CAP_WARNINGS=yes` or `DISK_WARNINGS=yes`. All events found in one run go out in one email. Sent events are recorded in `DATA_DIR/state/daily.json`; a failed send leaves the record unchanged, so the next run tries again.

Drive checks, with `DISK_WARNINGS=yes`: email once when an expected drive is missing or replaced, and once when it returns. With `SMART_DEVICES` set, also email once when a drive's SMART status changes to failing.

Data cap checks, with `CAP_WARNINGS=yes`: compute usage for the current period with the same query as the report, apply `CAP_ADJUST_PERCENT`, and email once per period for each of these events:

1. Usage crosses 80% of an allowance.
2. Usage crosses 100% of an allowance.
3. The 7-day projection exceeds an allowance before the reset date, sent at most once per period.

Each event is recorded in a small state file in `DATA_DIR`, so a warning never repeats. Split plans track peak and off-peak separately.

### 8.6 Shared metrics store

`homewan bucket add NAME [--retention DAYS]` creates a bucket and a write-only token, prints the token once, and adds `NAME` to `SHARED_BUCKETS`. Grafana's data source reads all buckets. `homewan bucket list` shows each bucket, who writes to it and its size.

### 8.7 Pi-hole report

A separate weekly email about DNS activity, read from a Pi-hole v6 server's API. Optional: off unless the user turns it on and the installer reaches Pi-hole. It covers the 7 days before it runs.

#### 8.7.1 Configuration

Interview, in phase 3 after the email settings:

1. "Do you run Pi-hole version 6?" If yes, ask for its web address as the Pi reaches it (default `http://localhost`; for Pi-hole in Docker, the host port mapped to port 80), then check it with `lib/py/pihole_probe.py`. If Pi-hole asks for a password, ask for the admin password or an app password. Versions below 6 are refused. On failure: enter the address again, turn the report off, or keep the address anyway.
2. "Which blocklists catch security threats?" A checklist of Pi-hole's block lists by comment (or address). On a first run, lists whose comment mentions threat, malware, phishing, URLhaus, security or TIF start ticked. Only ticked lists count as threats.
3. Day and time, defaulting to the weekly report's day and five minutes after its time.

| Key | File | Default | Purpose |
|---|---|---|---|
| `PIHOLE_REPORT` | site.conf | `no` | `yes`: send the Pi-hole email |
| `PIHOLE_URL` | site.conf | empty | Pi-hole base URL as the Pi reaches it |
| `PIHOLE_THREAT_LISTS` | site.conf | empty | Comma-separated block list IDs that count as threats |
| `PIHOLE_REPORT_DAY`, `PIHOLE_REPORT_TIME` | site.conf | weekly report day, time + 5 min | Schedule, in `TZ` |
| `PIHOLE_NEW_DOMAIN_WEEKS` | site.conf | `4` | Weeks of history that decide a domain is new. Not asked; edit site.conf to change. |
| `PIHOLE_PASSWORD` | secrets.env | empty | Admin or app password; empty when Pi-hole has none |

The job is `pihole-report`, run by `homewan-pihole-report.timer` through `homewan-run@pihole-report.service` (`Persistent=true`). `homewan run pihole-report --dry-run` saves the email to `DATA_DIR/state/report-preview/pihole-report.eml` without sending it or updating history. The container runs with host networking, so a Pi-hole on the same Pi is reachable at `localhost`, and gets no database token. With `DNSFLOW=yes` it also mounts `DNSFLOW_DIR` read-only and gets `INFLUX_TOKEN_REPORT` (read) for the capture check (section 8.8.5). `homewan doctor` checks that Pi-hole answers when the report is on.

#### 8.7.2 Data sources

| Data | Endpoint |
|---|---|
| Totals, this week and last | `GET /api/stats/database/summary?from&until` |
| Last week's queries per device | `GET /api/stats/database/top_clients?from&until&count=1000` |
| This week, per query | `GET /api/queries?from&until&length&start&cursor&disk=true`, paged 10,000 at a time, one pass |
| Device names | The name Pi-hole attaches to each query (reverse DNS and Local DNS records), else the comment on a client entry keyed by that IP (`GET /api/clients`), else the IP address |
| Groups | `GET /api/clients`, `GET /api/groups`. A device with no client entry is in Default. |
| Health | `GET /api/info/version`, `GET /api/dns/blocking`, gravity size and last update from `GET /api/stats/summary` |
| Threat list names | `GET /api/lists?type=block` |
| Which lists hold a blocked domain | `GET /api/search/{domain}?N=100` |

A device is a client IP address. Pi-hole in a Docker bridge network sees no MAC addresses, so the report never relies on them.

A threat is a query with status `GRAVITY` or `GRAVITY_CNAME` blocked by a list in `PIHOLE_THREAT_LISTS`. Pi-hole documents each query's `list_id` as the blocking list's ID, but Pi-hole 6.6 records `-3` for gravity blocks. So when `list_id` is not a known list ID, the report looks the blocked domain up with `GET /api/search/{domain}` and uses the IDs of the block lists that hold it. Lookups are remembered for 7 days in `DATA_DIR/state/pihole/listmatch.json`, and at most 5,000 domains are looked up per run; the email says how many went unchecked.

Domains are collapsed to their registrable base domain (`ads.example.co.uk` becomes `example.co.uk`) with the Public Suffix List snapshot bundled in `tldextract`; nothing is downloaded for this. Local names, `.arpa` lookups and service records have no base domain and are left out of new domains and categories. Full domains appear in the threats and new-device tables.

State lives in `DATA_DIR/state/pihole/`: `history.json` (for each of the last `PIHOLE_NEW_DOMAIN_WEEKS` runs, the devices seen and each device's base domains) and `lists/` (the category list cache). History is saved only after a successful send. A run less than 3 days after the last stored one replaces it, so sending twice in a week does not count that week as history.

#### 8.7.3 Sections

| # | Section | Content |
|---|---|---|
| 0 | Warnings | At the top: blocking not enabled; blocklists not updated in 14 days. If Pi-hole cannot be read at all, the email holds only that warning and the subject reads "Pi-hole unreachable". |
| 1 | Health and totals | Pi-hole version, blocking state, blocklist size and update date, threat lists; queries, blocked, blocked share and devices, this week against last week |
| 2 | Threats blocked | Total; per device (blocks, distinct domains); top 10 threat domains with the devices that asked for them. "None this week" or "No threat lists chosen" otherwise |
| 3 | Devices | Every device that queried this week, busiest first: name, IP, groups, queries, blocked share, threat blocks, change in queries from last week |
| 4 | New and unknown devices | Devices first seen this week (from the second run on) and devices with no name, each with its first query time, query count and top 10 domains |
| 5 | New domains | Per device seen before, base domains it asked for this week that it did not ask for in the stored weeks: count and top 5. Reads "Building history: N of 2 weeks" until two earlier runs are stored |
| 6 | Categories | Household queries by category with shares, including Uncategorised; per device, its top 3 categories and its uncategorised share |
| 7 | Internet use by device | With `DNSFLOW=yes` (section 8.8.5) |
| 8 | DNS outside Pi-hole | With `DNSFLOW=yes` (section 8.8.5) |

Subject: `homewan Pi-hole: N threats blocked`, plus `, N new devices` and `(N warnings)` when there are any.

#### 8.7.4 Categories

Each base domain gets one category, from the first source that names it or a parent domain:

1. `/etc/homewan/categories.csv` (`domain,category`, `#` comments), written by the user and mounted read-only into the job when present.
2. Public lists, downloaded by the job when the cached copy is over 7 days old; a failed download falls back to the cached copy. In priority order: Block List Project (Unlicense) porn, gambling, piracy, torrent, crypto, drugs, Facebook, TikTok, Twitter, WhatsApp; HaGeZi native tracker lists (GPL-3.0) for Amazon, Apple, Samsung, LG webOS, Roku, Microsoft, TikTok, Xiaomi, Huawei, OPPO/Realme and Vivo, as "Device telemetry: vendor"; Block List Project smart TV, tracking and ads. The lists are downloaded at run time and never shipped with homewan.
3. Otherwise Uncategorised.

Security lists (malware, phishing, scams) are deliberately not categories: threats come from the user's own Pi-hole threat lists in section 2, and a second, noisier source here contradicted it on the first live run (the Block List Project malware list, 2.6 million lines, named domains HaGeZi TIF did not block).

Lists are read line by line and only names this week's domains need are kept, so memory stays small. Per-device shares are of the device's queries; local names and reverse lookups make up the remainder. The email states that a category describes what a domain is known for, not what anyone did, and says how many lists could not be downloaded.

#### 8.7.5 Out of scope

1. Anomaly detection against a baseline. Revisit after several months of history.
2. Charts. The email is tables only.
3. Changing anything in Pi-hole. The job only reads.

#### 8.7.6 To verify on a live Pi-hole

1. Done (Pi-hole 6.6, 28 Nov 2026): paging with `disk=true`, `start` and `cursor` returns the whole week; a week of about 78,000 queries took 84 seconds on a Pi 4, categories included. `list_id` on gravity blocks is `-3`, hence the search lookup above.
2. Time taken by the first run's list searches on a busy week.
3. Done (29 Nov 2026): a week's query pages can hold bytes that are not valid UTF-8. The client decodes replies with invalid bytes replaced and accepts control characters in strings.

### 8.8 Traffic by device from DNS

With layout A the mirror sits outside the router, which hides every device behind one public address. When Pi-hole runs on the same Pi, homewan matches each internet connection to the device that looked up its address, and to the name it looked up. The results appear in the Pi-hole report (section 8.7.3, sections 7 and 8).

A three-day trial in one home (Dec 2026, 222 GB) attributed 74% of bytes to one device, 15% to a probable device, and left 10% unattributed.

#### 8.8.1 Requirements

1. `LAYOUT=wan_mirror`. Layout B already sees device addresses; layout C captures nothing.
2. Pi-hole v6 on this Pi, with the Pi-hole report on (`PIHOLE_REPORT=yes`).
3. Pi-hole's log folder on the host, with query logging on (`dns.queryLogging`, Pi-hole's default). Pi-hole in Docker needs `/var/log/pihole` bind-mounted to a host folder; without it the log disappears whenever the container is recreated.
4. IPv4. IPv6 flows and AAAA answers are ignored in version 1.

#### 8.8.2 Configuration

Interview, in phase 4 after the retention question, when requirements 1 and 2 hold:

1. Explain the feature, its accuracy, and that it adds a capture container and an hourly job.
2. Find Pi-hole's log folder: the host source of the `/var/log/pihole` mount of a running container whose image is `pihole/pihole`, else `/var/log/pihole`. Check with `lib/py/pihole_logdir.py` that `pihole.log` there holds `reply` lines with IPv4 addresses and changed within the last hour. If the container has no such mount, show the Compose line that adds one and offer to leave the feature off until then.
3. Ask where to keep flow files and the database, default `DATA_DIR/dnsflow`. On a filesystem refused for `DATA_DIR` (section 7.6), such as NTFS, the installer warns and accepts the folder when the user confirms: the data is short-term and rebuilds itself. `homewan.service` waits for its mount too.
4. Ask how many days of detail to keep, default 30, with an estimate of about 50 MB a day (to be confirmed, section 8.8.8).

| Key | File | Default | Purpose |
|---|---|---|---|
| `DNSFLOW` | site.conf | `no` | `yes`: run the flows container and the `dnsflow` job |
| `PIHOLE_LOG_DIR` | site.conf | empty | Host folder holding `pihole.log`, mounted read-only into the job |
| `DNSFLOW_DIR` | site.conf | `DATA_DIR/dnsflow` | Flow files and `dnsflow.sqlite` |
| `DNSFLOW_RETENTION_DAYS` | site.conf | `30` | Days of flow files and database rows kept |
| `DNSFLOW_MATCH_MINUTES` | site.conf | `60` | Look-back for a DNS answer before a connection starts. Not asked. |
| `DNSFLOW_STICKY_HOURS` | site.conf | `24` | Fallback look-back for devices that cache answers longer. Not asked. |
| `INFLUX_TOKEN_DNSFLOW` | secrets.env | generated | Write `network` |

Turning the feature off stops the container and the timer and keeps `DNSFLOW_DIR` until `homewan uninstall --purge`.

#### 8.8.3 Flow capture

The `flows` service (in `compose.yml` only when `DNSFLOW=yes` and layout A, host networking, `NET_RAW`, `NET_ADMIN`, and `IPC_LOCK` so nfpcapd can lock its packet ring in memory) runs:

```
nfpcapd -i CAPTURE_IFACE -w /flows -S 1 -t 300 -e 300,60 -b 64 -I homewan "FILTER"
```

`FILTER` is `ip or (pppoes and ip)`: plain IPv4 and IPv4 inside PPPoE, whatever the mirror test recorded in `WAN_ENCAP`. (Version 0.10 chose the filter from `WAN_ENCAP`, and a home whose mirror test missed PPPoE captured nothing.) nfpcapd decodes PPPoE; softflowd does not, which rules it out. `-e 300,60` ends a flow record after 5 minutes of activity or 60 seconds of silence, so a long download becomes a chain of 5-minute records. Files rotate every 5 minutes into dated folders under `DNSFLOW_DIR/flows`.

nfpcapd names the file it writes on shutdown with a 1970 date. Every step reads flow timestamps, never file or folder names. nfpcapd's drop counter wraps and is not reported; completeness is checked against ntopng's totals instead (section 8.8.8).

#### 8.8.4 The dnsflow job

`homewan-dnsflow.timer` runs `homewan run dnsflow` hourly at 7 minutes past (`Persistent=true`). The container gets `PIHOLE_LOG_DIR` read-only, `DNSFLOW_DIR` read-write, host networking for Pi-hole's API, `PIHOLE_PASSWORD` and `INFLUX_TOKEN_DNSFLOW`. A lock file in `DNSFLOW_DIR` stops overlapping runs. Each run:

1. **Reads new DNS lines** from `pihole.log` and `pihole.log.1` (plain or `.gz`), from the stored position onwards. Log lines carry no year: the job takes the current year and steps back one for December lines read in January. It stores query lines (time, client, name, type) and reply chains: a `reply NAME is <CNAME>` line and the reply lines that follow it in the same second belong to the name the client asked for, so a CDN address maps back to the name the device used.
2. **Imports finished flow files** it has not imported yet (by path and size), decoded with `nfdump -q -N`. `nfcapd.current.*` is skipped.
3. **Finds the WAN address** for each hour, starting from the addresses already found for that hour or the hour before. Every flow has the WAN address at one end, so it is the public address with the most distinct peers. When at least 5% of the hour's flows (and 50 or more) have no end in the set, the busiest address among them joins it: that is the old or new address after a PPPoE change. Home LAN, loopback, link-local and multicast addresses never count; carrier-grade NAT addresses can. The other end of each flow is the remote address; flows with no WAN end are skipped and counted.
4. **Joins flow records into connections**: same protocol, remote address, remote port and WAN port, starting no more than 120 seconds after the connection's last record ended. A connection keeps the match made at its start, across runs. Flows on port 53 or 853 are DNS, not use by a device, and are left out of connections.
5. **Matches each new connection** at its start time:
   1. Names whose answers held the remote address within `DNSFLOW_MATCH_MINUTES` before the start (plus 5 seconds), and the clients that asked for any of those names in the same span. One client: attributed. Several: probable, credited to the client that asked most recently. The domain recorded is the base domain of the name that client asked for.
   2. No answer in that span: the latest answer within `DNSFLOW_STICKY_HOURS`, and the clients that asked for that name in that span. One client: attributed. Several: probable.
   3. Otherwise unattributed.
6. **Counts DNS sent outside Pi-hole**: flows to port 53 or 853 on any resolver other than Pi-hole's upstreams (read from Pi-hole's API, `GET /api/config/dns/upstreams`), and to port 443 on a short list in code of public resolvers' DNS-over-HTTPS addresses. Each WAN-to-resolver flow counts as one lookup, per resolver per hour. When Pi-hole cannot be read, the run matches traffic as usual, skips this count and records a warning. DNS-over-HTTPS bytes also stay in the usage figures.
7. **Writes** to InfluxDB `network`: measurement `device_traffic`, tags `device` (client IP) and `tier` (`attributed`, `probable`, `unattributed`), field `bytes`, per hour; measurement `dns_outside`, tag `resolver`, field `lookups`, per hour. Domain detail stays in SQLite only, which keeps InfluxDB's series count small.
8. **Prunes** database rows and flow files older than `DNSFLOW_RETENTION_DAYS`.

Each run writes `DNSFLOW_DIR/last-run.json`: time, duration, counts, warnings, or the error. `--dry-run` works on a copy of the database and writes nothing. The database has numbered schema migrations and refuses a newer schema.

`homewan doctor` checks, with `DNSFLOW=yes`: the flows container is running, the newest flow file is under 10 minutes old, the last `dnsflow` run succeeded, and `PIHOLE_LOG_DIR/pihole.log` is readable and recent.

The trial chose the windows: matching 15 minutes before a connection attributed 45% of bytes, 1 hour 69%, 6 hours 65% and 24 hours 60%; the sticky fallback added 5 points.

#### 8.8.5 Report sections

Two sections at the end of the Pi-hole report, read from `dnsflow.sqlite`, which the report job mounts read-only:

| # | Section | Content |
|---|---|---|
| 7 | Internet use by device | Total internet use this week. Per device, busiest first: attributed GB, probable GB, and its top 5 base domains by bytes. Unattributed GB, with the top 10 remote addresses and the base domain last seen for each, if any. Shares of attributed, probable and unattributed bytes. A note that attribution comes from DNS lookups, and that probable means several devices looked up the same name. |
| 8 | DNS outside Pi-hole | Lookups per resolver this week, and Pi-hole's share of all lookups over the same hours (from the first hour this week with matching data). A note that one resolver with a steady rate around the clock usually means the router's own connection checks, and that the mirror cannot tell which device sent the rest. |

Devices are named as in section 8.7.2. Volumes use decimal gigabytes, as in the weekly report.

Section 7 ends with a capture check: flow bytes over ntopng's WAN bytes (`iface:l4protos`), for the hours both recorded, leaving out the first and last such hour. Outside 95% to 105% it adds a report warning. When InfluxDB cannot be read the line says so and the report carries on.

Both sections are built inside one guard: if either fails (no database, a read error), the report goes out without them and with a warning naming the error.

#### 8.8.6 Limits

1. Shared addresses: a CDN address serves many names and devices, which is why the probable tier exists.
2. Devices that keep a DNS answer longer than `DNSFLOW_STICKY_HOURS`, apps that connect by address without a lookup, and encrypted DNS to resolvers outside the built-in list all end up unattributed.
3. A lookup sent outside Pi-hole cannot be traced to a device.
4. The WAN address check assumes most flows involve the WAN address, which holds for layout A.

#### 8.8.7 Deferred

1. Per-device totals in the weekly network report.
2. Flagging a device that looks up many new domains sharing a top-level domain or subdomain pattern in the Pi-hole report. Planned as its own release.
3. Layout B and IPv6.
4. Alerts between reports when DNS goes outside Pi-hole.

#### 8.8.8 To verify during build

1. nfpcapd in the `flows` container records the same flows as the host-installed trial.
2. Capture completeness: flow bytes within 5% of ntopng's WAN total. Checked weekly by the report (section 8.8.5).
3. A busy hour's `dnsflow` run finishes in under 5 minutes on a Pi 4.
4. Flow file and database size per day, for the interview's size estimate. Trial data (3 days, 1.25 million flows) made a 68 MB database, about 23 MB a day; flow files still to measure.
6. Trial data replayed through the job: 72.9% attributed, 16.6% probable, 10.5% unattributed, in 19 seconds on a 2-core x86 workspace.
5. Reading across Pi-hole's daily log rotation loses and repeats no lines.

## 9. The homewan command

| Command | Action |
|---|---|
| `homewan status` | Services, last data point per source, next timer runs |
| `homewan doctor` | Every check from phase 7, plus disk space, mount checks and mirror traffic in the last 5 minutes |
| `homewan reconfigure` | Rerun the interview, asking only about new settings or reviewing every one (section 6.1), then apply |
| `homewan apply` | Re-render templates and restart what changed |
| `homewan report --now` | Send the report now |
| `homewan speedtest` | Run one speedtest |
| `homewan report [--dry-run]` | Send the weekly report now, or with `--dry-run` save it to `DATA_DIR/state/report-preview/` |
| `homewan run JOB [--dry-run]` | Run a job now: `speedtest`, `smart`, `report`, `daily`, `pihole-report`, `dnsflow`; `--dry-run` writes or sends nothing |
| `homewan logs SERVICE` | Last 100 log lines of a container |
| `homewan cap` | Show usage against the cap for the current period |
| `homewan bucket add NAME [--retention DAYS]` | Create a bucket for another program and print a write-only token for it, once |
| `homewan bucket list` | List buckets |
| `homewan bucket import NAME DIR` | Load a bucket from an `influx backup` folder into a new bucket |
| `homewan secrets` | Show web logins |
| `homewan backup [PATH]` | Archive `/etc/homewan` and an InfluxDB backup |
| `homewan restore PATH` | Rebuild from a backup on a fresh install. Runs the full interview with the backup's values prefilled, then loads the InfluxDB backup. |
| `homewan update` | Fetch the latest tagged release, migrate config, rebuild, restart |
| `homewan uninstall [--purge]` | Remove containers, images, timers and the capture port setting. Keeps `/etc/homewan` and `DATA_DIR` unless `--purge`, and keeps the code folder. Lists shared buckets and asks before deleting data. |

## 10. Security

1. InfluxDB listens on 127.0.0.1 unless the user opts in to remote access.
2. ntopng and Grafana start with generated passwords and never with admin/admin.
3. Each writer has a token scoped to its bucket. Only the `homewan` command holds the operator token.
4. `secrets.env` is root-only. No command prints a secret unless asked through `homewan secrets`.
5. The repo holds no addresses, MAC addresses or names from any real home. Examples use documentation addresses.

## 11. Repository layout

```
homewan/
├── install.sh                 Entry point
├── bin/homewan                Command-line tool
├── lib/                       Installer and command modules (bash)
│   ├── checks.sh  interview.sh  network.sh  mirror_test.sh
│   ├── render.sh  influx.sh  ntopng.sh  timers.sh  ui.sh
├── compose/compose.yml
├── images/
│   ├── flows/Dockerfile
│   ├── ntopng/Dockerfile
│   └── tools/Dockerfile
├── report/                    Python package: report sections, charts, email
├── templates/                 telegraf.conf, Grafana provisioning, systemd units
├── dashboards/                Grafana dashboards (JSON)
├── docs/                      layouts.md, switches.md, troubleshooting.md, sharing.md
├── tests/                     bats for bash, pytest for the report with fixture data
├── .github/workflows/ci.yml   shellcheck, bats, pytest, arm64 image builds
├── SPEC.md  README.md  CHANGELOG.md  LICENSE (MIT)
```

## 12. To verify during build

1. ntop's arm64 trixie packages install in a `debian:trixie-slim` image.
2. ntopng accepts the MD5 admin password set through Redis, and whether a second key suppresses the forced password change at first login.
3. ntopng decodes PPPoE on a layout A capture.
4. `influx restore --bucket` loads a bucket backup from another instance into a new instance with the same org name.
5. Compose reads `COMPOSE_PROFILES` from `--env-file`, or the `homewan` command passes `--profile` flags itself.
6. NetworkManager on Raspberry Pi OS 13 keeps an unmanaged capture interface up after reboot.
7. Items in section 8.8.8.
