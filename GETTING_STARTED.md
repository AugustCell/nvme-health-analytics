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

**Placeholders:** drive names and folders differ between machines, so the commands use placeholders. Replace each one, including the `<` and `>`, with your own value:

| Placeholder | Meaning | Where you get it |
|---|---|---|
| `<drive>` | The NVMe drive's device path, in the form `/dev/nvmeX` where `X` is a number | Step 3 |
| `<test-folder>` | The folder you create on the NVMe for the load tests | Step 4 |
| `<disk>` | The drive's disk name, in the form `nvmeXnY` | Step 4 |
| `<hostname>` | The machine's name in Datadog | Step 6 |

---

## Part A: The NVMe machine (no Datadog yet)

### Step 1: Check the machine is suitable

You need Linux running directly on the hardware: not a VM, not WSL (both usually hide the drive's SMART data). Run:

```bash
ls /dev/nvme*                       # NVMe devices
lsblk -d -o NAME,MODEL,SIZE,TRAN    # all disks; NVMe ones show TRAN = nvme
python3 --version                   # needs 3.8 or newer
```

**You should see:** one or more `/dev/nvme...` entries and at least one disk with `nvme` in the `TRAN` column. The number after `nvme` depends on the machine, and there is one per drive. If `/dev/nvme*` doesn't exist, this machine has no NVMe drive visible to Linux, and the rest won't work.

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

**You should see:** a table from `nvme list` showing the model and size of each NVMe drive, then `SMART data readable:` followed by the drive's path, and `Done.` That path is your `<drive>`. If you have several drives, use the one you want to test.

Optional: look at the raw health data the monitoring will send:

```bash
sudo nvme smart-log <drive>
```

### Step 4: Create a test folder on the NVMe and prove fio hits it

fio tests the drive by writing and reading a real file (4 GB by default in the load test). Whichever drive holds that file is the drive being tested, so you need a folder on the NVMe. This folder is your `TARGET_DIR`.

**1. Find where the NVMe is mounted:**

```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS
```

Find the NVMe you want to test and look at the `MOUNTPOINTS` column for it and its partitions. Ignore `/boot` and `/boot/efi`.

**2. Create a folder inside that mount point:**

- **The NVMe has its own mount point:** create the folder there.
  ```bash
  sudo mkdir -p <mount-point>/nvme-test
  ```
- **Linux itself is installed on the NVMe** (mount point `/`): create it under `/var/tmp`.
  ```bash
  sudo mkdir -p /var/tmp/nvme-test
  ```
- **It has a filesystem but no mount point:** mount it first, then create the folder there.
- **It has no filesystem:** the drive may be empty. Partition, format and mount it yourself first; formatting erases anything on it. This project never touches raw devices.

The full path of the folder you just created is your `<test-folder>`. Steps 11 and 12 use it again as `--dir`.

**3. Run the 25-second check job,** with `TARGET_DIR` set to that folder:

```bash
sudo TARGET_DIR=<test-folder> fio fio/nvme_check.fio
```

**You should see:** at the very end, a `Disk stats` section naming your NVMe, with numbers in place of `X` and `Y`:

```
Disk stats (read/write):
  nvmeXnY: ios=81203/2410, ...
```

Write down that name. It's your `<disk>`, which the API scripts call `--disk`. If it shows `sda` or a different NVMe, the folder is on another drive: go back and pick the right mount point. The README's section 4 explains `dm-0` and the other cases.

The tests delete their own files when they finish, but keep the folder until you're done with Part D.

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

3. Go to **Integrations → Install Agents** and pick your Linux distribution. You want the regular Agent that runs directly on a Linux machine, not the Kubernetes, container or cloud service options.
   Leave optional extras such as the OpenTelemetry Collector, APM and log collection off; this project doesn't need them.
4. Run the one-line install command it shows on the NVMe machine.
   That command contains your API key. Don't paste it anywhere public or commit it.

**You should see:** after a minute, `sudo datadog-agent status` prints a long report with `API Key status: API Key valid`. In Datadog, **Infrastructure → Host Map** shows your machine.

### Step 6: Install the NVMe check

```bash
sudo ./agent/setup_nvme_monitoring.sh
```

This finds every NVMe drive, installs the check, lets the Agent run *only* `nvme smart-log <drive> -o json` as root, and restarts the Agent. Use `-d <drive>` to monitor a single drive and `-t env:lab` to add tags. The README lists every option.

**You should see:** a test run of the check listing metrics such as `nvme.temperature_c` and `nvme.percent_used` with values, then:

```
Datadog hostname of this machine (use it as --host / DD_HOST for the API scripts):
  <hostname>
```

Write down that **hostname**. You'll need it in Steps 7 and 13.

### Step 7: Confirm the data arrives in Datadog

Wait 2-3 minutes, then in Datadog open **Metrics → Explorer**:

1. Graph `nvme.temperature_c`, filtered by `host:<hostname>`.
2. Graph `system.io.await`, filtered by `host:<hostname>` and `device:<disk>`. This disk metric comes from the Agent's built-in disk check and needs no setup.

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
chmod 600 .env   # only you can read it
```

Open `.env` in any text editor, paste both keys, and set `DD_SITE` to your site from Step 5.

`.env` is in `.gitignore`, so it is never committed. Leave `DD_HOST` unset for now: without it, the dashboard and alerts cover every machine, so adding a second one later needs no changes.

**You should see:** nothing yet. Step 9 checks the keys.

### Step 9: Create the dashboard

Preview first; this sends nothing:

```bash
python3 api/create_dashboard.py --disk <disk> --dry-run | head -40
```

Then create it:

```bash
python3 api/create_dashboard.py --disk <disk>
```

`--disk` sets which disk the dashboard shows first; use the disk name from Step 4.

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
sudo ./fio/nvme_load.sh --dir <test-folder> --hours 0.25 --burst 60 --idle 120 | tee nvme_load.log
```

While it runs, watch the dashboard (set the time range to "Past 15 minutes").

**You should see:**
- In the terminal, a `start:` line, then `burst 1: randwrite ...`, `burst 2: randread ...`, and so on; at the end, `stopped, test file removed`.
- On the dashboard, "Load bursts" bars that line up with spikes in IOPS, throughput and utilization, and usually a rise in temperature.

If the script refuses to start because the folder "isn't an NVMe device", use the `<test-folder>` you proved in Step 4.

### Step 12: The real run (overnight)

> **⚠️ Heat:** this test can make the SSD hot. Before you start, look at the temperature peaks from Step 11 on the dashboard:
>
> - **Below about 65 °C:** fine for most drives. Go ahead.
> - **65-70 °C:** improve the airflow, or make the bursts shorter (e.g. `--burst 30`), then repeat Step 11.
> - **Above 70 °C:** don't run the overnight test until the drive has better cooling.
>
> Many consumer SSDs are rated for up to 70 °C, but limits vary, so check your drive's datasheet. Most drives slow themselves down when they get too hot, which also skews the results. The Step 10 alerts use a 5-minute average and can miss short spikes, so check the graph during the first hour.

> **⚠️ Wear:** half of the bursts write to the drive, and SSDs can only take a limited amount of writing. One overnight run can write a terabyte or more. That's a small part of most drives' rated endurance (the "TBW" figure in the datasheet), but **don't run this every night or on a schedule**. The health monitoring from Part B carries on without it.
>
> To estimate the writes first, run Step 13 on your Step 11 log and multiply "Host data written during run" by about 10. To write less, lower `--hours`, or test reads only with `--phases randread,read`.

This runs for 8 hours, with a 1-minute burst followed by an 8-minute pause so the drive can cool down. The script's default burst is 2 minutes; `--burst 60` halves that to limit heat and wear. The test keeps running after you log out:

```bash
sudo -v && sudo nohup ./fio/nvme_load.sh --dir <test-folder> --hours 8 --burst 60 > nvme_load.log 2>&1 &
tail -f nvme_load.log        # Ctrl+C stops watching; the test keeps running
```

The machine is kept awake while it runs. To stop the test early, for example because the drive is too hot:

```bash
sudo pkill -f '^[^ ]*bash .*nvme_load.sh'; sudo pkill -x fio    # also stops any other fio running on this machine
```

Then check that `nvme_load.log` ends with `stopped, test file removed`. If it doesn't, delete `fio-test.bin` from your test folder yourself.

### Step 13: Pull the report

When the run is over (or at any point during it), use the hostname from Step 6 and the disk name from Step 4:

```bash
python3 api/nvme_report.py --host <hostname> --disk <disk> --log nvme_load.log
```

If the machine has more than one NVMe drive, add `--nvme-device <drive>` so temperature and wear come only from the drive you tested.

The PNG chart needs matplotlib. Without it, you still get the report and the CSV. Install it with your distribution's package manager; the package is often called `python3-matplotlib`. For example, on Ubuntu or Debian:

```bash
sudo apt install python3-matplotlib
```

If `pip install matplotlib` fails with `error: externally-managed-environment`, your distribution blocks system-wide `pip` installs to protect its own Python packages. Use the package above rather than `--break-system-packages`. If your distribution has no such package, use a virtual environment:

```bash
python3 -m venv .venv
.venv/bin/pip install matplotlib
```

Then run the report with `.venv/bin/python` instead of `python3`.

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
| Add a drive or tags on the machine | `sudo ./agent/setup_nvme_monitoring.sh -d <drive> -d <another-drive> -t env:lab`. Rewrites the config, so list every drive you want monitored. |
| Add another machine | Steps 1-7 on that machine. The existing dashboard and alerts pick it up automatically. |
| Report on a past window | `python3 api/nvme_report.py --host <hostname> --disk <disk> --from "YYYY-MM-DD HH:MM" --to "YYYY-MM-DD HH:MM"` |
| Remove the dashboard / alerts | `python3 api/create_dashboard.py --delete` and `python3 api/create_monitors.py --delete` |
| Remove the test folder | `sudo rmdir <test-folder>` |
| Remove the check from a machine | `sudo ./agent/setup_nvme_monitoring.sh --uninstall` |
| Revoke access entirely | Delete the API and application keys in Datadog's Organization Settings |

---

## Checklist

```
[ ] 1  ls /dev/nvme*                                         NVMe visible
[ ] 2  git clone ... && chmod +x ...                         code ready
[ ] 3  sudo ./agent/setup_nvme_monitoring.sh --tools-only    SMART readable
[ ] 4  sudo TARGET_DIR=<test-folder> fio fio/nvme_check.fio  Disk stats shows nvme…   → disk name
[ ] 5  Datadog Agent installed                               datadog-agent status OK
[ ] 6  sudo ./agent/setup_nvme_monitoring.sh                 check runs               → hostname
[ ] 7  Metrics Explorer: nvme.temperature_c, system.io.await data arriving
[ ] 8  .env with DD_API_KEY, DD_APP_KEY, DD_SITE
[ ] 9  python3 api/create_dashboard.py --disk <disk>         dashboard link
[ ] 10 python3 api/create_monitors.py --notify ...           5 monitors
[ ] 11 sudo ./fio/nvme_load.sh --dir <test-folder> --hours 0.25 ...  bursts visible on dashboard
[ ] 12 overnight run                                         nvme_load.log
[ ] 13 python3 api/nvme_report.py --host <hostname> --disk <disk> --log nvme_load.log   report files
```

Stuck? See **Troubleshooting** at the end of the [README](README.md#troubleshooting).
