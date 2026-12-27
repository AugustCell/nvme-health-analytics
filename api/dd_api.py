"""Minimal Datadog REST API client plus the settings every script shares.

Every script goes through `request()`, so authentication, retries, rate-limit
handling and error reporting live in one place. Standard library only.

Settings are resolved in this order (first one wins):
  1. command-line flags        --site, --host, --nvme-device, --disk
  2. environment variables     DD_SITE, DD_HOST, NVME_DEVICE, NVME_DISK
  3. an env file               --env-file PATH, or ./.env, or .env in the repo root
  4. built-in defaults

Keys are read only from the environment or the env file, never from flags,
so they don't end up in shell history or `ps` output:
  DD_API_KEY   identifies your Datadog org (always required)
  DD_APP_KEY   acts as a user; needed to read data and manage dashboards/monitors
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_SITE = "datadoghq.com"
KNOWN_SITES = (
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com",
    "datadoghq.eu", "ap1.datadoghq.com", "ap2.datadoghq.com", "ddog-gov.com",
)
DEFAULT_DISK = "nvme0n1"

_site = DEFAULT_SITE


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

def load_env_file(path):
    """Read KEY=VALUE lines into os.environ without overriding what's already set."""
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, sep, value = line.partition("=")
            if not sep:
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)


def _default_env_file():
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # api/..
    for candidate in (os.path.join(os.getcwd(), ".env"), os.path.join(repo_root, ".env")):
        if os.path.isfile(candidate):
            return candidate
    return None


def common_parser():
    """Flags shared by every API script. Use as a `parents=[...]` parser."""
    parser = argparse.ArgumentParser(add_help=False)
    group = parser.add_argument_group("Datadog / target settings")
    group.add_argument("--env-file", metavar="PATH",
                       help="file with DD_API_KEY, DD_APP_KEY etc. "
                            "(default: ./.env, else .env in the repo root, if present)")
    group.add_argument("--site", help=f"Datadog site, e.g. us5.datadoghq.com "
                                      f"(env DD_SITE, default {DEFAULT_SITE})")
    group.add_argument("--host", help="Datadog hostname of the NVMe machine "
                                      "(env DD_HOST; default: all hosts)")
    group.add_argument("--nvme-device", metavar="DEV",
                       help="NVMe controller the check reports on, e.g. /dev/nvme1 "
                            "(env NVME_DEVICE; default: all drives on the host)")
    group.add_argument("--disk", help="block device name for system.io.* metrics, e.g. nvme1n1 "
                                      "(env NVME_DISK; default: derived from --nvme-device, "
                                      f"else {DEFAULT_DISK})")
    return parser


def parse_args(parser):
    """Parse argv, load the env file, and fill unset settings from the environment."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file")
    known, _ = pre.parse_known_args()
    env_file = known.env_file or _default_env_file()
    if known.env_file and not os.path.isfile(known.env_file):
        sys.exit(f"--env-file {known.env_file}: file not found")
    if env_file:
        load_env_file(env_file)

    args = parser.parse_args()
    args.site = args.site or os.environ.get("DD_SITE") or DEFAULT_SITE
    args.host = args.host or os.environ.get("DD_HOST") or None
    args.nvme_device = args.nvme_device or os.environ.get("NVME_DEVICE") or None
    args.disk = (args.disk or os.environ.get("NVME_DISK")
                 or _disk_from_device(args.nvme_device) or DEFAULT_DISK)

    if args.site not in KNOWN_SITES:
        print(f"warning: '{args.site}' is not a known Datadog site "
              f"({', '.join(KNOWN_SITES)})", file=sys.stderr)
    configure(args.site)
    return args


def _disk_from_device(device):
    """/dev/nvme1 -> nvme1n1 (first namespace); /dev/nvme1n2 -> nvme1n2."""
    if not device:
        return None
    name = os.path.basename(device)
    return name if "n" in name[4:] else name + "n1"


def scope(*tags):
    """Join tag filters into a query scope; '*' when there are none."""
    tags = [t for t in tags if t]
    return ",".join(tags) if tags else "*"


def nvme_scope(args):
    """Scope for metrics from the nvme_smart check."""
    return scope(args.host and f"host:{args.host}",
                 args.nvme_device and f"nvme_device:{args.nvme_device}")


def disk_scope(args):
    """Scope for the Agent's system.io.* disk metrics."""
    return scope(args.host and f"host:{args.host}", f"device:{args.disk}")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def configure(site):
    global _site
    _site = site


def base_url():
    return f"https://api.{_site}"


def app_url(path=""):
    """Web UI URL for this site (US1, EU and gov use an app. prefix, the others don't)."""
    prefixed = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com")
    host = f"app.{_site}" if _site in prefixed else _site
    return f"https://{host}{path}"


def _headers(need_app_key):
    api_key = os.environ.get("DD_API_KEY")
    app_key = os.environ.get("DD_APP_KEY")
    if not api_key:
        sys.exit("DD_API_KEY is not set. Put it in .env or export it (see README > API keys).")
    if need_app_key and not app_key:
        sys.exit("DD_APP_KEY is not set. Put it in .env or export it (see README > API keys).")
    headers = {
        "DD-API-KEY": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if need_app_key:
        headers["DD-APPLICATION-KEY"] = app_key
    return headers


def request(method, path, body=None, params=None, need_app_key=True, retries=3):
    """Call the Datadog API and return parsed JSON.

    Retries on HTTP 429 (waiting for the time Datadog asks for in
    X-RateLimit-Reset), on 5xx errors and on network errors, with backoff.
    """
    url = base_url() + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None

    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url, data=data, method=method, headers=_headers(need_app_key)
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            detail = err.read().decode(errors="replace")
            if err.code == 429 and attempt < retries:
                wait = int(err.headers.get("X-RateLimit-Reset") or 5)
                print(f"  rate limited, retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if err.code >= 500 and attempt < retries:
                time.sleep(2 ** attempt)
                continue
            hint = {
                403: " (check the key is valid for this site (--site / DD_SITE) "
                     "and the app key has the needed scopes)",
                404: " (wrong site, or the object doesn't exist)",
            }.get(err.code, "")
            sys.exit(f"{method} {path} failed: HTTP {err.code}{hint}\n{detail}")
        except urllib.error.URLError as err:
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            sys.exit(f"Could not reach {base_url()}: {err.reason}")


def validate_api_key():
    """GET /api/v1/validate: cheap check that DD_API_KEY works for this site."""
    resp = request("GET", "/api/v1/validate", need_app_key=False)
    if not resp.get("valid"):
        sys.exit("Datadog rejected DD_API_KEY.")
    print(f"API key valid for {_site}")
