#!/usr/bin/env python3
"""kindle-dash server: serves a generated dashboard slide for an e-ink Kindle.

Endpoints:
  GET /dashboard.png  -> weather forecast (live from GeoSphere Austria's open
                         data API) plus the calendar box, as an 800x600
                         landscape slide rotated 90 degrees CW into a 600x800
                         portrait PNG (the Kindle Touch's native eips
                         orientation). The Kindle appends its battery state as
                         query params (?batt=NN&charging=0|1), rendered as an
                         indicator on the slide and shown on the status page.
                         Responses are cached for --cache-ttl seconds (per
                         battery state) so the hourly polls do not hammer
                         the API; editing the events file triggers a
                         re-render immediately.
  GET /healthz        -> "ok" if a slide is available.
  GET /               -> simple status page.

Requires Pillow (pip install pillow) so it can render the forecast; runs on a
Raspberry Pi. Keep the output grayscale: that is what eips expects.
"""

import argparse
import email.utils
import html
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from events import Calendar
from forecast import Forecast
from slide import render_png

DEFAULT_PLACE = "Linz Hbf"
DEFAULT_LAT = 48.2903  # Linz Hauptbahnhof
DEFAULT_LON = 14.2919
DEFAULT_TTL_S = 1800  # 30 min; be gentle with the GeoSphere API


def serve(dashboard, host, port):
    httpd = ThreadingHTTPServer((host, port), DashHandler)
    httpd.dashboard = dashboard
    cal = f", events from {dashboard.calendar.path}" if dashboard.calendar else ""
    print(
        f"kindle-dash serving weather for {dashboard.place} "
        f"({dashboard.lat:.4f},{dashboard.lon:.4f}){cal} "
        f"on http://{host}:{port}/dashboard.png",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


class DashHandler(BaseHTTPRequestHandler):
    server_version = "kindle-dash/0.2"

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/dashboard.png":
            self.send_dashboard(query)
        elif path == "/healthz":
            self.send_health()
        elif path == "/":
            self.send_status()
        else:
            self.send_error(404)

    @property
    def dashboard(self):
        return self.server.dashboard

    def send_dashboard(self, query=""):
        batt = parse_battery(query)
        try:
            data = self.dashboard.current(batt)
        except Exception as exc:  # noqa: BLE001 - nothing to serve
            self.send_error(
                503,
                explain=f"No weather slide available: {exc}. "
                "Check network access to dataset.api.hub.geosphere.at.",
            )
            return
        batt_s = "unreported" if batt is None else f"{batt[0]}%"
        fetched_at = self.dashboard.forecast.fetched_at
        print(
            f"serving weather slide (fetched "
            f"{email.utils.format_datetime(fetched_at, usegmt=True)}, "
            f"battery {batt_s})",
            flush=True,
        )
        self._send(200, "image/png", data, no_store=True)

    def send_health(self):
        try:
            self.dashboard.current(self.dashboard.batt)
            self._send(200, "text/plain", b"ok")
        except Exception:  # noqa: BLE001
            self._send(503, "text/plain", b"weather unavailable")

    def send_status(self):
        dash = self.dashboard
        age = dash.age_minutes()
        age_s = "never" if age is None else f"{age:.0f} min ago"
        err = html.escape(dash.last_error or "-")
        if dash.batt is None:
            batt_s = "not reported yet"
        else:
            batt_s = f"{dash.batt[0]}%"
            if dash.batt[1]:
                batt_s += " (charging)"
        page = f"""<!doctype html>
<html><head><title>kindle-dash</title></head>
<body style="font-family: sans-serif">
<h1>kindle-dash</h1>
<p>Weather slide for {html.escape(dash.place)}, source:
<a href="https://dataset.api.hub.geosphere.at/">GeoSphere Austria Data Hub</a>.</p>
<p>Last successful fetch: {age_s}. Last error: {err}</p>
<p>Kindle battery: {batt_s}</p>
<p>{self._events_line()}</p>
<p>Slide endpoint: <a href="/dashboard.png">/dashboard.png</a>
(cache TTL {dash.ttl_s}s).</p>
<p>Server time: {email.utils.formatdate(time.time(), usegmt=True)}</p>
</body></html>"""
        self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))

    def _events_line(self):
        cal = self.dashboard.calendar
        if cal is None:
            return "Events: not configured"
        line = f"Events: {len(cal.events)} from {html.escape(cal.path)}"
        if cal.warnings:
            tail = "; ".join(cal.warnings[-3:])
            line += f'<br><span style="color: #a00">Parse warnings: ' \
                    f"{html.escape(tail)}</span>"
        return line

    def _send(self, code, content_type, body, no_store=False):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # quiet by default; /dashboard.png hits every few minutes
        pass


def parse_battery(query):
    """Parse the battery state a Kindle appends to /dashboard.png requests.

    Accepts '?batt=NN' plus an optional '&charging=0|1' (refresh.sh maps the
    device's lipc answer to those two values). Returns (level, charging) with
    level clamped to 0..100 and charging True/False/None (unknown), or None
    when no usable level is present.
    """
    q = parse_qs(query)
    try:
        level = int(q["batt"][-1])
    except (KeyError, ValueError):
        return None
    level = max(0, min(100, level))
    charging = q["charging"][-1] == "1" if "charging" in q else None
    return level, charging


class Dashboard:
    """Renders the dashboard slide; only the weather forecast is cached."""

    def __init__(self, place, lat, lon, ttl_s=DEFAULT_TTL_S, calendar=None):
        self.place = place
        self.lat = lat
        self.lon = lon
        self.ttl_s = ttl_s
        self.calendar = calendar  # events.Calendar, or None
        self.lock = threading.Lock()
        self.forecast = None  # last fetched Forecast, reused until the TTL
        self.png = None  # last successfully rendered bytes
        self.batt = None  # (level, charging) the last slide was rendered with
        self.last_error = None

    def current(self, batt):
        """Return the current slide as PNG bytes.

        Renders on every call with the given battery state and the current
        events; only the forecast is cached (see _forecast). On failure falls
        back to the last good slide at any age. Raises only when there is
        nothing to serve.
        """
        with self.lock:
            try:
                fc = self._forecast()
                events = self.calendar.refresh() if self.calendar else None
                self.png = render_png(fc, battery=batt, events=events)
                self.batt = batt
                self.last_error = None
            except Exception as exc:  # noqa: BLE001 - keep serving the old slide
                self.last_error = f"{type(exc).__name__}: {exc}"
                print(f"weather fetch/render failed: {self.last_error}",
                      file=sys.stderr, flush=True)
                if self.png is None:
                    raise
            return self.png

    def _forecast(self):
        """Return the cached forecast, refetching once it is older than the TTL.

        This is the only cache: the weather API is hit at most once per TTL.
        """
        fc = self.forecast
        if fc is None or (time.time() - fc.fetched_at.timestamp()) >= self.ttl_s:
            fc = self.forecast = Forecast.fetch(self.lat, self.lon)
        return fc

    def age_minutes(self):
        if self.forecast is None:
            return None
        return (datetime.now(timezone.utc) - self.forecast.fetched_at).total_seconds() / 60


def main(argv=None):
    parser = argparse.ArgumentParser(description="kindle-dash weather server")
    parser.add_argument(
        "--place",
        default=os.environ.get("DASH_PLACE", DEFAULT_PLACE),
        help="place name shown on the slide (default: Linz Hbf)",
    )
    parser.add_argument(
        "--lat",
        type=float,
        default=os.environ.get("DASH_LAT", DEFAULT_LAT),
        help="latitude (default: Linz Hauptbahnhof)",
    )
    parser.add_argument(
        "--lon",
        type=float,
        default=os.environ.get("DASH_LON", DEFAULT_LON),
        help="longitude (default: Linz Hauptbahnhof)",
    )
    parser.add_argument(
        "--cache-ttl",
        type=int,
        default=os.environ.get("DASH_CACHE_TTL", DEFAULT_TTL_S),
        help="seconds to reuse a fetched forecast (default: 1800)",
    )
    parser.add_argument(
        "--events-file",
        default=os.environ.get("DASH_EVENTS_FILE", "events.txt"),
        help="calendar events, one 'JJJJ-MM-TT [HH:MM] text' per line "
        "(default: events.txt or $DASH_EVENTS_FILE); re-read on change",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DASH_HOST", "0.0.0.0"),
        help="bind address (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=os.environ.get("DASH_PORT", 8000),
        help="port (default: 8000 or $DASH_PORT)",
    )
    args = parser.parse_args(argv)
    calendar = Calendar(args.events_file)
    dashboard = Dashboard(
        args.place, args.lat, args.lon, args.cache_ttl, calendar=calendar,
    )
    serve(dashboard, args.host, args.port)


if __name__ == "__main__":
    main()
