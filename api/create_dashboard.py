#!/usr/bin/env python3
"""Create, update or delete the NVMe dashboard through the Datadog Dashboards API.

The dashboard uses template variables ($host, $nvme_device, $disk), so one
dashboard covers any number of machines and drives; --host, --nvme-device and
--disk only set what it shows by default.

Idempotent: if a dashboard with the same title exists it is updated with
PUT /api/v1/dashboard/{id}; otherwise it is created with POST /api/v1/dashboard.

Examples:
  python3 api/create_dashboard.py --dry-run                 # print the JSON, send nothing
  python3 api/create_dashboard.py                           # all hosts and disks
  python3 api/create_dashboard.py --host <hostname> --disk <disk>
  python3 api/create_dashboard.py --title "Lab NVMe" --site datadoghq.eu
  python3 api/create_dashboard.py --title "Lab NVMe" --delete
"""
import argparse
import json
import sys

from dd_api import app_url, common_parser, parse_args, request, validate_api_key

DEFAULT_TITLE = "NVMe health and performance"

NVME = "{$host,$nvme_device}"   # scope for nvme_smart check metrics
DISK = "{$host,$disk}"          # scope for system.io.* disk metrics


def timeseries(title, queries, display="line"):
    return {
        "definition": {
            "type": "timeseries",
            "title": title,
            "show_legend": True,
            "requests": [{"q": q, "display_type": display} for q in queries],
        }
    }


def query_value(title, query, aggregator="last", precision=1, unit=None):
    definition = {
        "type": "query_value",
        "title": title,
        "requests": [{"q": query, "aggregator": aggregator}],
        "precision": precision,
    }
    if unit:
        definition["custom_unit"] = unit
    return {"definition": definition}


def build_dashboard(args, title):
    return {
        "title": title,
        "description": (
            "NVMe SMART health (nvme_smart Agent check via nvme-cli) and block-device "
            "performance. Pick the machine and drive with the template variables at the top. "
            "Managed by create_dashboard.py."
        ),
        "layout_type": "ordered",
        "template_variables": [
            {"name": "host", "prefix": "host", "available_values": [],
             "defaults": [args.host or "*"]},
            {"name": "nvme_device", "prefix": "nvme_device", "available_values": [],
             "defaults": [args.nvme_device or "*"]},
            {"name": "disk", "prefix": "device", "available_values": [],
             "defaults": [args.disk or "*"]},
        ],
        "widgets": [
            # Health at a glance (worst value across whatever is selected)
            query_value("Wear used", f"max:nvme.percent_used{NVME}", unit="%", precision=0),
            query_value("Available spare", f"min:nvme.available_spare_pct{NVME}", unit="%", precision=0),
            query_value("Media errors", f"max:nvme.media_errors{NVME}", precision=0),
            query_value("Peak temperature", f"max:nvme.temperature_c{NVME}", aggregator="max", unit="°C"),
            # Load vs. what it does to the drive (one line per host/drive)
            timeseries("Load bursts (1 = fio running)",
                       [f"max:nvme.load.active{{$host}} by {{host}}"], display="bars"),
            timeseries("Temperature (°C)", [f"avg:nvme.temperature_c{NVME} by {{host,nvme_device}}"]),
            timeseries("Latency: avg I/O wait (ms)", [f"avg:system.io.await{DISK} by {{host,device}}"]),
            timeseries("IOPS (reads/s, writes/s)", [
                f"avg:system.io.r_s{DISK} by {{host,device}}",
                f"avg:system.io.w_s{DISK} by {{host,device}}",
            ]),
            timeseries("Throughput (KB/s read, write)", [
                f"avg:system.io.rkb_s{DISK} by {{host,device}}",
                f"avg:system.io.wkb_s{DISK} by {{host,device}}",
            ]),
            timeseries("Device utilization (%)", [f"avg:system.io.util{DISK} by {{host,device}}"]),
            timeseries("Host bytes written per interval",
                       [f"sum:nvme.host_bytes_written{NVME} by {{host,nvme_device}}.as_count()"],
                       display="bars"),
        ],
    }


def find_dashboard_id(title):
    """GET /api/v1/dashboard lists dashboard summaries; match on exact title."""
    resp = request("GET", "/api/v1/dashboard")
    for dash in resp.get("dashboards", []):
        if dash.get("title") == title:
            return dash["id"]
    return None


def main():
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], parents=[common_parser()],
        epilog="examples:" + __doc__.split("Examples:")[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--title", help=f"dashboard title (default: '{DEFAULT_TITLE}', "
                                         "plus ' (HOST)' when --host is given)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="print payload, don't call the API")
    action.add_argument("--delete", action="store_true", help="delete the dashboard with this title")
    args = parse_args(parser)

    title = args.title or (f"{DEFAULT_TITLE} ({args.host})" if args.host else DEFAULT_TITLE)
    body = build_dashboard(args, title)
    if args.dry_run:
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return

    validate_api_key()
    existing_id = find_dashboard_id(title)

    if args.delete:
        if not existing_id:
            sys.exit(f"No dashboard titled '{title}'.")
        request("DELETE", f"/api/v1/dashboard/{existing_id}")
        print(f"Deleted dashboard {existing_id}: {title}")
        return

    if existing_id:
        resp = request("PUT", f"/api/v1/dashboard/{existing_id}", body=body)
        print(f"Updated dashboard {existing_id}: {title}")
    else:
        resp = request("POST", "/api/v1/dashboard", body=body)
        print(f"Created dashboard {resp['id']}: {title}")
    print(app_url(resp.get("url", "")))


if __name__ == "__main__":
    main()
