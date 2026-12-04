#!/usr/bin/env python3
"""Weather forecast for kindle-dash, from GeoSphere Austria's open data API.

Fetches the hourly NWP grid forecast (nwp-v2-1h-1km) for a point and turns it
into render-ready hourly rows (see slide.py for the drawing).

API docs: https://dataset.api.hub.geosphere.at/v1/docs/
Weather symbol codes: https://github.com/Geosphere-Austria/dataset-api-docs/issues/30
"""

import json
import logging
import math
import time
import urllib.request
from datetime import datetime, timedelta, timezone

API_URL = (
    "https://dataset.api.hub.geosphere.at/v1/grid/forecast/nwp-v2-1h-1km"
    "?parameters=2t,10u,10v,10fg,tp,sy"
    "&bbox={lat_lo},{lon_lo},{lat_hi},{lon_hi}&output_format=geojson"
)
USER_AGENT = "kindle-dash/0.2 (private e-ink dashboard)"
TIMEOUT_S = 30

log = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("Europe/Vienna")
except Exception:  # pragma: no cover - only hit on systems without tzdata
    LOCAL_TZ = timezone.utc


class Forecast:
    """Render-ready hourly forecast rows, in local time."""

    def __init__(self, fetched_at, timestamps, series):
        self.fetched_at = fetched_at

        def at(name, i):
            values = series.get(name) or []
            return values[i] if i < len(values) else None

        self.hours = []
        for i, ts in enumerate(timestamps):
            u, v, fg, sy = at("10u", i), at("10v", i), at("10fg", i), at("sy", i)
            wind = wind_dir = None
            if u is not None and v is not None:
                wind, wind_dir = wind_speed_and_dir(u, v)
            self.hours.append(
                {
                    "time": ts.astimezone(LOCAL_TZ),
                    "temp": at("2t", i),
                    "tp": at("tp", i) or 0.0,
                    "sy": int(sy) if sy is not None else None,
                    "wind": wind,
                    "gust": fg * 3.6 if fg is not None else None,
                    "wind_dir": wind_dir,
                }
            )

    @classmethod
    def fetch(cls, lat, lon):
        timestamps, series = fetch_forecast(lat, lon)
        return cls(datetime.now(timezone.utc), timestamps, series)

    def current(self):
        """The hour now in progress, else the first known hour, else None."""
        return (self.hourly_window(1) or self.hours[:1] or [None])[0]

    def hourly_window(self, count=24):
        now = datetime.now(LOCAL_TZ)
        upcoming = [h for h in self.hours if h["time"] >= now - timedelta(minutes=30)]
        return upcoming[:count]


def fetch_forecast(lat, lon):
    """Fetch the hourly forecast for a point; returns (timestamps, series).

    timestamps: list of aware UTC datetimes.
    series: dict of parameter name -> list of floats-or-None, aligned with
    timestamps. Parameters: 2t (°C), tp (mm/h), sy (code), 10u/10v/10fg (m/s).
    """
    url = API_URL.format(
        lat_lo=lat - 0.005,
        lon_lo=lon - 0.005,
        lat_hi=lat + 0.005,
        lon_hi=lon + 0.005,
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            doc = json.load(resp)
    finally:
        log.info("GET %s took %.2f s", url, time.monotonic() - start)

    timestamps = [datetime.fromisoformat(stamp) for stamp in doc["timestamps"]]
    params = doc["features"][0]["properties"]["parameters"]
    series = {name: entry.get("data") for name, entry in params.items()}
    return timestamps, series


def wind_speed_and_dir(u, v):
    """Return (speed in km/h, direction the wind comes FROM in degrees)."""
    speed = math.hypot(u, v) * 3.6
    # u eastward, v northward; direction FROM = atan2(-u, -v)
    deg = (math.degrees(math.atan2(-u, -v)) + 360.0) % 360.0
    return speed, deg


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
