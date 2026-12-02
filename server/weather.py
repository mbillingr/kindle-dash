#!/usr/bin/env python3
"""Weather slide for kindle-dash, powered by GeoSphere Austria's open data API.

Fetches the hourly NWP grid forecast (nwp-v2-1h-1km) for a point and renders
a 600x800 grayscale PNG whose content is designed portrait; the caller serves
it rotated 90 degrees clockwise as an 800x600 image for the e-ink panel.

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

# Portrait canvas; served rotated 90 degrees CW as 800x600.
WIDTH, HEIGHT = 600, 800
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


def _text(draw, xy, s, font, fill=0, anchor=None):
    draw.text(xy, s, font=font, fill=fill, anchor=anchor)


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


def render_forecast(fc):
    """Render a Forecast to a rotated 800x600 grayscale PNG (bytes)."""
    img = Image.new("L", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)

    f_huge = _font(130, bold=True)
    f_big = _font(56, bold=True)
    f_med = _font(40)
    f_small = _font(28)
    f_tiny = _font(22)

    margin = 30
    cur = fc.current()

    # ---- header: place (left) and local date (right)
    now_local = datetime.now(LOCAL_TZ)
    _text(draw, (margin, 18), fc.place, f_big, anchor="la")
    _text(
        draw,
        (WIDTH - margin, 26),
        now_local.strftime("%a, %d.%m. %H:%M"),
        f_small,
        anchor="ra",
    )
    draw.line([(margin, 95), (WIDTH - margin, 95)], fill=LINE, width=3)

    # ---- current conditions
    y = 185
    if cur:
        _text(
            draw,
            (margin, y),
            f"{cur['temp']:.0f}°" if cur["temp"] is not None else "--°",
            f_huge,
            anchor="lm",
        )
        icon_r = 85
        _draw_symbol_icon(draw, WIDTH - margin - icon_r, y, icon_r, cur["sy"])
        _text(draw, (margin, 270), symbol_label(cur["sy"]), f_med, anchor="lm")
        details = []
        if cur["tcc"] is not None:
            details.append(f"Bewölkung {cur['tcc']:.0f} %")
        if cur["wind"] is not None:
            line = f"Wind {cur['wind']:.0f} km/h"
            if cur["gust"] is not None and cur["gust"] > cur["wind"] + 5:
                line += f", Böen {cur['gust']:.0f}"
            details.append(line)
        _text(draw, (margin, 320), "  ·  ".join(details), f_small, anchor="lm")

    # ---- hourly graph (next 24 h): precipitation bars + temperature line
    y = 375
    _text(draw, (margin, y), "Nächste 24 Stunden", f_med, anchor="la")
    _text(
        draw,
        (WIDTH - margin, y + 14),
        "mm/h · °C",
        f_tiny,
        anchor="ra",
    )
    graph_top = 440
    graph_h = 170
    graph_bottom = graph_top + graph_h
    draw.line(
        [(margin, graph_bottom), (WIDTH - margin, graph_bottom)],
        fill=LINE, width=2,
    )

    hours = fc.hourly_window(24)
    if hours:
        temps = [h["temp"] for h in hours if h["temp"] is not None]
        tmin, tmax = min(temps), max(temps)
        span = max(tmax - tmin, 4.0)
        pad = (span - (tmax - tmin)) / 2 + 2
        lo, hi = tmin - pad, tmax + pad

        slot_w = (WIDTH - 2 * margin) / len(hours)
        max_tp = max(0.2, max(h["tp"] for h in hours))
        for i, h in enumerate(hours):
            x0 = margin + i * slot_w
            bar_h = graph_h * 0.45 * (h["tp"] / max_tp)
            if bar_h > 0.5:
                draw.rectangle(
                    [x0 + slot_w * 0.15, graph_bottom - bar_h,
                     x0 + slot_w * 0.85, graph_bottom],
                    fill=LIGHT_GREY,
                )

        def tx(i):
            return margin + i * slot_w + slot_w / 2

        def ty(t):
            return graph_bottom - (t - lo) / (hi - lo) * graph_h

        pts = [
            (tx(i), ty(h["temp"]))
            for i, h in enumerate(hours)
            if h["temp"] is not None
        ]
        if len(pts) >= 2:
            draw.line(pts, fill=0, width=4, joint="curve")
        for i in (0, len(hours) // 2, len(hours) - 1):
            if hours[i]["temp"] is not None:
                _text(
                    draw, (tx(i), ty(hours[i]["temp"]) - 8),
                    f"{hours[i]['temp']:.0f}°", f_small, anchor="ms",
                )
            if i > 0 or True:
                _text(
                    draw, (tx(i), graph_bottom + 8),
                    hours[i]["time"].strftime("%H"), f_small, anchor="ma",
                )

    # ---- daily rows
    y = 660
    draw.line([(margin, y - 14), (WIDTH - margin, y - 14)], fill=LINE, width=3)
    rows = fc.days()[:3]
    row_h = (HEIGHT - y - 40) / max(len(rows), 1)
    day_names = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    for i, day in enumerate(rows):
        ry = y + i * row_h
        _text(
            draw, (margin, ry + row_h / 2),
            day_names[day["date"].weekday()], f_med, anchor="lm",
        )
        _draw_symbol_icon(draw, margin + 140, ry + row_h / 2, row_h * 0.42, day["symbol"])
        _text(
            draw, (margin + 220, ry + row_h / 2),
            f"{day['tmax']:.0f}° / {day['tmin']:.0f}°",
            f_med, anchor="lm",
        )
        if day["precip"] >= 0.1:
            _text(
                draw, (WIDTH - margin - 110, ry + row_h / 2),
                f"{day['precip']:.1f} mm", f_small, anchor="lm", fill=GREY,
            )
        _text(
            draw, (WIDTH - margin, ry + row_h / 2),
            symbol_label(day["worst_symbol"]), f_tiny, anchor="rm", fill=GREY,
        )

    # ---- footer
    age = (datetime.now(timezone.utc) - fc.fetched_at).total_seconds() / 60
    stamp = fc.fetched_at.astimezone(LOCAL_TZ).strftime("%H:%M")
    _text(
        draw, (margin, HEIGHT - 20),
        f"GeoSphere Austria · Daten {stamp}" + (f" (+{age:.0f} min)" if age >= 1 else ""),
        f_tiny, anchor="lm", fill=LIGHT_GREY,
    )

    # Rotate 90 degrees clockwise: portrait content -> 800x600 landscape panel.
    return img.transpose(Image.Transpose.ROTATE_270)
