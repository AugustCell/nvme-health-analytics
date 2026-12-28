#!/usr/bin/env bash
#
# Sets up NVMe health monitoring for Datadog on Linux.
#
# Full setup needs the Datadog Agent already installed (one-line command from
# the Datadog UI) and nvme_smart.py in the same folder as this script.
# With --tools-only, it just installs nvme-cli and fio and checks the drives
# are readable; the Agent is not needed. Run with --help for usage.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
readonly SUDOERS_FILE="/etc/sudoers.d/dd-agent-nvme"

# Defaults; every one of these can be changed with a flag.
DEVICES=()
TAGS=()
DD_HOSTNAME=""
INTERVAL=60
NVME_BIN=""
DD_DIR="/etc/datadog-agent"
AGENT_USER="dd-agent"
SKIP_INSTALL=0
TOOLS_ONLY=0
UNINSTALL=0
NO_SUDO=0

usage() {
  cat <<USAGE
Usage: sudo $0 [options]

Installs nvme-cli and fio, installs the nvme_smart Agent check for one or more
NVMe drives, allows the Agent user to read SMART data, and restarts the Agent.

Drives:
  -d, --device DEV        NVMe controller to monitor, in the form /dev/nvmeX. Repeat for
                          several drives. Default: every NVMe controller found.

Datadog Agent:
  -n, --hostname NAME     Set this hostname in the Agent config. Default: leave
                          the Agent's hostname as it is.
  -t, --tag KEY:VALUE     Extra tag on the check's metrics. Repeatable.
  -i, --interval SECONDS  How often the check runs (default: ${INTERVAL}).
      --agent-dir DIR     Agent config folder (default: ${DD_DIR}).
      --agent-user USER   User the Agent runs as (default: ${AGENT_USER}).
      --no-sudo           Don't add a sudoers rule; the check runs nvme directly.
                          Only for Agents that run as root or have the access.

Tools:
      --nvme-bin PATH     Path to the nvme binary (default: found on PATH).
      --skip-install      Don't install packages (nvme-cli and fio must exist).

Modes:
      --tools-only        Install nvme-cli and fio, check the drives, then stop.
      --uninstall         Remove the check, its config and the sudoers rule.
  -h, --help              Show this help.

Examples:
  sudo $0                                   # all NVMe drives, keep hostname
  sudo $0 --tools-only                      # no Agent needed
  sudo $0 -d <drive> -d <another-drive> -t env:lab -t team:storage
  sudo $0 --device <drive> --hostname <hostname> --interval 30
  sudo $0 --skip-install --nvme-bin /usr/local/sbin/nvme
  sudo $0 --uninstall
USAGE
}

say() {
  printf '\n==> %s\n' "$*"
}

fail() {
  printf '\nERROR: %s\n' "$*" >&2
  exit 1
}

need_value() {
  [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || fail "$1 needs a value (see --help)."
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -d|--device)     need_value "$@"; DEVICES+=("$2"); shift 2 ;;
      -n|--hostname)   need_value "$@"; DD_HOSTNAME="$2"; shift 2 ;;
      -t|--tag)        need_value "$@"; TAGS+=("$2"); shift 2 ;;
      -i|--interval)   need_value "$@"; INTERVAL="$2"; shift 2 ;;
      --agent-dir)     need_value "$@"; DD_DIR="$2"; shift 2 ;;
      --agent-user)    need_value "$@"; AGENT_USER="$2"; shift 2 ;;
      --nvme-bin)      need_value "$@"; NVME_BIN="$2"; shift 2 ;;
      --no-sudo)       NO_SUDO=1; shift ;;
      --skip-install)  SKIP_INSTALL=1; shift ;;
      --tools-only)    TOOLS_ONLY=1; shift ;;
      --uninstall)     UNINSTALL=1; shift ;;
      -h|--help)       usage; exit 0 ;;
      *)               echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    esac
  done
}

#######################################
# Reject values that would be unsafe in a sudoers rule or YAML file.
#######################################
validate_args() {
  local dev tag
  # ${arr[@]+...} keeps empty arrays working under set -u on bash < 4.4.
  for dev in ${DEVICES[@]+"${DEVICES[@]}"}; do
    [[ "${dev}" =~ ^/dev/nvme[0-9]+(n[0-9]+)?$ ]] \
      || fail "'${dev}' doesn't look like an NVMe device (expected the form /dev/nvmeX, where X is a number)."
  done
  for tag in ${TAGS[@]+"${TAGS[@]}"}; do
    [[ "${tag}" =~ ^[A-Za-z][A-Za-z0-9_./:-]*$ ]] \
      || fail "Tag '${tag}' has unsupported characters (use key:value)."
  done
  if [[ -n "${DD_HOSTNAME}" && ! "${DD_HOSTNAME}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    fail "Hostname '${DD_HOSTNAME}' has unsupported characters."
  fi
  [[ "${INTERVAL}" =~ ^[0-9]+$ && "${INTERVAL}" -ge 15 ]] \
    || fail "--interval must be a whole number of seconds, 15 or more."
  if [[ -n "${NVME_BIN}" && ! "${NVME_BIN}" =~ ^/[A-Za-z0-9_./-]+$ ]]; then
    fail "--nvme-bin must be an absolute path without spaces."
  fi
}

#######################################
# Check that everything the full setup needs is in place.
#######################################
check_agent_prereqs() {
  if [[ ! -f "${SCRIPT_DIR}/nvme_smart.py" ]]; then
    fail "nvme_smart.py must be next to this script."
  fi
  if ! command -v datadog-agent >/dev/null || [[ ! -d "${DD_DIR}" ]]; then
    fail "Datadog Agent not found (no datadog-agent command or no ${DD_DIR})." \
      "Install it first (Datadog UI > Integrations > Install Agents), pass --agent-dir," \
      "or use --tools-only to install just nvme-cli and fio."
  fi
  if ! id -u "${AGENT_USER}" >/dev/null 2>&1; then
    fail "User '${AGENT_USER}' doesn't exist. Pass the Agent's user with --agent-user."
  fi
}

#######################################
# Install nvme-cli and fio with whatever package manager this distro has.
#######################################
install_tools() {
  if command -v nvme >/dev/null && command -v fio >/dev/null; then
    say "nvme-cli and fio are already installed"
    return
  fi
  if (( SKIP_INSTALL )); then
    fail "nvme-cli and fio are needed. Install them, or drop --skip-install."
  fi

  say "Installing nvme-cli and fio"
  if command -v apt-get >/dev/null; then
    apt-get update -qq
    apt-get install -y nvme-cli fio
  elif command -v dnf >/dev/null; then
    dnf install -y nvme-cli fio
  elif command -v yum >/dev/null; then
    yum install -y nvme-cli fio
  elif command -v zypper >/dev/null; then
    zypper --non-interactive install nvme-cli fio
  elif command -v pacman >/dev/null; then
    pacman -S --needed --noconfirm nvme-cli fio
  elif command -v apk >/dev/null; then
    apk add nvme-cli fio
  else
    fail "No supported package manager found. Install nvme-cli and fio" \
      "yourself, then rerun with --skip-install."
  fi
}

#######################################
# Fill DEVICES with every NVMe controller (/dev/nvmeX).
#######################################
detect_devices() {
  local dev
  for dev in /dev/nvme*; do
    if [[ "${dev}" =~ ^/dev/nvme[0-9]+$ && -c "${dev}" ]]; then
      DEVICES+=("${dev}")
    fi
  done
  (( ${#DEVICES[@]} )) || fail "No NVMe controllers found in /dev. Pass one with --device."
  say "Found NVMe controllers: ${DEVICES[*]}"
}

#######################################
# List the NVMe drives and check that SMART data can be read from each.
#######################################
check_drives() {
  local dev
  say "NVMe drives this machine can see"
  "${NVME_BIN}" list
  for dev in "${DEVICES[@]}"; do
    if ! "${NVME_BIN}" smart-log "${dev}" -o json >/dev/null; then
      fail "Can't read SMART data from ${dev}. Check the device name in" \
        "'nvme list' (use the controller, in the form /dev/nvmeX)."
    fi
    echo "SMART data readable: ${dev}"
  done
}

#######################################
# Install the custom Agent check and one config instance per drive.
#######################################
install_check() {
  local check_file="${DD_DIR}/checks.d/nvme_smart.py"
  local check_config="${DD_DIR}/conf.d/nvme_smart.yaml"
  local use_sudo="true"
  local dev tag
  (( NO_SUDO )) && use_sudo="false"

  say "Installing the custom check"
  mkdir -p "${DD_DIR}/checks.d" "${DD_DIR}/conf.d"
  install -m 644 "${SCRIPT_DIR}/nvme_smart.py" "${check_file}"
  {
    echo "# Written by setup_nvme_monitoring.sh. Rerun it to change this file."
    echo "init_config:"
    echo "instances:"
    for dev in "${DEVICES[@]}"; do
      echo "  - device: ${dev}"
      echo "    nvme_bin: ${NVME_BIN}"
      echo "    use_sudo: ${use_sudo}"
      echo "    min_collection_interval: ${INTERVAL}"
      if (( ${#TAGS[@]} )); then
        echo "    tags:"
        for tag in "${TAGS[@]}"; do
          echo "      - \"${tag}\""
        done
      fi
    done
  } > "${check_config}"
  chmod 644 "${check_config}"
  chown "${AGENT_USER}:" "${check_file}" "${check_config}" 2>/dev/null || true
}

#######################################
# Let the Agent user read SMART data as root, and nothing else:
# one exact command per drive.
#######################################
allow_smart_log() {
  local tmp_file dev

  if (( NO_SUDO )); then
    rm -f "${SUDOERS_FILE}"
    return
  fi
  say "Allowing ${AGENT_USER} to run 'nvme smart-log' as root (exact commands only)"
  tmp_file="$(mktemp)"
  for dev in "${DEVICES[@]}"; do
    echo "${AGENT_USER} ALL=(root) NOPASSWD: ${NVME_BIN} smart-log ${dev} -o json"
  done > "${tmp_file}"
  if ! visudo -cf "${tmp_file}" >/dev/null; then
    rm -f "${tmp_file}"
    fail "sudoers rule failed validation."
  fi
  install -m 440 "${tmp_file}" "${SUDOERS_FILE}"
  rm -f "${tmp_file}"
}

#######################################
# Set a fixed hostname in the Agent config (only with --hostname).
#######################################
set_agent_hostname() {
  local agent_config="${DD_DIR}/datadog.yaml"
  [[ -n "${DD_HOSTNAME}" ]] || return 0

  say "Setting the Datadog hostname: ${DD_HOSTNAME}"
  if grep -qE '^hostname:' "${agent_config}"; then
    sed -i "s|^hostname:.*|hostname: ${DD_HOSTNAME}|" "${agent_config}"
  else
    echo "hostname: ${DD_HOSTNAME}" >> "${agent_config}"
  fi
}

restart_agent() {
  say "Restarting the Agent"
  if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; then
    systemctl enable datadog-agent >/dev/null 2>&1 || true
    systemctl restart datadog-agent
  elif command -v service >/dev/null; then
    service datadog-agent restart
  else
    echo "Couldn't restart the Agent automatically; restart it yourself."
  fi
  sleep 10
}

test_check() {
  say "Test run of the check (values printed here are what Datadog receives)"
  sudo -u "${AGENT_USER}" -- datadog-agent check nvme_smart
}

uninstall() {
  say "Removing the nvme_smart check"
  rm -fv "${DD_DIR}/checks.d/nvme_smart.py" "${DD_DIR}/conf.d/nvme_smart.yaml" \
    "${SUDOERS_FILE}"
  if command -v datadog-agent >/dev/null; then
    restart_agent
  fi
  say "Done. nvme-cli, fio and any hostname set in ${DD_DIR}/datadog.yaml were left as they are."
}

main() {
  parse_args "$@"
  validate_args

  if (( EUID != 0 )); then
    fail "Run with sudo."
  fi
  if (( UNINSTALL )); then
    uninstall
    exit 0
  fi
  if (( ! TOOLS_ONLY )); then
    check_agent_prereqs
  fi

  install_tools
  NVME_BIN="${NVME_BIN:-$(command -v nvme)}"
  [[ -x "${NVME_BIN}" ]] || fail "nvme binary not found at '${NVME_BIN}'."
  (( ${#DEVICES[@]} )) || detect_devices
  check_drives

  if (( TOOLS_ONLY )); then
    say "Done. nvme-cli and fio are installed; SMART data is readable from" \
      "${DEVICES[*]}." \
      "Nothing is sent to Datadog yet."
    echo "To add monitoring, install the Datadog Agent, then rerun this" \
      "script without --tools-only."
    exit 0
  fi

  install_check
  allow_smart_log
  set_agent_hostname
  restart_agent
  test_check

  say "Done. In Datadog, open Metrics > Explorer and search for 'nvme.'" \
    "(allow 2-3 minutes)."
  echo "Datadog hostname of this machine (use it as --host / DD_HOST for the API scripts):"
  echo "  $(datadog-agent hostname 2>/dev/null | tail -n 1 || echo unknown)"
}

main "$@"
