#!/usr/bin/env python3
"""Create, update or delete NVMe alerts through the Datadog Monitors API.

Every monitor is a multi-alert grouped by {host, nvme_device}: one set of
monitors covers every machine and drive running the nvme_smart check, and each
drive alerts on its own. Use --host to limit them to a single machine.

Each monitor is checked with POST /api/v1/monitor/validate first, then created
(POST /api/v1/monitor) or, if one with the same name and project tag already
exists, updated (PUT /api/v1/monitor/{id}). Safe to run repeatedly.

Examples:
  python3 api/create_monitors.py --dry-run
  python3 api/create_monitors.py --notify @you@example.com --notify @slack-ops
  python3 api/create_monitors.py --host <hostname> --temp-warning 60 --temp-critical 68
  python3 api/create_monitors.py --tag env:prod --tag team:storage
  python3 api/create_monitors.py --delete
"""
import argparse
import json

from dd_api import app_url, common_parser, nvme_scope, parse_args, request, validate_api_key

DEFAULT_PROJECT_TAG = "project:nvme-datadog"
GROUP_BY = "by {host,nvme_device}"
DRIVE = "{{nvme_device.name}} on {{host.name}}"


def _n(value):
    """70.0 -> '70', 62.5 -> '62.5' (the query threshold must match options.thresholds)."""
    return f"{value:g}"


def build_monitors(args):
    who = "\n\n" + " ".join(args.notify) if args.notify else ""
    on_host = f" on {args.host}" if args.host else ""
    scope = nvme_scope(args)
    tags = [args.project_tag, "managed-by:create_monitors.py"] + args.tag
    if args.host:
        tags.append(f"host:{args.host}")
    no_data = {"notify_no_data": True, "no_data_timeframe": args.no_data_minutes}
    prefix = args.name_prefix

    return [
        {
            "name": f"{prefix} Temperature high{on_host}",
            "type": "metric alert",
            "query": f"avg(last_5m):avg:nvme.temperature_c{{{scope}}} {GROUP_BY} > {_n(args.temp_critical)}",
            "message": f"NVMe {DRIVE} is at {{{{value}}}} °C (threshold {{{{threshold}}}} °C). "
                       "Sustained heat leads to thermal throttling and slower I/O." + who,
            "options": {"thresholds": {"critical": args.temp_critical, "warning": args.temp_warning},
                        **no_data},
            "tags": tags,
        },
        {
            "name": f"{prefix} Critical warning raised{on_host}",
            "type": "metric alert",
            "query": f"max(last_5m):max:nvme.critical_warning{{{scope}}} {GROUP_BY} > 0",
            "message": f"NVMe {DRIVE} set its SMART critical_warning field to {{{{value}}}}. "
                       "Run `sudo nvme smart-log {{nvme_device.name}}` on the host to see which "
                       "bit is set." + who,
            "options": {"thresholds": {"critical": 0}},
            "tags": tags,
        },
        {
            "name": f"{prefix} Available spare low{on_host}",
            "type": "metric alert",
            "query": f"min(last_15m):min:nvme.available_spare_pct{{{scope}}} {GROUP_BY} "
                     f"< {_n(args.spare_critical)}",
            "message": f"Available spare blocks on NVMe {DRIVE} are at {{{{value}}}}%. "
                       "The drive is wearing out." + who,
            "options": {"thresholds": {"critical": args.spare_critical,
                                       "warning": args.spare_warning}},
            "tags": tags,
        },
        {
            "name": f"{prefix} New media errors{on_host}",
            "type": "metric alert",
            "query": f"change(max(last_1h),last_1h):max:nvme.media_errors{{{scope}}} {GROUP_BY} > 0",
            "message": f"Media errors on NVMe {DRIVE} increased by {{{{value}}}} in the last hour. "
                       "Back up anything important on this drive." + who,
            "options": {"thresholds": {"critical": 0}},
            "tags": tags,
        },
        {
            "name": f"{prefix} SMART data unreadable{on_host}",
            "type": "service check",
            "query": f'"nvme.can_read_smart".over("{scope}").by("host","nvme_device")'
                     f".last(2).count_by_status()",
            "message": f"The nvme_smart Agent check can't read SMART data from {DRIVE}. "
                       "Check `sudo datadog-agent check nvme_smart` and the sudoers rule "
                       "in /etc/sudoers.d/dd-agent-nvme." + who,
            "options": {"thresholds": {"critical": 1, "warning": 1, "ok": 1}, **no_data},
            "tags": tags,
        },
    ]


def find_monitor_id(name, project_tag):
    """GET /api/v1/monitor filtered by name and our project tag."""
    resp = request("GET", "/api/v1/monitor",
                   params={"name": name, "monitor_tags": project_tag})
    for mon in resp:
        if mon.get("name") == name:
            return mon["id"]
    return None


def main():
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], parents=[common_parser()],
        epilog="examples:" + __doc__.split("Examples:")[1], formatter_class=argparse.RawDescriptionHelpFormatter)
    opts = parser.add_argument_group("monitor options")
    opts.add_argument("--notify", action="append", default=[], metavar="HANDLE",
                      help="notification handle, e.g. @you@example.com or @slack-channel "
                           "(repeatable)")
    opts.add_argument("--temp-warning", type=float, default=65, metavar="C",
                      help="temperature warning threshold in °C (default 65)")
    opts.add_argument("--temp-critical", type=float, default=70, metavar="C",
                      help="temperature critical threshold in °C (default 70)")
    opts.add_argument("--spare-warning", type=float, default=30, metavar="PCT",
                      help="available spare warning threshold in %% (default 30)")
    opts.add_argument("--spare-critical", type=float, default=20, metavar="PCT",
                      help="available spare critical threshold in %% (default 20)")
    opts.add_argument("--no-data-minutes", type=int, default=10, metavar="MIN",
                      help="alert when a drive stops reporting for this long (default 10)")
    opts.add_argument("--tag", action="append", default=[], metavar="KEY:VALUE",
                      help="extra tag to put on every monitor (repeatable)")
    opts.add_argument("--project-tag", default=DEFAULT_PROJECT_TAG,
                      help=f"tag used to find monitors on later runs (default {DEFAULT_PROJECT_TAG})")
    opts.add_argument("--name-prefix", default="[NVMe]",
                      help="prefix for monitor names (default '[NVMe]')")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="print payloads, don't call the API")
    action.add_argument("--delete", action="store_true",
                        help="delete the monitors this script would create")
    args = parse_args(parser)

    if args.temp_warning >= args.temp_critical:
        parser.error("--temp-warning must be below --temp-critical")
    if args.spare_warning <= args.spare_critical:
        parser.error("--spare-warning must be above --spare-critical")

    monitors = build_monitors(args)
    if args.dry_run:
        print(json.dumps(monitors, indent=2, ensure_ascii=False))
        return

    validate_api_key()
    for body in monitors:
        existing_id = find_monitor_id(body["name"], args.project_tag)
        if args.delete:
            if existing_id:
                request("DELETE", f"/api/v1/monitor/{existing_id}")
                print(f"Deleted  {existing_id}: {body['name']}")
            else:
                print(f"Not found: {body['name']}")
            continue
        request("POST", "/api/v1/monitor/validate", body=body)  # exits with details if invalid
        if existing_id:
            request("PUT", f"/api/v1/monitor/{existing_id}", body=body)
            print(f"Updated  {existing_id}: {body['name']}")
        else:
            resp = request("POST", "/api/v1/monitor", body=body)
            print(f"Created  {resp['id']}: {body['name']}")
    if not args.delete:
        print(app_url(f"/monitors/manage?q=tag%3A%22{args.project_tag}%22"))


if __name__ == "__main__":
    main()
