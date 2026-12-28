#!/usr/bin/env bash
# Runs repeating fio bursts against a folder on a NVMe drive so the dashboards show
# real activity. It also sends nvme.load.active (1 = busy, 0 = idle, tagged by phase)
# to the local Datadog Agent over DogStatsD, so you can line up load phases with
# temperature and latency. Run with --help for usage.
set -euo pipefail

# Defaults; every one of these can be changed with a flag.
TARGET_DIR=""
HOURS="8"
BURST="120"
IDLE="480"
SIZE="4G"
PHASES_CSV="randwrite,randread,write,read"
IOENGINE="libaio"
STATSD_HOST="${DD_AGENT_HOST:-127.0.0.1}"
STATSD_PORT="${DD_DOGSTATSD_PORT:-8125}"
EXTRA_TAGS=""
INHIBIT=1
FORCE=0

usage() {
  cat <<USAGE
Usage: sudo $0 --dir FOLDER [options]

Required:
  -d, --dir FOLDER         Folder on the NVMe drive to put the test file in.

Load pattern:
  -H, --hours N            How long to run, decimals allowed (default: ${HOURS}).
  -b, --burst SECONDS      Length of each fio burst (default: ${BURST}).
  -i, --idle SECONDS       Pause between bursts (default: ${IDLE}).
  -s, --size SIZE          Test file size, fio syntax e.g. 1G, 512M (default: ${SIZE}).
  -p, --phases LIST        Comma-separated fio patterns to cycle through, from
                           read, write, randread, randwrite, rw, randrw
                           (default: ${PHASES_CSV}).
      --ioengine NAME      fio ioengine (default: ${IOENGINE}; try io_uring or psync).

Datadog:
      --statsd-host HOST   DogStatsD host (default: \$DD_AGENT_HOST or 127.0.0.1).
      --statsd-port PORT   DogStatsD port (default: \$DD_DOGSTATSD_PORT or 8125).
  -t, --tag KEY:VALUE      Extra tag on nvme.load.active. Repeatable.

Safety:
      --no-inhibit         Don't stop the machine sleeping during the run.
      --force              Skip the check that FOLDER is on an NVMe device.
  -h, --help               Show this help.

Examples:
  sudo $0 --dir <test-folder> --hours 0.5                      # 30-minute check
  sudo $0 -d <test-folder> -H 2 -b 60 -i 240 -s 1G             # shorter, smaller
  sudo $0 -d <test-folder> -p randwrite,randread --ioengine io_uring -t env:lab
  sudo -v && sudo nohup $0 --dir <test-folder> --hours 8 --burst 60 > nvme_load.log 2>&1 &   # overnight
USAGE
}

fail() { echo "ERROR: $*" >&2; exit 1; }
need_value() { [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || fail "$1 needs a value (see --help)."; }
is_number() { [[ "$1" =~ ^[0-9]+([.][0-9]+)?$ ]]; }
is_int() { [[ "$1" =~ ^[0-9]+$ ]]; }

ORIG_ARGS=("$@")
while [[ $# -gt 0 ]]; do
  case "$1" in
    -d|--dir)        need_value "$@"; TARGET_DIR="$2"; shift 2 ;;
    -H|--hours)      need_value "$@"; HOURS="$2"; shift 2 ;;
    -b|--burst)      need_value "$@"; BURST="$2"; shift 2 ;;
    -i|--idle)       need_value "$@"; IDLE="$2"; shift 2 ;;
    -s|--size)       need_value "$@"; SIZE="$2"; shift 2 ;;
    -p|--phases)     need_value "$@"; PHASES_CSV="$2"; shift 2 ;;
    --ioengine)      need_value "$@"; IOENGINE="$2"; shift 2 ;;
    --statsd-host)   need_value "$@"; STATSD_HOST="$2"; shift 2 ;;
    --statsd-port)   need_value "$@"; STATSD_PORT="$2"; shift 2 ;;
    -t|--tag)        need_value "$@"; EXTRA_TAGS+=",$2"; shift 2 ;;
    --no-inhibit)    INHIBIT=0; shift ;;
    --force)         FORCE=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

[[ -n "$TARGET_DIR" ]] || { usage >&2; fail "--dir is required."; }
[[ -d "$TARGET_DIR" ]] || fail "$TARGET_DIR is not a folder."
[[ -w "$TARGET_DIR" ]] || fail "Can't write to $TARGET_DIR (run with sudo?)."
is_number "$HOURS" || fail "--hours must be a number."
is_int "$BURST" && (( BURST > 0 )) || fail "--burst must be a whole number of seconds."
is_int "$IDLE" || fail "--idle must be a whole number of seconds."
is_int "$STATSD_PORT" || fail "--statsd-port must be a number."
[[ "$SIZE" =~ ^[0-9]+[KkMmGgTt]?$ ]] || fail "--size must look like 4G, 512M ..."

IFS=',' read -r -a PHASES <<< "$PHASES_CSV"
for p in "${PHASES[@]}"; do
  case "$p" in read|write|randread|randwrite|rw|randrw) ;; *) fail "Unknown phase '$p'." ;; esac
done
TEST_FILE="$TARGET_DIR/fio-test.bin"
command -v fio >/dev/null || fail "fio is not installed (sudo agent/setup_nvme_monitoring.sh --tools-only)."

# Keep the machine from sleeping while this runs (re-runs itself under systemd-inhibit).
if (( INHIBIT )) && [[ -z "${NVME_LOAD_INHIBITED:-}" ]] && command -v systemd-inhibit >/dev/null; then
  if systemd-inhibit --no-ask-password --what=idle:sleep --who=nvme_load --why=probe true 2>/dev/null; then
    exec systemd-inhibit --no-ask-password --what=idle:sleep --who=nvme_load --why="NVMe load test" \
      env NVME_LOAD_INHIBITED=1 "$BASH" "$0" "${ORIG_ARGS[@]}"
  fi
  echo "warning: can't block sleep (needs sudo); the machine may sleep during the run." >&2
fi

# Safety: refuse to run unless the folder really lives on an NVMe device. Follows
# LVM / LUKS / RAID layers down to the physical disk with lsblk.
on_nvme() {
  local src
  src="$(findmnt -no SOURCE --target "$1")" || return 1
  src="${src%%\[*}"                       # btrfs: /dev/nvmeXnYpZ[/@home]
  [[ "$src" == *nvme* ]] && return 0
  [[ -b "$src" ]] && lsblk -nso NAME "$src" 2>/dev/null | grep -q nvme
}
SOURCE="$(findmnt -no SOURCE --target "$TARGET_DIR" || echo unknown)"
if (( ! FORCE )) && ! on_nvme "$TARGET_DIR"; then
  fail "$TARGET_DIR is on $SOURCE, which isn't an NVMe device. Pick a folder on the" \
    "NVMe, or pass --force if you're sure."
fi

metric() {
  echo -n "nvme.load.active:$1|g|#phase:$2${EXTRA_TAGS}" \
    > "/dev/udp/${STATSD_HOST}/${STATSD_PORT}" 2>/dev/null || true
}
cleanup() { metric 0 idle; rm -f "$TEST_FILE"; echo "[$(date '+%F %T')] stopped, test file removed"; }
trap cleanup EXIT

END=$(( $(date +%s) + $(awk "BEGIN{printf \"%d\", $HOURS*3600}") ))
i=0
# The report script reads the "start" and "stopped" lines: keep their format.
echo "[$(date '+%F %T')] start: target=$SOURCE dir=$TARGET_DIR hours=$HOURS burst=${BURST}s" \
  "idle=${IDLE}s size=$SIZE phases=$PHASES_CSV"

while (( $(date +%s) < END )); do
  PHASE="${PHASES[$(( i % ${#PHASES[@]} ))]}"
  case "$PHASE" in rand*) BS=4k; DEPTH=32 ;; *) BS=1M; DEPTH=8 ;; esac
  echo "[$(date '+%F %T')] burst $((i+1)): $PHASE bs=$BS"
  metric 1 "$PHASE"
  fio --name="$PHASE" --filename="$TEST_FILE" --size="$SIZE" --rw="$PHASE" --bs="$BS" \
      --iodepth="$DEPTH" --ioengine="$IOENGINE" --direct=1 --runtime="$BURST" --time_based \
      --group_reporting --output-format=terse --terse-version=3 > /dev/null
  metric 0 idle
  i=$((i+1))
  (( $(date +%s) + IDLE < END )) || break
  # Report idle every 60s so the gauge stays continuous.
  for (( s=0; s<IDLE; s+=60 )); do metric 0 idle; sleep $(( IDLE-s < 60 ? IDLE-s : 60 )); done
done
