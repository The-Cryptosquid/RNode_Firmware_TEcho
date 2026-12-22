<p align="center">
  <img src=".github/social-preview.png" alt="RNode for T-Echo" width="100%">
</p>

# RNode Firmware for the LilyGO T-Echo (unofficial)

A modified version of [RNode Firmware](https://github.com/markqvist/RNode_Firmware)
1.86 by Mark Qvist for the **LilyGO T-Echo**. It makes the T-Echo work as a
standalone GPS and status display while it runs as an RNode for
[Reticulum](https://reticulum.network): full-screen layout, UTM position,
local time found from the GPS position, and a touch button for the backlight
and GPS.

> [!NOTE]
> This is **not** the official RNode firmware and isn't supported by the RNode
> authors. Please don't report problems with it upstream. The changes were
> developed with the help of an AI coding assistant (Claude) and tested on a
> T-Echo. The original README is in [README.upstream.md](README.upstream.md).

Only the T-Echo build (`BOARD_TECHO`) is changed. Other boards build exactly as
upstream.

## Features

```
+------------------------------------+
| GPS FIX                   ALT 123M |
| HDOP 1.2                     9 SAT |   GPS strip, double-size text
| 05:50 UTC+1                 20 NOV |
+------------------------------------+
| 30T            500123 E            |   UTM position
|               4649321 N            |
+-----------------+-+----------------+
|  status panel   | |  RNode panel   |   both at 1.5x
|  battery/signal | |  airtime,      |
|  waterfall      | |  channel load  |
+-----------------+-+----------------+
```

- **Full screen:** uses the whole 200x200 e-paper panel instead of the stock
  layout, which fills about a fifth of it.
- **GPS:** reads the built-in L76K and shows fix status, altitude, HDOP,
  satellites and the position in UTM (WGS84). The last position stays on screen,
  marked OLD, if the fix is lost. Outside UTM's range (the poles), latitude and
  longitude are shown instead.
- **Local time:** the time zone is found from the GPS position in a built-in
  world map (borders accurate to about 5 km), with summer time and scheduled
  changes up to 2050. The clock is labelled with its offset from UTC
  (`UTC+1`, `+5:45`). At sea it uses the nautical offset, longitude / 15.
  Until there's a position, the clock shows UTC.
- **Touch button** (the capacitive button):
  - Hold to light the backlight, dimmed for night use.
  - Hold for 3 seconds to switch the GPS on or off to save battery. The
    backlight goes dark to confirm. The choice is remembered across restarts.
    When off, the screen shows GPS OFF and, once the module has gone quiet,
    ASLEEP.
- **Sharp e-paper:** a black-then-white cleaning cycle at startup removes the
  ghost of the previous image, and a full refresh every minute keeps the
  contrast high between the fast partial refreshes.

## Installing

The T-Echo must first be set up as an RNode with the official firmware. That
provisions the device and its radio settings:

```sh
pip install rns            # provides rnodeconf
rnodeconf --autoinstall    # choose the LilyGO T-Echo
```

### From a release (no building)

Download `rnode_firmware_techo_<version>.zip` from the
[releases](../../releases) page, plug in the T-Echo, and flash it with
`adafruit-nrfutil` (`pip install adafruit-nrfutil`). Replace `/dev/ttyACM0` with
your T-Echo's port (`COM3` or similar on Windows, `/dev/cu.usbmodem...` on macOS):

```sh
adafruit-nrfutil dfu serial --package rnode_firmware_techo_<version>.zip -p /dev/ttyACM0 -b 115200 -t 1200
```

Wait about 15 seconds for it to restart, then register the new firmware with
the RNode. Without this step the RNode reports the firmware as corrupt:

```sh
rnodeconf /dev/ttyACM0 -L                          # shows "The actual firmware hash is: ..."
rnodeconf /dev/ttyACM0 --firmware-hash <that hash>
```

Wait another 15 seconds, then set the display: backlight off and no screen
timeout. If rnodeconf says "RNode did not respond", wait a few seconds and run
it again:

```sh
rnodeconf /dev/ttyACM0 -D 0
rnodeconf /dev/ttyACM0 -t 0
```

### Building it yourself

You need
[arduino-cli](https://arduino.github.io/arduino-cli/) with the Adafruit nRF52
core and the libraries from the Makefile's `prep-nrf` target, plus
`adafruit-nrfutil` and `rnodeconf`:

```sh
make prep-nrf                    # once: board package and libraries
arduino-cli lib install TinyGPSPlus Crypto
tools/techo-flash.sh             # build, flash, register the firmware hash
```

`tools/techo-flash.sh` finds the T-Echo on USB, flashes it, registers the new
firmware hash with the RNode (custom firmware has to be registered, or the
RNode reports it as corrupt), and sets the display settings. See
`tools/techo-flash.sh --help` for options, including `--build-only`.

Things to know:

- **Disconnect any phone** (for example Sideband) from the T-Echo first. While
  one is connected over Bluetooth, the RNode ignores USB and rnodeconf reports
  "RNode did not respond".
- **Don't set a display timeout.** On the T-Echo, `rnodeconf -t N` wipes the
  e-paper to white after N seconds. The script sets `-t 0` (never) and the
  backlight to off (`-D 0`) by default.
- **Back to stock** at any time: `rnodeconf --autoinstall`.

## Settings

Edit these in `Display.h` and rebuild:

| Setting | Default | What it does |
|---|---|---|
| `TECHO_GPS` | 1 | 0 removes the GPS features and keeps the GPS module from drawing power |
| `DISP_AREA_SIZE`, `STAT_AREA_SIZE` | 96, 96 | On-screen size in pixels of the RNode and status panels |
| `TOUCH_BL_INTENSITY` | 16 | Backlight level (0-255) while the touch button is held |
| `TOUCH_GPS_HOLD_MS` | 3000 | How long to hold the touch button to switch the GPS on or off |
| `REFRESH_PERIOD` | 60000 | Milliseconds between full e-paper refreshes |

## Time zone data

The map and rules are in `TimeZoneMap.h`, generated by
`tools/tzmap/gen_tzmap.py` from
[timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder)
2026f and the [IANA time zone database](https://www.iana.org/time-zones) 2026f.
When time zone rules change, regenerate it (instructions at the top of the
script) and rebuild. The map uses about 56 KB of flash.

Known limits: near a border (within about 5 km) the neighbouring zone may be
shown, and the sea within about 40 km of a coast keeps the coast's time.

## Licence

GPL-3.0, like the upstream firmware: see [LICENSE](LICENSE).

The time zone boundaries are derived from timezone-boundary-builder,
© OpenStreetMap contributors, available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/).
The IANA time zone database is in the public domain.

RNode and the RNode firmware are by Mark Qvist and contributors.
