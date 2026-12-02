#!/usr/bin/env python3
"""Weather slide for kindle-dash, powered by GeoSphere Austria's open data API.

Fetches the hourly NWP grid forecast (nwp-v2-1h-1km) for a point and renders
a 600x800 grayscale PNG (the Kindle Touch's native eips format) whose content
is a landscape slide (800x600) rotated 90 degrees clockwise: readable when the
Kindle is held landscape.

API docs: https://dataset.api.hub.geosphere.at/v1/docs/
Weather symbol codes: https://github.com/Geosphere-Austria/dataset-api-docs/issues/30
"""

import json
import math
import urllib.request
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFont

API_URL = (
    "https://dataset.api.hub.geosphere.at/v1/grid/forecast/nwp-v2-1h-1km"
    "?parameters=2t,10u,10v,10fg,tp,tcc,sy"
    "&bbox={lat_lo},{lon_lo},{lat_hi},{lon_hi}&output_format=geojson"
)
USER_AGENT = "kindle-dash/0.2 (private e-ink dashboard)"
TIMEOUT_S = 30

# Landscape design canvas, rotated 90 degrees CW into the 600x800 file.
WIDTH, HEIGHT = 800, 600
BG = 255  # white, e-ink grayscale

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Europe/Vienna")
except Exception:  # pragma: no cover - only hit on systems without tzdata
    LOCAL_TZ = timezone.utc

# GeoSphere Austria weather symbol codes -> short German label.
SYMBOLS = {
    1: "wolkenlos",
    2: "heiter",
    3: "wolkig",
    4: "stark bewölkt",
    5: "bedeckt",
    6: "Bodennebel",
    7: "Hochnebel",
    8: "leichter Regen",
    9: "Regen",
    10: "starker Regen",
    11: "Schneeregen",
    12: "Schneeregen",
    13: "Schneeregen",
    14: "leichter Schneefall",
    15: "Schneefall",
    16: "starker Schneefall",
    17: "Regenschauer",
    18: "Regenschauer",
    19: "starke Schauer",
    20: "Schneeregenschauer",
    21: "Schneeregenschauer",
    22: "Schneeregenschauer",
    23: "Schneeschauer",
    24: "Schneeschauer",
    25: "starke Schneeschauer",
    26: "Gewitter",
    27: "Gewitter",
    28: "schweres Gewitter",
    29: "Gewitter/Schneeregen",
    30: "schweres Gwt./Schneeregen",
    31: "Gewitter/Schneefall",
    32: "schweres Gwt./Schneefall",
}


def symbol_label(code):
    if code is None:
        return "?"
    return SYMBOLS.get(int(code), f"Symbol {int(code)}")


def _font(size, bold=False):
    """Load a truetype font, falling back to Pillow's default bitmap font."""
    names = ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold else ["DejaVuSans.ttf"]
    paths = [f"/usr/share/fonts/truetype/{n}" for n in names]
    paths += [f"/usr/share/fonts/TTF/{n}" for n in names]
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def fetch_forecast(lat, lon):
    """Fetch the hourly forecast for a point; returns (timestamps, series).

    timestamps: list of aware UTC datetimes.
    series: dict of parameter name -> list of floats-or-None, aligned with
    timestamps. Parameters: 2t (°C), tp (mm/h), tcc (%), sy (code),
    10u/10v/10fg (m/s).
    """
    url = API_URL.format(
        lat_lo=lat - 0.005,
        lon_lo=lon - 0.005,
        lat_hi=lat + 0.005,
        lon_hi=lon + 0.005,
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        doc = json.load(resp)

    timestamps = [
        datetime.fromisoformat(stamp) for stamp in doc["timestamps"]
    ]
    params = doc["features"][0]["properties"]["parameters"]
    series = {
        name: entry.get("data") for name, entry in params.items()
    }
    return timestamps, series


def wind_speed_and_dir(u, v):
    """Return (speed in km/h, direction the wind comes FROM in degrees)."""
    speed = math.hypot(u, v) * 3.6
    # u eastward, v northward; direction FROM = atan2(-u, -v)
    deg = (math.degrees(math.atan2(-u, -v)) + 360.0) % 360.0
    return speed, deg


class Forecast:
    """Aggregated, render-ready forecast data."""

    def __init__(self, place, fetched_at, timestamps, series):
        self.place = place
        self.fetched_at = fetched_at
        self.hours = []  # (local_dt, temp, tp, tcc, sy, wind_kmh, gust_kmh, wind_dir)
        for i, ts in enumerate(timestamps):
            temp = series.get("2t", [])[i] if i < len(series.get("2t", [])) else None
            tp = series.get("tp", [])[i] if i < len(series.get("tp", [])) else None
            tcc = series.get("tcc", [])[i] if i < len(series.get("tcc", [])) else None
            sy = series.get("sy", [])[i] if i < len(series.get("sy", [])) else None
            u = series.get("10u", [])[i] if i < len(series.get("10u", [])) else None
            v = series.get("10v", [])[i] if i < len(series.get("10v", [])) else None
            fg = series.get("10fg", [])[i] if i < len(series.get("10fg", [])) else None
            wind = wind_dir = gust = None
            if u is not None and v is not None:
                wind, wind_dir = wind_speed_and_dir(u, v)
            if fg is not None:
                gust = fg * 3.6
            self.hours.append(
                {
                    "time": ts.astimezone(LOCAL_TZ),
                    "temp": temp,
                    "tp": tp or 0.0,
                    "tcc": tcc,
                    "sy": int(sy) if sy is not None else None,
                    "wind": wind,
                    "gust": gust,
                    "wind_dir": wind_dir,
                }
            )

    @classmethod
    def fetch(cls, place, lat, lon):
        timestamps, series = fetch_forecast(lat, lon)
        return cls(place, datetime.now(timezone.utc), timestamps, series)

    def current(self):
        now = datetime.now(LOCAL_TZ)
        upcoming = [h for h in self.hours if h["time"] >= now - timedelta(minutes=30)]
        return upcoming[0] if upcoming else (self.hours[0] if self.hours else None)

    def hourly_window(self, count=24):
        now = datetime.now(LOCAL_TZ)
        upcoming = [h for h in self.hours if h["time"] >= now - timedelta(minutes=30)]
        return upcoming[:count]

    def days(self):
        """Group hours by local calendar date, in order.

        Returns list of dicts: date, tmin, tmax, precip (mm), symbol (most
        frequent code), symbol_at_max_precip.
        """
        groups = {}
        for h in self.hours:
            groups.setdefault(h["time"].date(), []).append(h)
        days = []
        for date in sorted(groups):
            hours = groups[date]
            temps = [h["temp"] for h in hours if h["temp"] is not None]
            codes = [h["sy"] for h in hours if h["sy"] is not None]
            if not temps:
                continue
            worst = max(hours, key=lambda h: h["tp"])
            days.append(
                {
                    "date": date,
                    "tmin": min(temps),
                    "tmax": max(temps),
                    "precip": sum(h["tp"] for h in hours),
                    "symbol": max(set(codes), key=codes.count) if codes else None,
                    "worst_symbol": worst["sy"],
                }
            )
        return days


# ---------------------------------------------------------------- rendering

GREY = 80
LIGHT_GREY = 150
LINE = 180

# Top-right rectangle reserved for the upcoming calendar slide (README
# roadmap 3); weather content stays left of / below it.
CALENDAR_W = 500
CALENDAR_H = 400


def _text(draw, xy, s, font, fill=0, anchor=None):
    draw.text(xy, s, font=font, fill=fill, anchor=anchor)


def _fitting_font(draw, s, size, max_w, bold=False):
    """Largest truetype font of at most `size` whose rendering of s fits max_w."""
    while size > 12:
        font = _font(size, bold=bold)
        if draw.textlength(s, font=font) <= max_w:
            return font
        size -= 4
    return _font(size, bold=bold)


def _wrap(draw, s, font, max_w, max_lines):
    """Greedy word wrap of s into at most max_lines lines."""
    lines, cur = [], ""
    for word in s.split():
        cand = f"{cur} {word}".strip()
        if cur and draw.textlength(cand, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def _draw_symbol_icon(draw, cx, cy, r, code):
    """Draw a simple line-art weather icon centred at (cx, cy), radius r."""
    code = int(code) if code is not None else 0
    w = max(2, r // 8)

    def sun(dx=0, dy=0, rad=None):
        rad = rad or r * 0.45
        draw.ellipse(
            [cx + dx - rad, cy + dy - rad, cx + dx + rad, cy + dy + rad],
            outline=GREY,
            width=w,
        )
        for ang in range(0, 360, 45):
            a = math.radians(ang)
            x1 = cx + dx + math.cos(a) * rad * 1.35
            y1 = cy + dy + math.sin(a) * rad * 1.35
            x2 = cx + dx + math.cos(a) * rad * 1.75
            y2 = cy + dy + math.sin(a) * rad * 1.75
            draw.line([x1, y1, x2, y2], fill=GREY, width=w)

    def cloud(dy=0, scale=1.0):
        rr = r * 0.38 * scale
        top = cy + dy - rr * 0.9
        draw.arc(
            [cx - rr * 2.1, top - rr, cx - rr * 0.1, top + rr],
            90, 270, fill=GREY, width=w,
        )
        draw.arc(
            [cx - rr * 1.3, top - rr * 2.1, cx + rr * 1.5, top + rr * 0.7],
            150, 380, fill=GREY, width=w,
        )
        draw.arc(
            [cx + rr * 0.1, top - rr, cx + rr * 2.1, top + rr],
            270, 90, fill=GREY, width=w,
        )
        draw.line(
            [cx - rr * 1.1, top + rr, cx + rr * 1.1, top + rr],
            fill=GREY, width=w,
        )

    def drops(dy=0, snow=False):
        rr = r * 0.38
        n = 3
        for i in range(n):
            x = cx + (i - 1) * rr * 0.9
            y0 = cy + dy + r * 0.25
            if snow:
                draw.line([x - rr * 0.35, y0, x + rr * 0.35, y0], fill=GREY, width=w)
                draw.line([x, y0 - rr * 0.35, x, y0 + rr * 0.35], fill=GREY, width=w)
                draw.line(
                    [x - rr * 0.25, y0 - rr * 0.25, x + rr * 0.25, y0 + rr * 0.25],
                    fill=GREY, width=w,
                )
                draw.line(
                    [x - rr * 0.25, y0 + rr * 0.25, x + rr * 0.25, y0 - rr * 0.25],
                    fill=GREY, width=w,
                )
            else:
                draw.line([x, y0, x - rr * 0.2, y0 + rr * 0.6], fill=GREY, width=w)

    def bolt():
        rr = r * 0.38
        pts = [
            (cx + rr * 0.3, cy + r * 0.2),
            (cx - rr * 0.3, cy + r * 0.55),
            (cx + rr * 0.05, cy + r * 0.55),
            (cx - rr * 0.25, cy + r * 0.95),
        ]
        draw.line(pts, fill=GREY, width=w, joint="curve")

    def fog(dy=0):
        rr = r * 0.8
        for k in (-1, 0, 1):
            draw.line(
                [cx - rr, cy + dy + k * rr * 0.35, cx + rr, cy + dy + k * rr * 0.35],
                fill=GREY, width=w,
            )

    if code <= 2:
        sun()
    elif code <= 5:
        cloud()
    elif code <= 7:
        fog()
    elif code <= 10:
        cloud()
        drops()
    elif code <= 13:
        cloud()
        drops()
        sun(0, r * -0.9, r * 0.3)
    elif code <= 16:
        cloud()
        drops(snow=True)
    elif code <= 19:
        cloud(-r * 0.15)
        drops(r * 0.15)
    elif code <= 22:
        cloud(-r * 0.15)
        drops(r * 0.15)
        drops(r * 0.15, snow=True)
    elif code <= 25:
        cloud(-r * 0.15)
        drops(r * 0.15, snow=True)
    elif code <= 32:
        cloud(-r * 0.2)
        bolt()


def _draw_battery_indicator(draw, x_right, y_center, level, charging):
    """Battery icon plus percentage, right-aligned at (x_right, y_center).

    `charging` is True/False/None (None = device did not report it): when
    True, a bolt is drawn over the fill.
    """
    level = max(0, min(100, int(level)))
    w_icon, h_icon, nub = 36, 20, 5
    x0 = x_right - w_icon - nub
    y0 = y_center - h_icon / 2
    draw.rectangle([x0, y0, x0 + w_icon, y0 + h_icon], outline=GREY, width=3)
    draw.rectangle(
        [x0 + w_icon, y0 + h_icon / 2 - 5, x0 + w_icon + nub, y0 + h_icon / 2 + 5],
        fill=GREY,
    )
    fill_w = (w_icon - 6) * level / 100
    if fill_w >= 1:
        draw.rectangle(
            [x0 + 3, y0 + 3, x0 + 3 + fill_w, y0 + h_icon - 3], fill=GREY
        )
    if charging:
        # bolt in background colour over the fill, grey when the battery is
        # too empty for the fill to show it
        cx, cy = x0 + w_icon / 2, y_center
        bolt = [
            (cx + 3, cy - 7), (cx - 4, cy + 1), (cx - 0.5, cy + 1),
            (cx - 3, cy + 7), (cx + 4, cy - 1), (cx + 0.5, cy - 1),
        ]
        draw.polygon(bolt, fill=BG if fill_w > 10 else GREY)
    _text(
        draw, (x0 - 8, y_center), f"{level}%", _font(26), anchor="rm",
    )


def render_forecast(fc, battery=None):
    """Render a Forecast as a 600x800 PNG (bytes): an 800x600 landscape
    slide rotated 90 degrees clockwise.

    battery: (level, charging) as reported by the Kindle, or None to omit
    the battery indicator.
    """
    img = Image.new("L", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)

    f_huge = _font(220, bold=True)
    f_tiny = _font(40)
    f_tick = _font(26)
    f_unit = _font(26)

    margin = 30
    right = WIDTH - margin
    calendar_left = WIDTH - CALENDAR_W
    calendar_bottom = CALENDAR_H
    cur = fc.current()

    # ---- top-left column: date, wind, big temp, icon + condition label
    now_local = datetime.now(LOCAL_TZ)
    date_s = now_local.strftime("%a, %d.%m. %H:%M")
    _text(
        draw, (margin, 4), date_s,
        _fitting_font(draw, date_s, 30, calendar_left - margin - 10),
        anchor="la",
    )
    if cur and cur["wind"] is not None:
        line = f"Wind {cur['wind']:.0f} km/h"
        if cur["gust"] is not None and cur["gust"] > cur["wind"] + 5:
            line += f", Böen {cur['gust']:.0f}"
        _text(
            draw, (margin, 56), line,
            _fitting_font(draw, line, 30, calendar_left - margin - 10),
            anchor="la",
        )
    if cur:
        temp_s = f"{cur['temp']:.0f}°" if cur["temp"] is not None else "--°"
        _text(
            draw, (margin, 195), temp_s,
            _fitting_font(draw, temp_s, 150, calendar_left - margin - 10, bold=True),
            anchor="lm",
        )
        # icon and condition text side by side to save vertical space
        _draw_symbol_icon(draw, 60, 330, 45, cur["sy"])
        label = symbol_label(cur["sy"])
        lx = 120
        lw = calendar_left - lx - 10
        size = 30
        while size > 12 and draw.textlength(label, font=_font(size)) > lw:
            size -= 2
        if size >= 26:
            _text(draw, (lx, 330), label, _font(size), anchor="lm")
        else:
            lines = _wrap(draw, label, _font(30), lw, 2)
            ys = (330,) if len(lines) == 1 else (312, 350)
            for line, ly in zip(lines, ys):
                _text(
                    draw, (lx, ly), line,
                    _fitting_font(draw, line, 30, lw),
                    anchor="lm",
                )

    # ---- hourly graph (next 24 h): full width down to the bottom edge,
    # gridded with hourly vertical lines; horizontal lines sit at integer
    # temperatures spaced so the cells are roughly square, and double as the
    # precipitation (mm/h) scale on the right.
    hours = fc.hourly_window(24)
    if hours:
        plot_l, plot_r = 110, 710  # axis tick labels live in the margins
        graph_top = 410
        graph_bottom = 560
        graph_h = graph_bottom - graph_top
        slot_w = (plot_r - plot_l) / len(hours)

        temps = [h["temp"] for h in hours if h["temp"] is not None]
        spacing = slot_w
        mm_step = None
        if temps:
            tmin, tmax = min(temps), max(temps)
            span = max(tmax - tmin, 4.0)
            pad = (span - (tmax - tmin)) / 2 + 2
            lo, hi = tmin - pad, tmax + pad
            px_per_deg = graph_h / (hi - lo)
            # integer-°C lines every k degrees ~= one hour wide: square cells
            k = max(1, round(slot_w / px_per_deg))
            spacing = k * px_per_deg

            def ty(t):
                return graph_bottom - (t - lo) / (hi - lo) * graph_h

            max_tp = max(0.2, max(h["tp"] for h in hours))
            mm_step = next(
                (s for s in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0)
                 if max_tp <= graph_h / spacing * s),
                10.0,
            )
            for i, h in enumerate(hours):
                x0 = plot_l + i * slot_w
                bar_h = min(graph_h, h["tp"] / mm_step * spacing)
                if bar_h > 0.5:
                    draw.rectangle(
                        [x0 + slot_w * 0.15, graph_bottom - bar_h,
                         x0 + slot_w * 0.85, graph_bottom],
                        fill=LIGHT_GREY,
                    )
            for v in range(math.ceil(lo), math.floor(hi) + 1, k):
                y = ty(v)
                if y > graph_bottom - 16:
                    continue  # too close to the axis to read as a grid line
                draw.line([(plot_l, y), (plot_r, y)], fill=LIGHT_GREY, width=1)
                _text(draw, (plot_l - 8, y), f"{v}°", f_tick, anchor="rm")
                if y >= graph_top + 32:  # keep clear of the mm/h tag
                    mm = (graph_bottom - y) / spacing * mm_step
                    mm_s = f"{mm:.1f}" if mm_step < 1 else f"{mm:.0f}"
                    _text(draw, (plot_r + 8, y), mm_s, f_tick, anchor="lm")

            pts = [
                (plot_l + i * slot_w + slot_w / 2, ty(h["temp"]))
                for i, h in enumerate(hours)
                if h["temp"] is not None
            ]
            if len(pts) >= 2:
                # Pillow's draw.line has no anti-aliasing; draw the polyline
                # on a 4x supersampled mask and downscale it, then blend the
                # resulting grey edge pixels towards black on the slide.
                ss = 4
                line_mask = Image.new("L", (WIDTH * ss, HEIGHT * ss), 0)
                ImageDraw.Draw(line_mask).line(
                    [(x * ss, y * ss) for x, y in pts],
                    fill=255, width=4 * ss, joint="curve",
                )
                mask = line_mask.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
                # paste in place: rebinding img would orphan `draw`, and all
                # later elements (grid, labels, calendar box) draw through it
                img.paste(0, mask=mask)

        for i in range(len(hours) + 1):
            x = plot_l + i * slot_w
            draw.line([(x, graph_top), (x, graph_bottom)], fill=LIGHT_GREY, width=1)
        draw.line([(margin, graph_bottom), (right, graph_bottom)], fill=LINE, width=2)
        _text(draw, (plot_r - 4, graph_top + 2), "mm/h", f_unit, anchor="rt", fill=GREY)

        def tx(i):
            return plot_l + i * slot_w + slot_w / 2

        for i in (0, len(hours) // 2, len(hours) - 1):
            _text(
                draw, (tx(i), graph_bottom + 4),
                hours[i]["time"].strftime("%H"), f_tiny, anchor="ma",
            )

    # ---- calendar square (top right): reserved for the calendar slide
    # (README roadmap 3), shown as a faint placeholder until then.
    draw.line([(calendar_left, 0), (calendar_left, calendar_bottom)],
              fill=LINE, width=3)
    draw.line([(calendar_left, calendar_bottom), (right, calendar_bottom)],
              fill=LINE, width=3)
    _text(
        draw,
        ((calendar_left + right) / 2, calendar_bottom / 2 - 5),
        "Kalender",
        f_tiny, anchor="mm", fill=LIGHT_GREY,
    )

    # ---- battery indicator (reported by the Kindle in the request); sits in
    # the top-right corner of the reserved calendar square — move it when the
    # calendar slide fills that area.
    if battery is not None:
        level, charging = battery
        _draw_battery_indicator(draw, right - 5, 22, level, charging)

    # Rotate 90 degrees clockwise: landscape slide -> 600x800 portrait file
    # (the Kindle Touch's native eips orientation).
    return img.transpose(Image.Transpose.ROTATE_270)
