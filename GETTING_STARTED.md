# Getting started: from zero to a finished report

This guide walks through the whole project in order, from an empty machine to a Datadog dashboard, working alerts, a load test and a report. Every step ends with **You should see**, so you know it worked before moving on. If it didn't, stop and fix that step first. Later steps depend on it.

The [README](README.md) is the reference for every flag. This guide covers the order to run things in.

**Time needed:** about 45 minutes of setup, plus however long you let the load test run (15 minutes minimum, overnight for good data).

```
 Part A: the NVMe machine, no Datadog yet   Steps 1-4   prove the tools see the right drive
 Part B: connect Datadog                    Steps 5-7   SMART + disk metrics flowing
 Part C: dashboard and alerts as code       Steps 8-10  API keys, dashboard, monitors
 Part D: test and report                    Steps 11-13 load the drive, pull the results
 Part E: later                              Step 14     change, rerun, remove
```

---

## Part A: The NVMe machine (no Datadog yet)

### Step 1: Check the machine is suitable

You need Linux running directly on the hardware: not a VM, not WSL (both usually hide the drive's SMART data). Run:

```bash
ls /dev/nvme*                       # NVMe devices
lsblk -d -o NAME,MODEL,SIZE,TRAN    # all disks; NVMe ones show TRAN = nvme
python3 --version                   # needs 3.8 or newer
```

**You should see:** `/dev/nvme0` (and `/dev/nvme0n1`, `/dev/nvme0n1p1`, ...) and at least one disk with `nvme` in the `TRAN` column. If `/dev/nvme*` doesn't exist, this machine has no NVMe drive visible to Linux, and the rest won't work.

### Step 2: Get the code

```bash
git clone <this repository URL> nvme-health-analytics
cd nvme-health-analytics
chmod +x agent/*.sh fio/*.sh api/*.py
```

Run **every command in this guide from this folder**.

### Step 3: Install the tools and read the drive's health

This installs `nvme-cli` and `fio` and checks SMART data can be read. It doesn't touch Datadog.

```bash
sudo ./agent/setup_nvme_monitoring.sh --tools-only
```

**You should see:** a table from `nvme list` showing your drive's model and size, then `SMART data readable: /dev/nvme0` and `Done.`

Optional: look at the raw health data the monitoring will send:

```bash
sudo nvme smart-log /dev/nvme0
```

### Step 4: Pick a test folder on the NVMe and prove fio hits it

The load test writes a file (4 GB by default) into a folder you choose, and that folder must be on the NVMe. Find where the NVMe is mounted:

```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1
```

- **The NVMe has its own mount point** (e.g. `/mnt/nvme` or `/data`): use a folder there.
- **Linux itself is installed on the NVMe** (mount point `/`): any normal folder works. Create one:
  ```bash
  sudo mkdir -p /var/tmp/nvme-test
  ```
- **No mount point and no filesystem:** the drive is empty. Partition and format it yourself first; this project never touches raw devices.

The examples below use `/mnt/nvme`. Replace it with your folder. Now run the 25-second check job:

```bash
sudo TARGET_DIR=/mnt/nvme fio fio/nvme_check.fio
```

**You should see:** at the very end, a `Disk stats` section naming an NVMe device:

```
Disk stats (read/write):
  nvme0n1: ios=81203/2410, ...
```

Write down that name (`nvme0n1` here). It's your **disk name**, which the API scripts call `--disk`. If it shows `sda` or anything other than an NVMe device, you picked a folder on another drive. Pick again. The README's section 4 explains `dm-0` and the other cases.

✅ **End of Part A:** the tools work, SMART is readable, and you have a test folder proven to be on the NVMe.

---

## Part B: Connect Datadog

### Step 5: Datadog account and Agent

1. Sign up at Datadog (the free trial works), or log in.
2. Note your **site** from the browser address bar. You'll need it in Step 8:

   | Address bar shows | Your site |
   |---|---|
   | `app.datadoghq.com` | `datadoghq.com` |
   | `us3.datadoghq.com` | `us3.datadoghq.com` |
   | `us5.datadoghq.com` | `us5.datadoghq.com` |
   | `app.datadoghq.eu` | `datadoghq.eu` |
   | `ap1.datadoghq.com` | `ap1.datadoghq.com` |

3. Go to **Integrations → Agent**, pick your Linux distribution, and run the one-line install command it shows on the NVMe machine.
   That command contains your API key. Don't paste it anywhere public or commit it.

**You should see:** after a minute, `sudo datadog-agent status` prints a long report with `API Key status: API Key valid`. In Datadog, **Infrastructure → Host Map** shows your machine.

### Step 6: Install the NVMe check

```bash
sudo ./agent/setup_nvme_monitoring.sh
```

This finds every NVMe drive, installs the check, lets the Agent run *only* `nvme smart-log <drive> -o json` as root, and restarts the Agent. Use `-d /dev/nvme0` to monitor a single drive and `-t env:lab` to add tags. The README lists every option.

**You should see:** a test run of the check listing metrics such as `nvme.temperature_c` and `nvme.percent_used` with values, then:

```
Datadog hostname of this machine (use it as --host / DD_HOST for the API scripts):
  my-server
```

Write down that **hostname**. You'll need it in Step 13.

### Step 7: Confirm the data arrives in Datadog

Wait 2-3 minutes, then in Datadog open **Metrics → Explorer**:

1. Graph `nvme.temperature_c`, filtered by `host:<your hostname>`.
2. Graph `system.io.await`, filtered by `host:<your hostname>` and `device:<your disk name>`. This disk metric comes from the Agent's built-in disk check and needs no setup.

**You should see:** a line on both graphs. If `nvme.*` is missing, run `sudo datadog-agent check nvme_smart` and read the error. If `system.io.*` is missing for your disk, check the disk name from Step 4.

✅ **End of Part B:** health and performance data flow into Datadog every minute, with no further action from you.

---

## Part C: Dashboard and alerts as code

These scripts can run on the NVMe machine or any other Linux machine with Python 3.8+ and this repository.

### Step 8: Create API keys and the `.env` file

In Datadog, create:

- an **API key** under **Organization Settings → API Keys**;
- an **Application key** under **Organization Settings → Application Keys**. If you restrict its scopes, it needs `dashboards_read`, `dashboards_write`, `monitors_read`, `monitors_write` and `timeseries_query`.

Then:

```bash
cp .env.example .env
nano .env        # paste both keys and set DD_SITE to your site from Step 5
chmod 600 .env   # only you can read it
```

`.env` is in `.gitignore`, so it is never committed. Leave `DD_HOST` unset for now: without it, the dashboard and alerts cover every machine, so adding a second one later needs no changes.

**You should see:** nothing yet. Step 9 checks the keys.

### Step 9: Create the dashboard

Preview first; this sends nothing:

```bash
python3 api/create_dashboard.py --dry-run | head -40
```

Then create it:

```bash
python3 api/create_dashboard.py
```

If your disk name from Step 4 isn't `nvme0n1`, add `--disk <name>`.

**You should see:**

```
API key valid for datadoghq.com
Created dashboard abc-def-ghi: NVMe health and performance
https://app.datadoghq.com/dashboard/abc-def-ghi/...
```

Open the link. The dropdowns at the top (`host`, `nvme_device`, `disk`) pick which machine and drive to show. A `403` error means the keys or `DD_SITE` are wrong.

### Step 10: Create the alerts

```bash
python3 api/create_monitors.py --dry-run | head -30            # preview
python3 api/create_monitors.py --notify @you@example.com       # create
```

Use your real email, or a Slack/PagerDuty handle you've connected in Datadog. Repeat `--notify` for several.

**You should see:** five `Created ...` lines and a link to **Monitors**, where the five `[NVMe] ...` monitors are listed. They may show "No Data" for a few minutes before turning green (OK).

✅ **End of Part C:** dashboard and alerts exist, and rerunning either script updates them instead of creating copies.

---

## Part D: Test the drive and report on it

### Step 11: A short load test, watched live

A 15-minute run with short bursts, so you can watch results appear:

```bash
sudo ./fio/nvme_load.sh --dir /mnt/nvme --hours 0.25 --burst 60 --idle 120 | tee nvme_load.log
```

While it runs, watch the dashboard (set the time range to "Past 15 minutes").

**You should see:**
- In the terminal, a `start:` line, then `burst 1: randwrite ...`, `burst 2: randread ...`, and so on; at the end, `stopped, test file removed`.
- On the dashboard, "Load bursts" bars that line up with spikes in IOPS, throughput and utilization, and usually a rise in temperature.

If the script refuses to start because the folder "isn't an NVMe device", use the folder you proved in Step 4.

### Step 12: The real run (overnight)

Defaults: 8 hours, with 2-minute bursts every 10 minutes. This keeps running after you log out:

```bash
sudo -v && sudo nohup ./fio/nvme_load.sh --dir /mnt/nvme --hours 8 > nvme_load.log 2>&1 &
tail -f nvme_load.log        # Ctrl+C stops watching; the test keeps running
```

The machine is kept awake while it runs. If you stop the test early by killing it, check that `fio-test.bin` was removed from your test folder, and delete it if not.

### Step 13: Pull the report

When the run is over (or at any point during it), use the hostname from Step 6:

```bash
python3 api/nvme_report.py --host my-server --log nvme_load.log
```

Add `--disk <name>` if your disk isn't `nvme0n1`. For the PNG chart, install matplotlib first: `sudo apt install python3-matplotlib` or `pip install matplotlib`.

**You should see:** the report printed to the terminal, and three files:

| File | Contents |
|---|---|
| `nvme_report.md` | Under load vs. idle comparison (temperature, latency, IOPS, throughput) and whole-run totals (data written, wear, spare, errors) |
| `nvme_timeseries.csv` | One row per minute, for your own analysis |
| `nvme_report.png` | Temperature and latency over time, with the load bursts shaded |

These files are ignored by git, since they contain your hostname. `No data returned` almost always means a wrong `--host` or `--disk`.

✅ **End of Part D: done.** You have continuous health monitoring, alerting, and a repeatable way to test and report on the drive.

---

## Part E: Later

### Step 14: Change, rerun, remove

| I want to... | Run |
|---|---|
| Change alert thresholds | `python3 api/create_monitors.py --temp-critical 75 --temp-warning 68 --notify ...`. Updates in place. |
| Add a drive or tags on the machine | `sudo ./agent/setup_nvme_monitoring.sh -d /dev/nvme0 -d /dev/nvme1 -t env:lab`. Rewrites the config. |
| Add another machine | Steps 1-7 on that machine. The existing dashboard and alerts pick it up automatically. |
| Report on a past window | `python3 api/nvme_report.py --host my-server --from "2026-12-17 22:00" --to "2026-12-18 06:00"` |
| Remove the dashboard / alerts | `python3 api/create_dashboard.py --delete` and `python3 api/create_monitors.py --delete` |
| Remove the check from a machine | `sudo ./agent/setup_nvme_monitoring.sh --uninstall` |
| Revoke access entirely | Delete the API and application keys in Datadog's Organization Settings |

---

## Checklist

```
[ ] 1  ls /dev/nvme*                                         NVMe visible
[ ] 2  git clone ... && chmod +x ...                         code ready
[ ] 3  sudo ./agent/setup_nvme_monitoring.sh --tools-only    SMART readable
[ ] 4  sudo TARGET_DIR=<dir> fio fio/nvme_check.fio          Disk stats shows nvme…   → disk name
[ ] 5  Datadog Agent installed                               datadog-agent status OK
[ ] 6  sudo ./agent/setup_nvme_monitoring.sh                 check runs               → hostname
[ ] 7  Metrics Explorer: nvme.temperature_c, system.io.await data arriving
[ ] 8  .env with DD_API_KEY, DD_APP_KEY, DD_SITE
[ ] 9  python3 api/create_dashboard.py                       dashboard link
[ ] 10 python3 api/create_monitors.py --notify ...           5 monitors
[ ] 11 sudo ./fio/nvme_load.sh --dir <dir> --hours 0.25 ...  bursts visible on dashboard
[ ] 12 overnight run                                         nvme_load.log
[ ] 13 python3 api/nvme_report.py --host <hostname> --log nvme_load.log   report files
```

Stuck? See **Troubleshooting** at the end of the [README](README.md#troubleshooting).
