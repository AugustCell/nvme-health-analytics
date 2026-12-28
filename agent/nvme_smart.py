"""Datadog Agent custom check: NVMe health (SMART) metrics via nvme-cli.

Install locations (setup_nvme_monitoring.sh puts them there):
  /etc/datadog-agent/checks.d/nvme_smart.py   <- this file
  /etc/datadog-agent/conf.d/nvme_smart.yaml   <- config (file name must match)

The Agent runs as the unprivileged `dd-agent` user, and `nvme smart-log`
needs root, so by default this check calls nvme through a narrow sudoers rule
(one line per drive, exact arguments):
  dd-agent ALL=(root) NOPASSWD: /usr/sbin/nvme smart-log /dev/nvmeX -o json

Config (one instance per drive):
  init_config:
  instances:
    - device: /dev/nvmeX          # required: controller or namespace
      nvme_bin: /usr/sbin/nvme    # optional: default is whatever `nvme` is on PATH
      use_sudo: true              # optional: false if the Agent can run nvme itself
      sudo_bin: /usr/bin/sudo     # optional
      timeout: 15                 # optional: seconds
      min_collection_interval: 60
      tags: [env:lab]             # optional
"""
import json
import shutil
import subprocess

from datadog_checks.base import AgentCheck

DEFAULT_SUDO_BIN = "/usr/bin/sudo"
DEFAULT_NVME_BIN = shutil.which("nvme") or "/usr/sbin/nvme"
BYTES_PER_DATA_UNIT = 512 * 1000  # NVMe spec: 1 data unit = 1000 x 512 bytes

# metric name -> candidate JSON keys (key names differ a bit across nvme-cli versions)
GAUGES = {
    "nvme.critical_warning": ["critical_warning"],
    "nvme.available_spare_pct": ["avail_spare", "available_spare"],
    "nvme.available_spare_threshold_pct": ["spare_thresh", "available_spare_threshold"],
    "nvme.percent_used": ["percent_used", "percentage_used"],
    "nvme.media_errors": ["media_errors"],
    "nvme.error_log_entries": ["num_err_log_entries"],
    "nvme.unsafe_shutdowns": ["unsafe_shutdowns"],
    "nvme.power_cycles": ["power_cycles"],
    "nvme.power_on_hours": ["power_on_hours"],
    "nvme.controller_busy_minutes": ["controller_busy_time"],
}

# Lifetime counters: sent as monotonic counts so Datadog shows bytes per interval.
COUNTERS = {
    "nvme.host_bytes_written": ["data_units_written"],
    "nvme.host_bytes_read": ["data_units_read"],
}


def _num(value):
    """Parse ints, floats and strings like '1,234' or '45%'."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").replace("%", "").split()[0])
    except (ValueError, IndexError):
        return None


def _first(data, keys):
    for key in keys:
        if key in data:
            return _num(data[key])
    return None


class NvmeSmartCheck(AgentCheck):
    def check(self, instance):
        device = instance.get("device")
        if not device:
            raise ValueError("nvme_smart: each instance needs a 'device', in the form /dev/nvmeX")
        tags = list(instance.get("tags") or []) + ["nvme_device:" + device]
        nvme_bin = instance.get("nvme_bin") or DEFAULT_NVME_BIN
        cmd = [nvme_bin, "smart-log", device, "-o", "json"]
        if instance.get("use_sudo", True):
            cmd = [instance.get("sudo_bin") or DEFAULT_SUDO_BIN, "-n"] + cmd

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=float(instance.get("timeout", 15)), check=True
            )
            data = json.loads(proc.stdout)
        except Exception as exc:  # report the failure in Datadog, then surface it
            msg = getattr(exc, "stderr", None) or str(exc)
            self.service_check(
                "nvme.can_read_smart", AgentCheck.CRITICAL, tags=tags, message=str(msg)[:300]
            )
            raise

        self.service_check("nvme.can_read_smart", AgentCheck.OK, tags=tags)

        # Temperature: nvme-cli JSON reports Kelvin.
        temp = _first(data, ["temperature"])
        if temp is not None:
            self.gauge("nvme.temperature_c", temp - 273.15 if temp > 200 else temp, tags=tags)

        for metric, keys in GAUGES.items():
            value = _first(data, keys)
            if value is not None:
                self.gauge(metric, value, tags=tags)

        for metric, keys in COUNTERS.items():
            units = _first(data, keys)
            if units is not None:
                total_bytes = units * BYTES_PER_DATA_UNIT
                self.monotonic_count(metric, total_bytes, tags=tags)
                self.gauge(metric + "_total", total_bytes, tags=tags)
