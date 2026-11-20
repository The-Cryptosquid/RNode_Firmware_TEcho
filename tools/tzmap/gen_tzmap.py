#!/usr/bin/env python3
"""Generate TimeZoneMap.h for the T-Echo RNode firmware patch.

Turns timezone-boundary-builder's "timezones-now" boundaries (time zones merged
where they currently keep identical time) and the system's IANA tz rules into a
compact world map the firmware uses to find the local time zone from a GPS fix.

Usage, from the repository root (needs rasterio and numpy, e.g. through uv).
Use the IANA tz release that the boundary release was built with (see its
release notes), compiled with zic, so that zone groups and rules match:

  mkdir -p /tmp/tz && cd /tmp/tz
  gh release download 2026f -R evansiroky/timezone-boundary-builder -p timezones-now.geojson.zip
  unzip timezones-now.geojson.zip
  curl -LO https://data.iana.org/time-zones/releases/tzdata2026f.tar.gz
  mkdir tzdata && tar xzf tzdata2026f.tar.gz -C tzdata
  (cd tzdata && zic -d ../zoneinfo africa antarctica asia australasia europe \
       northamerica southamerica etcetera backward && cp version ../zoneinfo/+VERSION)
  cd -
  uv run --no-project --with rasterio --with numpy python tools/tzmap/gen_tzmap.py \
     /tmp/tz/combined-now.json TimeZoneMap.h --release 2026f --zoneinfo /tmp/tz/zoneinfo

Takes about two minutes. --expected FILE also writes the zone of every map
cell, for testing the firmware's lookup code against.

Map format
  The world is two 180x180 degree squares (west, east), each a quadtree of depth
  DEPTH (leaf cells 180/2^DEPTH degrees, ~4.9 km at DEPTH 12). The trees are cut
  into regions at depth REGION_DEPTH (a 2^R x 2^(R+1) grid of 5.625 degree squares).
  Each region has a 3-byte offset into tzmap_data, where its record is:
    npal, pal[npal]   the zones that occur in the region (zone indexes)
    bits              only if npal > 1: the region's subtree in preorder, MSB first.
                      Each node above full depth starts with a flag bit (1 = split
                      into 4 children: NW, NE, SW, SE). A leaf then holds a palette
                      index of ceil(log2(npal)) bits. Nodes at full depth have no flag.
  Identical records are shared. Zone index TZMAP_NONE means open sea: the firmware
  uses the nautical offset round(longitude/15) there.

  Sea cells (outside every zone, which already include 12 nm territorial waters)
  are merged into the neighbouring zone within quadtree nodes up to MERGE_DEG
  across, so the sea within roughly that distance of a coast keeps the coast's time.
"""
import argparse, datetime, json, math, os, re, sys
import numpy as np
from rasterio.features import rasterize
from rasterio.transform import from_bounds

DEPTH = 12
REGION_DEPTH = 5
MERGE_DEG = 0.36   # largest node that may absorb sea cells (0.35 deg = depth 9)
SPLIT = 0xFFFF

ap = argparse.ArgumentParser()
ap.add_argument("geojson")
ap.add_argument("out")
ap.add_argument("--release", required=True, help="timezone-boundary-builder release tag, for the header")
ap.add_argument("--zoneinfo", default="/usr/share/zoneinfo")
ap.add_argument("--expected", help="also write the expected zone of every full-depth cell (uint8) here, for testing")
args = ap.parse_args()

feats = json.load(open(args.geojson))["features"]
zones = sorted(f["properties"]["tzid"] for f in feats)
assert len(zones) == len(set(zones)) and len(zones) < 255
zid = {z: i for i, z in enumerate(zones)}
NONE = len(zones)

# --- Rules -------------------------------------------------------------------

def tzdata_version():
    for name in ("tzdata.zi", "+VERSION"):
        p = os.path.join(args.zoneinfo, name)
        if os.path.exists(p):
            line = open(p).readline().strip()
            return line.split()[-1]
    return "unknown"

def posix_footer(name):
    b = open(os.path.join(args.zoneinfo, name), "rb").read()
    assert b[:4] == b"TZif", name
    return b.rstrip(b"\n").rsplit(b"\n", 1)[1].decode()

def parse_offset(s):
    m = re.fullmatch(r"([+-]?)(\d+)(?::(\d+))?(?::(\d+))?", s)
    assert m, s
    v = int(m[2]) * 60 + int(m[3] or 0)
    return -v if m[1] == "-" else v

NAME = r"(?:<[^>]+>|[A-Za-z]+)"
OFF = r"[+-]?\d+(?::\d+){0,2}"
def parse_rule(s):
    m = re.fullmatch(r"M(\d+)\.(\d)\.(\d)(?:/(" + OFF + "))?", s)
    assert m, f"unsupported rule {s}"
    return int(m[1]), int(m[2]), int(m[3]), parse_offset(m[4]) if m[4] else 120

def parse_posix(tz):
    """Returns (std_min, save_min, start rule, end rule) with offsets east of UTC positive."""
    m = re.fullmatch(f"({NAME})({OFF})(?:({NAME})({OFF})?,([^,]+),([^,]+))?", tz)
    assert m, f"unsupported TZ string {tz}"
    std = -parse_offset(m[2])          # POSIX offsets are west-positive
    if not m[3]:
        return std, 0, (0, 0, 0, 0), (0, 0, 0, 0)
    dst = -parse_offset(m[4]) if m[4] else std + 60
    return std, dst - std, parse_rule(m[5]), parse_rule(m[6])

rules = []
for z in zones:
    tz = posix_footer(z)
    rules.append((z, tz, parse_posix(tz)))

# The yearly rule (the TZif footer) only describes the far future. Where the
# full tz data differs from it between EXC_START and EXC_END (scheduled one-off
# changes, Ramadan pauses), store exceptions: [start, end) in UTC minutes since
# 1970, with the offset to use instead.
from zoneinfo import ZoneInfo
EXC_START = datetime.datetime(datetime.date.today().year, 1, 1, tzinfo=datetime.timezone.utc)
EXC_END = datetime.datetime(2051, 1, 1, tzinfo=datetime.timezone.utc)
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)

def days_from_civil(y, m, d): return (datetime.date(y, m, d) - datetime.date(1970, 1, 1)).days

def rule_day(y, month, week, wday):
    if week >= 5:
        last = days_from_civil(y + (month == 12), 1 if month == 12 else month + 1, 1) - 1
        wd = (last + 4) % 7
        return last - ((wd - wday + 7) % 7)
    first = days_from_civil(y, month, 1)
    wd = (first + 4) % 7
    return first + ((wday - wd + 7) % 7) + 7 * (week - 1)

def rule_offset(rule, utc_min):
    # Mirrors tz_offset_min() in TimeZone.h, without exceptions
    std, save, s, e = rule
    if save == 0: return std
    y = (EPOCH + datetime.timedelta(minutes=utc_min + std)).year
    start = rule_day(y, s[0], s[1], s[2]) * 1440 + s[3] - std
    end = rule_day(y, e[0], e[1], e[2]) * 1440 + e[3] - (std + save)
    dst = (start <= utc_min < end) if start < end else (utc_min >= start or utc_min < end)
    return std + (save if dst else 0)

def true_offset(zi, utc_min):
    return int((EPOCH + datetime.timedelta(minutes=utc_min)).astimezone(zi).utcoffset().total_seconds() // 60)

exceptions = []
for i, (z, tz, rule) in enumerate(rules):
    zi = ZoneInfo.from_file(open(os.path.join(args.zoneinfo, z), "rb"), key=z)
    t0 = int((EXC_START - EPOCH).total_seconds() // 60); t1 = int((EXC_END - EPOCH).total_seconds() // 60)
    bad = lambda m: rule_offset(rule, m) != true_offset(zi, m)
    def edge(lo, hi):   # first minute in (lo, hi] where bad() differs from bad(lo)
        b = bad(lo)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if bad(mid) == b: lo = mid
            else: hi = mid
        return hi
    m = t0; cur = None
    if bad(m): cur = m
    while m < t1:
        nxt = min(m + 60, t1)
        if bad(nxt) != bad(m) or (cur is not None and true_offset(zi, nxt) != true_offset(zi, m)):
            ed = edge(m, nxt)
            if cur is not None:
                exceptions.append((i, cur, ed, true_offset(zi, cur)))
                cur = None
            if bad(ed): cur = ed
        m = nxt
    if cur is not None: exceptions.append((i, cur, t1, true_offset(zi, cur)))

# --- Map ---------------------------------------------------------------------

n = 2 ** DEPTH
r = rasterize(((f["geometry"], zid[f["properties"]["tzid"]]) for f in feats), out_shape=(n, 2 * n),
              transform=from_bounds(-180, -90, 180, 90, 2 * n, n), fill=NONE, dtype="uint16")

levels = [r]
lv = r
for dep in range(DEPTH, 0, -1):
    node_deg = 180 / 2 ** (dep - 1)
    ch = np.stack([lv[0::2, 0::2], lv[0::2, 1::2], lv[1::2, 0::2], lv[1::2, 1::2]])
    anysplit = (ch == SPLIT).any(axis=0)
    out = np.where((ch == ch[0]).all(axis=0) & ~anysplit, ch[0], SPLIT).astype(np.uint16)
    if node_deg <= MERGE_DEG:
        mn = np.where(ch == NONE, 0xFFFE, ch).min(axis=0)
        one = (mn != 0xFFFE) & ~anysplit & (np.where(ch == NONE, mn, ch) == mn).all(axis=0)
        out = np.where(one, mn, out).astype(np.uint16)
    levels.append(out)
    lv = out
levels = levels[::-1]   # levels[k] has shape (2^k, 2^(k+1))

class Bits:
    def __init__(self): self.out = bytearray(); self.acc = 0; self.n = 0
    def put(self, v, w):
        for i in range(w - 1, -1, -1):
            self.acc = (self.acc << 1) | ((v >> i) & 1); self.n += 1
            if self.n == 8: self.out.append(self.acc); self.acc = 0; self.n = 0
    def done(self):
        if self.n: self.out.append(self.acc << (8 - self.n))
        return bytes(self.out)

def leaves_of(k, row, col, acc):
    v = levels[k][row, col]
    if v != SPLIT: acc.add(int(v)); return
    for dr in (0, 1):
        for dc in (0, 1): leaves_of(k + 1, 2 * row + dr, 2 * col + dc, acc)

def encode(k, row, col, bits, pal, w):
    v = levels[k][row, col]
    if k < DEPTH: bits.put(1 if v == SPLIT else 0, 1)
    if v != SPLIT: bits.put(pal[int(v)], w); return
    for dr in (0, 1):
        for dc in (0, 1): encode(k + 1, 2 * row + dr, 2 * col + dc, bits, pal, w)

def region_value(k, row, col):
    # Value of the region's node, looking up through ancestors that are leaves above it
    for up in range(0, k + 1):
        v = levels[k - up][row >> up, col >> up]
        if v != SPLIT: return int(v)
    return SPLIT

R = REGION_DEPTH
records = {}
data = bytearray()
offsets = []
for row in range(2 ** R):
    for col in range(2 ** (R + 1)):
        v = region_value(R, row, col)
        if v != SPLIT:
            rec = bytes([1, v])
        else:
            s = set(); leaves_of(R, row, col, s)
            palette = sorted(s)
            w = max(1, math.ceil(math.log2(len(palette)))) if len(palette) > 1 else 0
            assert len(palette) > 1
            bits = Bits(); encode(R, row, col, bits, {z: i for i, z in enumerate(palette)}, w)
            rec = bytes([len(palette)] + palette) + bits.done()
        if rec not in records:
            records[rec] = len(data); data += rec
        offsets.append(records[rec])
assert len(data) < 2 ** 24

if args.expected:
    # Leaf answers expanded to full depth: what the firmware must return for each cell
    ans = levels[0]
    for k in range(1, DEPTH + 1):
        up = np.repeat(np.repeat(ans, 2, 0), 2, 1)
        ans = np.where(up != SPLIT, up, levels[k])
    assert not (ans == SPLIT).any()
    ans.astype(np.uint8).tofile(args.expected)

# --- Output ------------------------------------------------------------------

def carr(b, per=24):
    lines = []
    for i in range(0, len(b), per):
        lines.append("  " + ",".join(f"0x{x:02x}" for x in b[i:i + per]) + ",")
    return "\n".join(lines)

off_bytes = bytearray()
for o in offsets: off_bytes += bytes([o & 0xFF, (o >> 8) & 0xFF, (o >> 16) & 0xFF])

total = len(off_bytes) + len(data) + len(rules) * 14 + len(exceptions) * 12
with open(args.out, "w") as f:
    f.write(f"""// Generated by tools/tzmap/gen_tzmap.py on {datetime.date.today()}. Do not edit.
//
// World time zone map and rules for finding local time from a GPS position.
// Boundaries: timezone-boundary-builder {args.release}, "timezones-now" (zones merged
// where they currently keep identical time), (c) OpenStreetMap contributors,
// https://github.com/evansiroky/timezone-boundary-builder, available under the
// Open Database License (ODbL) 1.0, https://opendatacommons.org/licenses/odbl/
// Rules: IANA time zone database {tzdata_version()} (public domain).
//
// Leaf cells are 180/2^{DEPTH} degrees (~{180 / n * 111.32:.1f} km). The sea within about
// {MERGE_DEG * 111:.0f} km of a coast takes the coast's zone; elsewhere at sea the zone is
// TZMAP_NONE. Format: see gen_tzmap.py. {len(zones)} zones, {total} bytes in all.

#ifndef TIMEZONEMAP_H
#define TIMEZONEMAP_H

#include <stdint.h>

#define TZMAP_DEPTH {DEPTH}
#define TZMAP_REGION_DEPTH {R}
#define TZMAP_ZONES {len(zones)}
#define TZMAP_NONE {NONE}

// Offsets from UTC in minutes, east positive. When save_min is non-zero,
// summer time runs from the start rule to the end rule: month (1-12), week
// (1-4, or 5 = last), weekday (0 = Sunday), and time of day in minutes,
// local standard time for the start and local summer time for the end.
struct tz_rule {{
  int16_t std_min;
  int16_t save_min;
  uint8_t start_month, start_week, start_wday; int16_t start_time;
  uint8_t end_month, end_week, end_wday; int16_t end_time;
}};

static const tz_rule tz_rules[TZMAP_ZONES] = {{
""")
    for z, tz, (std, save, s, e) in rules:
        f.write(f"  {{{std:5d}, {save:3d}, {s[0]:2d}, {s[1]}, {s[2]}, {s[3]:5d}, {e[0]:2d}, {e[1]}, {e[2]}, {e[3]:5d}}}, // {z}: {tz}\n")
    exc_lines = "\n".join(
        f"  {{{i:2d}, {s}, {e}, {o}}}, // {zones[i]} {(EPOCH + datetime.timedelta(minutes=s)):%Y-%m-%d %H:%M} to "
        f"{(EPOCH + datetime.timedelta(minutes=e)):%Y-%m-%d %H:%M} UTC" for i, s, e, o in exceptions)
    f.write(f"""}};

// Periods where a zone's time differs from its yearly rule: zone index, start
// and end (exclusive) in UTC minutes since 1970, and the offset in minutes
struct tz_exception {{ uint8_t zone; int32_t start, end; int16_t offset_min; }};
#define TZ_EXCEPTIONS {len(exceptions)}
static const tz_exception tz_exceptions[TZ_EXCEPTIONS + 1] = {{
{exc_lines}
  {{255, 0, 0, 0}} // end marker
}};

// 3-byte little-endian offsets into tzmap_data, one per region, row by row
// from the north-west ({2 ** R} rows of {2 ** (R + 1)})
static const uint8_t tzmap_offsets[{len(off_bytes)}] = {{
{carr(off_bytes)}
}};

static const uint8_t tzmap_data[{len(data)}] = {{
{carr(data)}
}};

#endif
""")

print(f"{len(zones)} zones, tzdata {tzdata_version()}: offsets {len(off_bytes)} B, data {len(data)} B, "
      f"rules {len(rules) * 14} B, {len(exceptions)} exceptions, total {total / 1024:.1f} KB ({len(records)} distinct region records)")
