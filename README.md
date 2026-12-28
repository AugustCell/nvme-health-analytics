# Monitoring NVMe health and performance with Datadog

Read NVMe drives' SMART health data with `nvme-cli`, send it to Datadog alongside the block-device performance metrics, put a drive under load with `fio`, and manage everything from code through the Datadog API: dashboard, alerts, and a report pulled back out of Datadog.

Nothing is tied to one machine: drives are auto-detected, every setting is a command-line flag, and the dashboard and alerts cover any number of hosts and drives.

**New here? Follow [GETTING_STARTED.md](GETTING_STARTED.md)**: a step-by-step walkthrough from a fresh machine to a finished report, with a check after every step. This README is the reference for all the flags.

```
            ┌──────────── on each Linux machine ────────────┐
 nvme-cli ──► nvme_smart.py (Agent custom check) ─┐          │
 kernel   ──► Agent disk check (system.io.*) ─────┼─► Datadog Agent ──► Datadog
 fio      ──► nvme_load.sh ── DogStatsD ──────────┘          │
            └───────────────────────────────────────────────┘
                                                                  ▲   │
   create_dashboard.py ── Dashboards API ─────────────────────────┤   │
   create_monitors.py  ── Monitors API ───────────────────────────┤   │
   nvme_report.py      ◄─ Metrics Query API ──────────────────────────┘
```

## Repository layout

The files are grouped by where they run and what they talk to:

```
.
├── agent/                       Datadog Agent side · runs on the NVMe machine (root)
│   ├── setup_nvme_monitoring.sh   installs nvme-cli + fio, the check, a narrow sudoers rule
│   └── nvme_smart.py              Agent custom check: SMART health every 60 s
├── api/                         Datadog REST API · runs on any Linux machine (Python 3.8+)
│   ├── dd_api.py                  shared settings and client: auth, retries, rate limits, errors
│   ├── create_dashboard.py        dashboard as code: create, update or delete
│   ├── create_monitors.py         five alerts as code, validated before saving
│   └── nvme_report.py             pulls a run's data back out and summarizes it
├── fio/                         Load generation · runs on the NVMe machine
│   ├── nvme_check.fio             25-second job: does fio work, does it hit the right drive?
│   └── nvme_load.sh               repeating fio bursts plus a nvme.load.active marker metric
├── .env.example                 template for your keys (copy to .env, which git ignores)
├── GETTING_STARTED.md           step-by-step walkthrough, start here
├── LICENSE                      MIT
└── README.md                    reference: every flag, metric and fix
```

Run every command from the repository root, as the examples below do. Each script finds its own files relative to itself, so other working directories also work, but relative paths such as `--log nvme_load.log` are then relative to where you are.

Everything assumes Linux. The API scripts use only the Python standard library, so every HTTP call is visible in the code with no SDK hiding it. Every script takes `--help`.

## Requirements

- Linux running directly on the machine with the NVMe drive (not a VM or WSL, which usually can't read SMART data). Tested on Ubuntu; the setup script also knows `dnf`, `yum`, `zypper`, `pacman` and `apk`.
- A Datadog account (the trial works) and the [Datadog Agent](https://docs.datadoghq.com/agent/) installed on the machine.
- For the load test: a writable folder on the NVMe with a few GB free.
- Python 3.8+ for the API scripts. They can run on the NVMe machine or any other Linux machine.

## Quick start

Replace the placeholders here and in the examples below, including the `<` and `>`, with your own values:

| Placeholder | Meaning |
|---|---|
| `<drive>` | NVMe controller, in the form `/dev/nvmeX` (see `sudo nvme list` or `ls /dev/nvme*`) |
| `<disk>` | Block device name, in the form `nvmeXnY` (see `lsblk`, or section 4) |
| `<mount-point>` | Where the NVMe is mounted (see `lsblk`) |
| `<test-folder>` | Folder you create inside that mount point for the fio test files |
| `<hostname>` | The machine's Datadog hostname (`sudo datadog-agent hostname`) |

```bash
git clone <this repo> && cd nvme-health-analytics
chmod +x agent/*.sh fio/*.sh api/*.py

# 1. On the NVMe machine: check and agent setup
sudo ./agent/setup_nvme_monitoring.sh

# 2. Any Linux machine: keys, then dashboard and alerts
cp .env.example .env        # fill in DD_API_KEY, DD_APP_KEY, DD_SITE
python3 api/create_dashboard.py
python3 api/create_monitors.py --notify @you@example.com

# 3. On the NVMe machine: confirm fio hits the right drive, generate load, then report on it
sudo mkdir -p <mount-point>/nvme-test    # this folder is your <test-folder>
sudo TARGET_DIR=<test-folder> fio fio/nvme_check.fio | tail -n 4    # shows your <disk>
sudo ./fio/nvme_load.sh --dir <test-folder> --hours 0.5 | tee nvme_load.log
python3 api/nvme_report.py --host <hostname> --disk <disk> --log nvme_load.log
```

## 1. Install the check

In Datadog, go to **Integrations → Install Agents**, pick your Linux distribution and run the install command. Then on the machine:

```bash
sudo ./agent/setup_nvme_monitoring.sh --help
```

| Flag | Default | Meaning |
|---|---|---|
| `-d, --device DEV` | every NVMe controller found | Drive to monitor, in the form `/dev/nvmeX`. Repeatable. |
| `-n, --hostname NAME` | leave unchanged | Set a fixed hostname in the Agent config |
| `-t, --tag KEY:VALUE` | none | Extra tag on the check's metrics. Repeatable. |
| `-i, --interval SECONDS` | `60` | How often the check runs |
| `--agent-dir DIR` | `/etc/datadog-agent` | Agent config folder |
| `--agent-user USER` | `dd-agent` | User the Agent runs as |
| `--nvme-bin PATH` | found on `PATH` | Path to `nvme` |
| `--no-sudo` | off | Don't add a sudoers rule (Agent already has access) |
| `--skip-install` | off | Don't install packages |
| `--tools-only` | off | Install nvme-cli and fio, check the drives, stop. No Agent needed. |
| `--uninstall` | off | Remove the check, its config and the sudoers rule |

```bash
sudo ./agent/setup_nvme_monitoring.sh                                   # all drives, defaults
sudo ./agent/setup_nvme_monitoring.sh --tools-only                      # before the Agent is installed
sudo ./agent/setup_nvme_monitoring.sh -d <drive> -d <another-drive> -t env:lab -t team:storage
sudo ./agent/setup_nvme_monitoring.sh --device <drive> --hostname <hostname> --interval 30
sudo ./agent/setup_nvme_monitoring.sh --uninstall
```

Rerunning is safe: it rewrites the config and sudoers rule for the drives you give. The last step prints the metric values collected and the machine's Datadog hostname, which you pass to the API scripts as `--host`.

**Why sudoers?** `nvme smart-log` needs root, and the Agent runs as `dd-agent`. The script adds `/etc/sudoers.d/dd-agent-nvme` with one line per drive that allows exactly `nvme smart-log <device> -o json` and nothing else.

## 2. API keys and settings

Datadog uses two keys:

- **API key** (`DD_API_KEY`) identifies your organization.
- **Application key** (`DD_APP_KEY`) acts as your user. It's needed to read data and manage dashboards and monitors.

Create them under **Organization Settings → API Keys** and **Application Keys**. If you scope the application key, it needs `dashboards_read`, `dashboards_write`, `monitors_read`, `monitors_write` and `timeseries_query`.

```bash
cp .env.example .env    # then edit it
```

The Python scripts read `./.env` on their own (or `--env-file PATH`), so there's no need to `source` it. Keys are only ever read from the environment or that file, never from flags, so they stay out of shell history.

Every API script shares these flags. A flag wins over an environment variable, which wins over `.env`:

| Flag | Env variable | Default | Meaning |
|---|---|---|---|
| `--env-file PATH` | | `./.env`, if present | Where to load keys and settings from |
| `--site SITE` | `DD_SITE` | `datadoghq.com` | Your Datadog site, e.g. `us5.datadoghq.com`, `datadoghq.eu`. A wrong site shows up as 403 errors. |
| `--host NAME` | `DD_HOST` | all hosts | Datadog hostname of the NVMe machine |
| `--nvme-device DEV` | `NVME_DEVICE` | all drives | Drive the check reports on, in the form `/dev/nvmeX` |
| `--disk NAME` | `NVME_DISK` | namespace 1 of `--nvme-device`, if given; else all disks | Block device for `system.io.*` metrics, in the form `nvmeXnY` (see `lsblk`). The report needs this or `--nvme-device`. |

## 3. Dashboard and alerts as code

### Dashboard

```bash
python3 api/create_dashboard.py --dry-run                     # see the JSON that would be sent
python3 api/create_dashboard.py                               # one dashboard for all hosts and disks
python3 api/create_dashboard.py --host <hostname> --disk <disk>   # its own dashboard, preset to one machine
python3 api/create_dashboard.py --title "Lab NVMe" --site datadoghq.eu
python3 api/create_dashboard.py --title "Lab NVMe" --delete
```

The dashboard has `$host`, `$nvme_device` and `$disk` template variables, so you can switch machine or drive at the top of the page. The flags only set the starting values. It's matched by title: rerun after editing and it updates in place. `--title` defaults to `NVMe health and performance`, with ` (HOST)` added when you pass `--host`.

### Alerts

```bash
python3 api/create_monitors.py --dry-run
python3 api/create_monitors.py --notify @you@example.com --notify @slack-ops
python3 api/create_monitors.py --host <hostname> --temp-warning 60 --temp-critical 68
python3 api/create_monitors.py --tag env:prod --spare-warning 40 --spare-critical 25
python3 api/create_monitors.py --delete
```

| Flag | Default | Meaning |
|---|---|---|
| `--notify HANDLE` | none | `@email`, `@slack-channel`, `@pagerduty-…`. Repeatable. |
| `--temp-warning` / `--temp-critical` | `65` / `70` °C | Temperature thresholds |
| `--spare-warning` / `--spare-critical` | `30` / `20` % | Available spare thresholds |
| `--no-data-minutes` | `10` | Alert when a drive stops reporting for this long |
| `--tag KEY:VALUE` | none | Extra tag on every monitor. Repeatable. |
| `--project-tag` | `project:nvme-datadog` | Tag used to find the monitors on later runs |
| `--name-prefix` | `[NVMe]` | Prefix for monitor names |
| `--dry-run` / `--delete` | | Print payloads only, or remove the monitors |

The five monitors are temperature, SMART critical warning, available spare, new media errors, and "SMART data unreadable". Each is a multi-alert grouped by `{host, nvme_device}`, so every drive alerts on its own. Without `--host` they cover every machine running the check.

## 4. Check fio hits the right drive

Before a long load test, run the sample job in `fio/nvme_check.fio`. It takes about 25 seconds and writes one 256 MiB file (`fio-check.bin`), which it deletes afterwards:

```bash
sudo TARGET_DIR=<test-folder> fio fio/nvme_check.fio
```

The last lines of the output name the block device fio actually used:

```
Disk stats (read/write):
  nvmeXnY: ios=81203/2410, merge=0/0, ticks=..., util=97.12%
```

| You see | Meaning |
|---|---|
| `nvmeXnY` (`X` and `Y` are numbers) | An NVMe drive. If there are several, check it's the one you mean to test. That name is the `--disk` value for the API scripts. |
| `sda`, `sdb`, `mmcblk0`, ... | Wrong drive. The folder isn't on the NVMe. |
| `dm-0`, `md0`, ... | LVM, LUKS or RAID on top. Check the lines under it, or run `lsblk -s $(findmnt -no SOURCE --target <test-folder>)`. |
| No `Disk stats` section | The folder is on tmpfs, NFS or similar, not a local disk. |

The job also prints `seq-write` bandwidth and `rand-read` IOPS. On an NVMe, expect hundreds of MB/s or more for the write, and tens of thousands of IOPS or more for the read. Much lower numbers usually mean the wrong drive. If you get `engine libaio not loadable`, change `ioengine=libaio` in `fio/nvme_check.fio` to `io_uring` or `psync`.

## 5. Run a load test

```bash
sudo ./fio/nvme_load.sh --help
```

| Flag | Default | Meaning |
|---|---|---|
| `-d, --dir FOLDER` | (required) | Folder on the NVMe for the test file |
| `-H, --hours N` | `8` | Run length; decimals allowed |
| `-b, --burst SECONDS` | `120` | Length of each fio burst |
| `-i, --idle SECONDS` | `480` | Pause between bursts |
| `-s, --size SIZE` | `4G` | Test file size |
| `-p, --phases LIST` | `randwrite,randread,write,read` | fio patterns to cycle through |
| `--ioengine NAME` | `libaio` | fio engine, e.g. `io_uring`, `psync` |
| `--statsd-host` / `--statsd-port` | `127.0.0.1` / `8125` | DogStatsD address (or `DD_AGENT_HOST` / `DD_DOGSTATSD_PORT`) |
| `-t, --tag KEY:VALUE` | none | Extra tag on `nvme.load.active`. Repeatable. |
| `--no-inhibit` | off | Allow the machine to sleep during the run |
| `--force` | off | Skip the check that the folder is on an NVMe |

```bash
sudo ./fio/nvme_load.sh --dir <test-folder> --hours 0.5                     # 30-minute check
sudo ./fio/nvme_load.sh -d <test-folder> -H 2 -b 60 -i 240 -s 1G            # shorter, smaller
sudo ./fio/nvme_load.sh -d <test-folder> -p randwrite,randread --ioengine io_uring -t env:lab
sudo -v && sudo nohup ./fio/nvme_load.sh --dir <test-folder> --hours 8 --burst 60 > nvme_load.log 2>&1 &   # overnight
```

The script refuses to run unless the folder is on an NVMe device. It follows LVM, LUKS and RAID layers down to the disk. It keeps the machine awake and deletes its test file when it stops.

**Heat and wear:** long runs can make the SSD hot and use up some of its write endurance, so don't run them routinely. Read the warnings in [Step 12 of the guide](GETTING_STARTED.md#step-12-the-real-run-overnight) first.

## 6. Pull the results back out

```bash
python3 api/nvme_report.py --host <hostname> --disk <disk> --log nvme_load.log
python3 api/nvme_report.py --host <hostname> --disk <disk> --hours 8
python3 api/nvme_report.py --host <hostname> --disk <disk> --from "YYYY-MM-DD HH:MM" --to "YYYY-MM-DD HH:MM"
python3 api/nvme_report.py --host <hostname> --disk <disk> --nvme-device <drive> --hours 2 --out-dir reports/ --prefix lab
```

| Flag | Default | Meaning |
|---|---|---|
| `--log FILE` / `--hours N` / `--from TIME [--to TIME]` | (one required) | Time window. Times are local, `YYYY-MM-DD HH:MM`. |
| `--out-dir DIR` | `.` | Where to write the files |
| `--prefix NAME` | `nvme` | File name prefix |
| `--rollup SECONDS` | `60` | Seconds per data point |
| `--no-chart` | off | Skip the PNG |

The report covers one disk on one machine, so it needs `--host` (or `DD_HOST`) and `--disk` (or `NVME_DISK`). `--nvme-device` can stand in for `--disk` if the drive uses namespace 1. On a machine with several NVMe drives, pass `--nvme-device` as well, or the SMART figures cover all of them. It writes `<prefix>_report.md` (load vs. idle comparison and whole-run stats), `<prefix>_timeseries.csv` (aligned data), and `<prefix>_report.png`. The PNG needs matplotlib: install your distribution's package (often `python3-matplotlib`), or use `pip` in a virtual environment.

## Metrics

| Metric | Source | Meaning |
|---|---|---|
| `nvme.temperature_c` | check | Composite temperature |
| `nvme.percent_used` | check | Vendor estimate of endurance used |
| `nvme.available_spare_pct` | check | Remaining spare blocks |
| `nvme.critical_warning` | check | SMART critical warning bits (0 = fine) |
| `nvme.media_errors`, `nvme.error_log_entries` | check | Error counters |
| `nvme.host_bytes_written` / `_read` (+ `_total`) | check | Host I/O per interval and lifetime |
| `nvme.power_on_hours`, `nvme.power_cycles`, `nvme.unsafe_shutdowns` | check | Lifetime counters |
| `nvme.can_read_smart` | check | Service check: could the Agent read SMART data |
| `system.io.await`, `r_s`, `w_s`, `rkb_s`, `wkb_s`, `util` | Agent disk check | Latency, IOPS, throughput, utilization |
| `nvme.load.active` | load script | 1 during a fio burst, 0 idle |

Check metrics are tagged `nvme_device:/dev/nvmeX` plus any `--tag` values. Disk metrics are tagged `device:nvmeXnY`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| HTTP 403 from the API scripts | `--site` / `DD_SITE` doesn't match your account, or the app key lacks a scope |
| `No data returned` from the report | Wrong `--host` (check `sudo datadog-agent hostname`), wrong `--disk` (check `lsblk`), or the window is off |
| `nvme.can_read_smart` is CRITICAL | Run `sudo -u dd-agent sudo -n $(which nvme) smart-log <drive> -o json`. If it asks for a password, rerun the setup script. |
| Load script says the folder isn't on an NVMe | Pick a folder on the NVMe (`findmnt --target DIR`), or `--force` if you're sure |
| `pip`: `externally-managed-environment` | Your distribution blocks system-wide `pip` installs. Install its matplotlib package (often `python3-matplotlib`), or use a virtual environment ([Step 13 of the guide](GETTING_STARTED.md#step-13-pull-the-report)). |
| `fio: engine libaio not loadable` | `--ioengine io_uring` or `--ioengine psync` |

Note: write amplification can't be computed from the standard SMART log, which only counts host writes. It needs NAND writes from a vendor-specific log.

## License

MIT. See [LICENSE](LICENSE).
