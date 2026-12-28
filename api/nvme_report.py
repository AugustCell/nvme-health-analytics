#!/usr/bin/env python3
"""Pull a test run's data back out of Datadog (Metrics Query API) and summarize it.

Queries GET /api/v1/query for each metric over the run window (60-second
resolution by default), lines the series up by timestamp, splits each point into
"under load" vs "idle" using nvme.load.active, and writes to --out-dir:
  <prefix>_report.md      summary table for a blog post or README
  <prefix>_timeseries.csv the aligned per-interval data
  <prefix>_report.png     chart (only if matplotlib is installed)

A report covers one disk on one machine, so --host (or DD_HOST) and --disk (or
NVME_DISK) are required. --nvme-device can stand in for --disk (namespace 1).

Examples:
  python3 api/nvme_report.py --host <hostname> --disk <disk> --log nvme_load.log      # window from the load script log
  python3 api/nvme_report.py --host <hostname> --disk <disk> --hours 8                # the last 8 hours
  python3 api/nvme_report.py --host <hostname> --disk <disk> --from "YYYY-MM-DD HH:MM" --to "YYYY-MM-DD HH:MM"
  python3 api/nvme_report.py --host <hostname> --disk <disk> --nvme-device <drive> --hours 2 --out-dir reports/
"""
import argparse
import csv
import os
import re
import statistics
import sys
import time
from datetime import datetime

from dd_api import common_parser, disk_scope, nvme_scope, parse_args, request

# name -> (aggregation, metric, which scope)
METRICS = {
    "load":          ("max", "nvme.load.active",                 "host"),
    "temp_c":        ("avg", "nvme.temperature_c",               "nvme"),
    "latency_ms":    ("avg", "system.io.await",                  "disk"),
    "read_iops":     ("avg", "system.io.r_s",                    "disk"),
    "write_iops":    ("avg", "system.io.w_s",                    "disk"),
    "read_kbs":      ("avg", "system.io.rkb_s",                  "disk"),
    "write_kbs":     ("avg", "system.io.wkb_s",                  "disk"),
    "written_total": ("max", "nvme.host_bytes_written_total",    "nvme"),
    "wear_pct":      ("max", "nvme.percent_used",                "nvme"),
    "spare_pct":     ("min", "nvme.available_spare_pct",         "nvme"),
    "media_errors":  ("max", "nvme.media_errors",                "nvme"),
}


def build_queries(args):
    scopes = {"host": f"host:{args.host}", "nvme": nvme_scope(args), "disk": disk_scope(args)}
    return {
        name: f"{agg}:{metric}{{{scopes[which]}}}.rollup({agg}, {args.rollup})"
        for name, (agg, metric, which) in METRICS.items()
    }


def query_series(query, start, end):
    """Return {unix_seconds: value} for one metric query."""
    resp = request("GET", "/api/v1/query", params={"from": start, "to": end, "query": query})
    points = {}
    for series in resp.get("series", []):
        for ts_ms, value in series.get("pointlist", []):
            if value is not None:
                points[int(ts_ms // 1000)] = float(value)
    return points


def window_from_log(path):
    pattern = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (start|stopped)")
    start = end = None
    with open(path) as fh:
        for line in fh:
            m = pattern.match(line)
            if m:
                ts = int(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp())
                if m.group(2) == "start":
                    start = ts
                else:
                    end = ts
    if start is None:
        sys.exit(f"No start line found in {path}")
    return start, end or int(time.time())


def parse_local(text):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return int(datetime.strptime(text, fmt).timestamp())
        except ValueError:
            pass
    sys.exit(f"Can't parse time '{text}'. Use 'YYYY-MM-DD HH:MM'.")


def align(data):
    """Build per-minute rows. Load is forward-filled (it's only sent on change and while idle)."""
    timestamps = sorted(set().union(*[set(v) for v in data.values()]))
    rows, last_load = [], 0.0
    for ts in timestamps:
        if ts in data["load"]:
            last_load = data["load"][ts]
        row = {"time": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"), "ts": ts,
               "under_load": int(last_load >= 1)}
        for name in METRICS:
            if name != "load":
                row[name] = data[name].get(ts)
        rows.append(row)
    return rows


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def fmt(value, digits=1):
    return "n/a" if value is None else f"{value:,.{digits}f}"


def summarize(rows, start, end, args):
    busy = [r for r in rows if r["under_load"]]
    idle = [r for r in rows if not r["under_load"]]

    def compare(name, digits=1):
        return fmt(mean(r[name] for r in busy), digits), fmt(mean(r[name] for r in idle), digits)

    temps = [r["temp_c"] for r in rows if r["temp_c"] is not None]
    totals = [r["written_total"] for r in rows if r["written_total"] is not None]
    iops = [(r["read_iops"] or 0) + (r["write_iops"] or 0) for r in rows]
    first = lambda k: next((r[k] for r in rows if r[k] is not None), None)
    last = lambda k: next((r[k] for r in reversed(rows) if r[k] is not None), None)

    lines = [
        f"# NVMe test run on `{args.host}` ({args.nvme_device or 'all NVMe drives'}, "
        f"disk {args.disk})",
        "",
        f"Window: {datetime.fromtimestamp(start):%Y-%m-%d %H:%M} to "
        f"{datetime.fromtimestamp(end):%Y-%m-%d %H:%M} "
        f"({(end - start) / 3600:.1f} h, {len(busy) * args.rollup / 60:.0f} min under load, "
        f"{len(idle) * args.rollup / 60:.0f} min idle)",
        "",
        f"## Under load vs. idle (averages of {args.rollup}-second points)",
        "",
        "| Metric | Under load | Idle |",
        "|---|---:|---:|",
    ]
    for label, name, digits in [
        ("Temperature (°C)", "temp_c", 1),
        ("Avg I/O latency (ms)", "latency_ms", 2),
        ("Read IOPS", "read_iops", 0),
        ("Write IOPS", "write_iops", 0),
        ("Read throughput (KB/s)", "read_kbs", 0),
        ("Write throughput (KB/s)", "write_kbs", 0),
    ]:
        busy_v, idle_v = compare(name, digits)
        lines.append(f"| {label} | {busy_v} | {idle_v} |")

    written = (totals[-1] - totals[0]) / 1e9 if len(totals) > 1 else None
    lines += [
        "",
        "## Whole run",
        "",
        f"- Peak temperature: {fmt(max(temps) if temps else None)} °C",
        f"- Peak IOPS (read + write, {args.rollup}-s avg): {fmt(max(iops) if iops else None, 0)}",
        f"- Host data written during run: {fmt(written, 2)} GB",
        f"- Wear used: {fmt(first('wear_pct'), 0)}% → {fmt(last('wear_pct'), 0)}%",
        f"- Available spare: {fmt(last('spare_pct'), 0)}%",
        f"- Media errors at end: {fmt(last('media_errors'), 0)}",
        "",
        "_Data pulled with the Datadog Metrics Query API (`GET /api/v1/query`) by nvme_report.py._",
    ]
    return "\n".join(lines) + "\n"


def write_csv(rows, path):
    fields = ["time", "under_load"] + [k for k in METRICS if k != "load"]
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_chart(rows, path, args):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed; skipping chart (install your distribution's package, often python3-matplotlib)")
        return
    x = [datetime.fromtimestamp(r["ts"]) for r in rows]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 6), sharex=True)
    for ax in (ax1, ax2):
        ax.fill_between(x, 0, 1, where=[bool(r["under_load"]) for r in rows],
                        transform=ax.get_xaxis_transform(), alpha=0.25, step="post",
                        label="fio burst")
    ax1.plot(x, [r["temp_c"] for r in rows])
    ax1.set_ylabel("Temperature (°C)")
    ax1.legend(loc="upper right")
    ax2.plot(x, [r["latency_ms"] for r in rows])
    ax2.set_ylabel("Avg I/O latency (ms)")
    fig.suptitle(f"NVMe {args.disk} on {args.host}: temperature and latency under load")
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    print(f"Wrote {path}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], parents=[common_parser()],
        epilog="examples:" + __doc__.split("Examples:")[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    window = parser.add_argument_group("time window (pick one)")
    group = window.add_mutually_exclusive_group(required=True)
    group.add_argument("--log", help="log file written by fio/nvme_load.sh")
    group.add_argument("--hours", type=float, help="report on the last N hours")
    group.add_argument("--from", dest="start", help="start, local time 'YYYY-MM-DD HH:MM'")
    window.add_argument("--to", dest="end", help="end, local time (with --from; default now)")
    out = parser.add_argument_group("output")
    out.add_argument("--out-dir", default=".", help="folder for the output files (default: .)")
    out.add_argument("--prefix", default="nvme", help="output file name prefix (default: nvme)")
    out.add_argument("--rollup", type=int, default=60, metavar="SECONDS",
                     help="seconds per data point (default 60)")
    out.add_argument("--no-chart", action="store_true", help="don't write the PNG chart")
    args = parse_args(parser)

    if not args.host:
        parser.error("--host (or DD_HOST) is required: the Datadog hostname of the machine. "
                     "Run `sudo datadog-agent hostname` on it to find it.")
    if not args.disk:
        parser.error("--disk (or NVME_DISK) is required: the NVMe's block device name, in the "
                     "form nvmeXnY. Run `lsblk` on the machine to find it.")
    if args.end and not args.start:
        parser.error("--to only works with --from")

    if args.log:
        start, end = window_from_log(args.log)
    elif args.hours:
        end = int(time.time())
        start = end - int(args.hours * 3600)
    else:
        start = parse_local(args.start)
        end = parse_local(args.end) if args.end else int(time.time())

    data = {}
    for name, query in build_queries(args).items():
        print(f"querying {name}: {query}")
        data[name] = query_series(query, start, end)
    if not any(data.values()):
        sys.exit("No data returned. Check --host / --nvme-device / --disk, the time window, "
                 "and that the Agent was running.")

    os.makedirs(args.out_dir, exist_ok=True)
    path = lambda suffix: os.path.join(args.out_dir, f"{args.prefix}_{suffix}")
    rows = align(data)
    report = summarize(rows, start, end, args)
    with open(path("report.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    write_csv(rows, path("timeseries.csv"))
    if not args.no_chart:
        write_chart(rows, path("report.png"), args)
    print("\n" + report)
    print(f"Wrote {path('report.md')} and {path('timeseries.csv')}")


if __name__ == "__main__":
    main()
