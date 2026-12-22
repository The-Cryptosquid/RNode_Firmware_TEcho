#!/usr/bin/env bash
#
# Build this firmware and flash it to a LilyGO T-Echo.
#
# Builds and packages the firmware from the repository this script is in,
# flashes it, registers the firmware hash with the RNode and restores the
# display settings (backlight intensity and blanking timeout).
#
# The T-Echo must already be set up as an RNode (rnodeconf --autoinstall),
# and no phone may be connected to it over Bluetooth while flashing.
#
# Usage: tools/techo-flash.sh [options]
#   -p, --port PORT      Serial port (default: auto-detect the T-Echo)
#   -i, --intensity N    Display backlight intensity 0-255 to set (default: 0)
#   -t, --timeout S      Display blanking timeout in seconds, 0 = never (default: 0)
#                        Note: on the T-Echo, blanking wipes the e-ink screen to white.
#       --pull           Pull the latest version of this repository before building
#       --build-only     Build and package only, don't flash or touch the device
#   -y, --yes            Don't ask for confirmation before flashing
#   -h, --help           Show this help

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FW_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PORT=""
INTENSITY=0
TIMEOUT=0
PULL=0
BUILD_ONLY=0
ASSUME_YES=0

USB_VID="239a"
APP_PID="80da"         # T-Echo running RNode firmware
BOOTLOADER_PID="0029"  # T-Echo in its UF2/DFU bootloader

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

usage() { sed -n '3,/^$/{s/^# \{0,1\}//;p}' "$0" | sed '/^set -euo/,$d'; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    -p|--port)      PORT="${2:?}"; shift 2 ;;
    -i|--intensity) INTENSITY="${2:?}"; shift 2 ;;
    -t|--timeout)   TIMEOUT="${2:?}"; shift 2 ;;
    --pull)         PULL=1; shift ;;
    --build-only)   BUILD_ONLY=1; shift ;;
    -y|--yes)       ASSUME_YES=1; shift ;;
    -h|--help)      usage; exit 0 ;;
    *)              die "Unknown option: $1 (see --help)" ;;
  esac
done

[[ "$INTENSITY" =~ ^[0-9]+$ && "$INTENSITY" -le 255 ]] || die "Intensity must be 0-255"
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || die "Timeout must be a number of seconds"

# --- Tools -----------------------------------------------------------------

for tool in git make arduino-cli adafruit-nrfutil; do
  command -v "$tool" >/dev/null || die "'$tool' not found in PATH"
done
if [[ $BUILD_ONLY -eq 0 ]]; then
  command -v rnodeconf >/dev/null || die "'rnodeconf' not found in PATH"
  command -v udevadm >/dev/null || die "'udevadm' not found in PATH"
fi

# --- Device helpers ----------------------------------------------------------

# Prints the /dev/ttyACM* port of a T-Echo with the given USB product ID
find_port() {
  local pid="$1" dev
  for dev in /dev/ttyACM*; do
    [[ -e "$dev" ]] || continue
    local props
    props="$(udevadm info -q property "$dev" 2>/dev/null)" || continue
    if grep -qx "ID_VENDOR_ID=$USB_VID" <<<"$props" && grep -qx "ID_MODEL_ID=$pid" <<<"$props"; then
      echo "$dev"; return 0
    fi
  done
  return 1
}

# Waits up to $2 seconds for a T-Echo with product ID $1, prints its port
wait_for_port() {
  local pid="$1" secs="$2" i port
  for ((i = 0; i < secs; i++)); do
    if port="$(find_port "$pid")"; then echo "$port"; return 0; fi
    sleep 1
  done
  return 1
}

# --- Source ------------------------------------------------------------------

cd "$FW_DIR"
[[ -f RNode_Firmware.ino ]] || die "No firmware source in $FW_DIR"
if [[ $PULL -eq 1 ]]; then
  info "Pulling the latest version"
  git pull --ff-only
fi
info "Firmware source: $(git log -1 --format='%h %cd %s' --date=short 2>/dev/null || echo 'not a git checkout')"

# --- Build -------------------------------------------------------------------

# Libraries this firmware needs on top of the stock build (no-op if installed)
arduino-cli lib install TinyGPSPlus Crypto >/dev/null 2>&1 || warn "Couldn't install the TinyGPSPlus and Crypto libraries; the build may fail"

info "Building T-Echo firmware (this takes a minute)"
BUILD_LOG="$(mktemp)"
trap 'rm -f "$BUILD_LOG"' EXIT
if ! make firmware-techo >"$BUILD_LOG" 2>&1; then
  grep -E 'error' "$BUILD_LOG" | head -20 >&2 || true
  die "Build failed (if a library or board package is missing, see the prep-nrf target in the Makefile)"
fi
grep -E '^Sketch uses' "$BUILD_LOG" || true

HEX="build/rnode_firmware_techo.hex"
ZIP="build/rnode_firmware_techo.zip"
cp build/adafruit.nrf52.pca10056/RNode_Firmware.ino.hex "$HEX"
adafruit-nrfutil dfu genpkg --dev-type 0x0052 --application "$HEX" "$ZIP" >/dev/null
info "Firmware package: $FW_DIR/$ZIP"

if [[ $BUILD_ONLY -eq 1 ]]; then
  info "Build only, not flashing. Done."
  exit 0
fi

# --- Flash -------------------------------------------------------------------

if [[ -z "$PORT" ]]; then
  if ! PORT="$(find_port "$APP_PID")"; then
    if find_port "$BOOTLOADER_PID" >/dev/null; then
      die "The T-Echo is in its bootloader. Press reset once to start the firmware, then run this again."
    fi
    die "No T-Echo found. Plug it into a USB port with a data cable or pass --port."
  fi
fi
[[ -e "$PORT" ]] || die "Port $PORT doesn't exist"
info "Using T-Echo on $PORT"

echo
echo "  Make sure no phone is connected to the RNode over Bluetooth."
echo "  To return to stock firmware at any time: rnodeconf --autoinstall"
echo
if [[ $ASSUME_YES -eq 0 ]]; then
  read -r -p "Flash the firmware to $PORT now? [y/N] " reply
  [[ "$reply" =~ ^[Yy]$ ]] || { echo "Not flashing."; exit 0; }
fi

info "Flashing"
adafruit-nrfutil dfu serial --package "$ZIP" -p "$PORT" -b 115200 -t 1200

info "Waiting for the T-Echo to restart"
sleep 3
PORT="$(wait_for_port "$APP_PID" 30)" || die "The T-Echo didn't come back after flashing. Press reset once, then register the firmware hash manually (rnodeconf <port> -L, then --firmware-hash)."
sleep 4

# The firmware ignores the host until it has finished starting, which takes a
# few seconds longer since the e-paper cleaning cycle at boot. Retry rnodeconf
# steps instead of failing on the first "RNode did not respond".
RETRIES=5
info "Reading firmware hash"
HASH=""
for ((try = 1; try <= RETRIES; try++)); do
  HASH="$(rnodeconf "$PORT" -L 2>&1 | grep 'actual firmware hash' | grep -oE '[0-9a-f]{64}' | head -1)" || true
  [[ -n "$HASH" ]] && break
  sleep 3
done
[[ -n "$HASH" ]] || die "Couldn't read the firmware hash from $PORT. Is a phone connected over Bluetooth? Try: rnodeconf $PORT -L"
echo "    $HASH"

info "Registering firmware hash"
HASH_SET=0
for ((try = 1; try <= RETRIES; try++)); do
  if rnodeconf "$PORT" --firmware-hash "$HASH" 2>&1 | grep -q 'Firmware hash set'; then HASH_SET=1; break; fi
  sleep 3
done
[[ $HASH_SET -eq 1 ]] || die "Setting the firmware hash failed. Try: rnodeconf $PORT --firmware-hash $HASH"

# The device restarts after the hash is set. Opening the port too early can
# leave it sitting in the bootloader, so give it time before talking to it.
info "Waiting for the T-Echo to restart"
sleep 15
if ! PORT="$(wait_for_port "$APP_PID" 20)"; then
  if find_port "$BOOTLOADER_PID" >/dev/null; then
    warn "The T-Echo stopped in its bootloader. Press reset once and it will start the new firmware."
    read -r -p "Press Enter once you've pressed reset... " _
    PORT="$(wait_for_port "$APP_PID" 30)" || die "Still no T-Echo. Set display settings later with: rnodeconf <port> -D $INTENSITY -t $TIMEOUT"
    sleep 4
  else
    die "The T-Echo didn't come back. Set display settings later with: rnodeconf <port> -D $INTENSITY -t $TIMEOUT"
  fi
fi

info "Restoring display settings (intensity $INTENSITY, timeout ${TIMEOUT}s)"
# Runs one rnodeconf setting, retrying while the RNode doesn't respond
rnode_setting() {
  local out
  for ((try = 1; try <= RETRIES; try++)); do
    out="$(rnodeconf "$PORT" "$@" 2>&1)"
    if ! grep -q 'did not respond' <<<"$out"; then
      grep -E 'Setting|Disabling' <<<"$out" || true
      return 0
    fi
    sleep 3
  done
  warn "The RNode didn't respond to: rnodeconf $PORT $*. Run it again by hand."
}
rnode_setting -D "$INTENSITY"
sleep 2
rnode_setting -t "$TIMEOUT"

info "Done. The T-Echo is running the new firmware on $PORT."
