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
                         re-render immediately. The calendar corner shows
                         a QR code linking to /events on the host the Kindle
                         used (its Host header), i.e. the Pi's LAN address.
  GET /events         -> mobile-friendly form to add a calendar event, plus
                         the upcoming events.
  POST /events        -> append the submitted event to the events file and
                         redirect back to the form.
  POST /events/delete -> remove the submitted event (date, time, text) from
                         the events file and redirect back to the form.
  GET /healthz        -> "ok" if a slide is available.
  GET /               -> simple status page.

Requires Pillow (pip install pillow) so it can render the forecast, and qrcode
(apt install python3-qrcode) for the add-event QR code; runs on a
Raspberry Pi. Keep the output grayscale: that is what eips expects.
"""

import argparse
import email.utils
import html
import logging
import os
import sys
import threading
import time
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from events import Calendar, battery_events, format_line
from forecast import Forecast
from slide import render_png

log = logging.getLogger(__name__)

DEFAULT_PLACE = "Linz Hbf"
DEFAULT_LAT = 48.2903  # Linz Hauptbahnhof
DEFAULT_LON = 14.2919
DEFAULT_TTL_S = 1800  # 30 min; be gentle with the GeoSphere API


def serve(dashboard, host, port):
    httpd = ThreadingHTTPServer((host, port), DashHandler)
    httpd.dashboard = dashboard
    cal = f", events from {dashboard.calendar.path}" if dashboard.calendar else ""
    log.info(
        "kindle-dash serving weather for %s (%.4f,%.4f)%s "
        "on http://%s:%s/dashboard.png",
        dashboard.place, dashboard.lat, dashboard.lon, cal, host, port,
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
        elif path == "/events":
            params = query.split("&")
            self.send_event_form(ok="ok=1" in params,
                                 deleted="deleted=1" in params)
        elif path == "/healthz":
            self.send_health()
        elif path == "/":
            self.send_status()
        else:
            self.send_error(404)

    def do_POST(self):
        path = self.path.partition("?")[0]
        if path == "/events":
            self.add_event()
        elif path == "/events/delete":
            self.delete_event()
        else:
            self.send_error(404)

    @property
    def dashboard(self):
        return self.server.dashboard

    def send_dashboard(self, query=""):
        batt = parse_battery(query)
        host = self.headers.get("Host")
        qr_url = f"http://{host}/events" if host else None
        try:
            data = self.dashboard.current(batt, qr_url)
        except Exception as exc:  # noqa: BLE001 - nothing to serve
            self.send_error(
                503,
                explain=f"No weather slide available: {exc}. "
                "Check network access to dataset.api.hub.geosphere.at.",
            )
            return
        batt_s = "unreported" if batt is None else f"{batt[0]}%"
        fetched_at = self.dashboard.forecast.fetched_at
        log.info(
            "serving weather slide (fetched %s, battery %s)",
            email.utils.format_datetime(fetched_at, usegmt=True), batt_s,
        )
        self._send(200, "image/png", data, no_store=True)

    def send_health(self):
        try:
            self.dashboard.current(self.dashboard.batt, self.dashboard.qr_url)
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
<p><a href="/events">Termin eintragen</a></p>
<p>Slide endpoint: <a href="/dashboard.png">/dashboard.png</a>
(cache TTL {dash.ttl_s}s).</p>
<p>Server time: {email.utils.formatdate(time.time(), usegmt=True)}</p>
</body></html>"""
        self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))

    def add_event(self):
        """Handle the form POST: append the event, or re-show the form."""
        values = self._read_form()
        cal = self.dashboard.calendar
        try:
            if cal is None:
                raise ValueError("kein Kalender konfiguriert")
            d, minute = parse_form_when(values["date"], values["time"])
            cal.add(d, minute, values["text"])
        except ValueError as exc:
            self.send_event_form(error=str(exc), values=values, code=400)
            return
        self._redirect("/events?ok=1")

    def delete_event(self):
        """Handle a delete button: remove the event, or re-show the form."""
        values = self._read_form()
        cal = self.dashboard.calendar
        try:
            if cal is None:
                raise ValueError("kein Kalender konfiguriert")
            d, minute = parse_form_when(values["date"], values["time"])
        except ValueError as exc:
            self.send_event_form(error=str(exc), code=400)
            return
        try:
            cal.remove(d, minute, values["text"])
        except ValueError:
            self.send_event_form(error="Termin nicht gefunden", code=404)
            return
        self._redirect("/events?deleted=1")

    def _read_form(self):
        """The POSTed form's date, time and text fields, stripped."""
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        return {k: form.get(k, [""])[-1].strip()
                for k in ("date", "time", "text")}

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_event_form(self, ok=False, error=None, values=None, code=200,
                        deleted=False):
        page = event_page(self.dashboard.calendar, ok, error, values or {},
                          deleted)
        self._send(code, "text/html; charset=utf-8", page.encode("utf-8"),
                   no_store=True)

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


def parse_form_when(date_s, time_s):
    """Parse the form's date ('JJJJ-MM-TT') and optional time ('HH:MM').

    Returns (date, minute-of-day or None); raises ValueError (message shown
    on the form) for anything else.
    """
    try:
        d = date.fromisoformat(date_s)
    except ValueError:
        raise ValueError("ungültiges Datum") from None
    if not time_s:
        return d, None
    try:
        t = datetime.strptime(time_s, "%H:%M")
    except ValueError:
        raise ValueError("ungültige Uhrzeit") from None
    return d, t.hour * 60 + t.minute


EVENT_PAGE_CSS = """
body { font: 18px/1.4 system-ui, sans-serif; margin: 0 auto; padding: 16px;
       max-width: 480px; color: #111; }
h1 { font-size: 24px; margin: 0 0 16px; }
label { display: block; margin: 12px 0 4px; font-weight: 600; }
input { box-sizing: border-box; width: 100%; font-size: 18px; padding: 10px;
        border: 1px solid #888; border-radius: 8px; background: #fff; }
button { width: 100%; margin-top: 20px; padding: 14px; font-size: 20px;
         border: 0; border-radius: 8px; background: #111; color: #fff; }
.msg { padding: 10px; border-radius: 8px; }
.ok { background: #e3f4e3; } .err { background: #fbe3e3; }
ul { list-style: none; padding: 0; } li { padding: 6px 0;
     border-bottom: 1px solid #ddd; display: flex; align-items: center; }
.when { color: #555; } li > span:nth-child(2) { flex: 1; }
li form { margin: 0; } button.del { width: auto; margin: 0 0 0 8px;
     padding: 4px 12px; font-size: 18px; background: #ddd; color: #111; }
"""


def event_page(calendar, ok=False, error=None, values=None, deleted=False):
    """The add-event form (German) followed by upcoming events.

    Each upcoming event has a delete button; its confirmation dialog is the
    page's only JS.
    """
    values = values or {}
    esc = html.escape
    msg = ""
    if error:
        msg = f'<p class="msg err">Fehler: {esc(error)}</p>'
    elif ok:
        msg = '<p class="msg ok">Termin gespeichert.</p>'
    elif deleted:
        msg = '<p class="msg ok">Termin gelöscht.</p>'
    date_v = values.get("date") or date.today().isoformat()
    upcoming = ""
    if calendar is not None:
        today = date.today()
        items = [e for e in calendar.refresh() if e.date >= today][:20]
        rows = "".join(
            f'<li><span class="when">{esc(format_line(e)[:-len(e.text)])}'
            f"</span><span>{esc(e.text)}</span>{delete_form(e)}</li>"
            for e in items
        )
        upcoming = f"<h1>Kommende Termine</h1><ul>{rows or '<li>keine</li>'}</ul>"
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Termin eintragen</title><style>{EVENT_PAGE_CSS}</style></head>
<body>
<h1>Termin eintragen</h1>
{msg}
<form method="post" action="/events">
<label for="date">Datum</label>
<input id="date" name="date" type="date" required value="{esc(date_v)}">
<label for="time">Uhrzeit (leer = ganztägig)</label>
<input id="time" name="time" type="time" value="{esc(values.get("time", ""))}">
<label for="text">Was</label>
<input id="text" name="text" type="text" required maxlength="80"
       autocomplete="off" value="{esc(values.get("text", ""))}">
<button type="submit">Speichern</button>
</form>
{upcoming}
</body></html>"""


def delete_form(ev):
    """The confirmed delete button for one event row on the event page."""
    esc = html.escape
    return (
        '<form method="post" action="/events/delete" '
        """onsubmit="return confirm('Termin löschen?')">"""
        f'<input type="hidden" name="date" value="{ev.date.isoformat()}">'
        f'<input type="hidden" name="time" value="{ev.time_label() or ""}">'
        f'<input type="hidden" name="text" value="{esc(ev.text)}">'
        '<button class="del" type="submit" aria-label="löschen">✕</button>'
        "</form>"
    )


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
        self.qr_url = None  # add-event link the last slide was rendered with
        self.last_error = None

    def current(self, batt, qr_url=None):
        """Return the current slide as PNG bytes.

        Renders on every call with the given battery state, QR link and the
        current events (plus a low-battery reminder, see battery_events); only the forecast is cached (see _forecast). On failure falls
        back to the last good slide at any age. Raises only when there is
        nothing to serve.
        """
        with self.lock:
            try:
                fc = self._forecast()
                events = self.calendar.refresh() if self.calendar else []
                events = sorted(events + battery_events(batt, date.today()),
                                key=lambda e: e.sort_key)
                start = time.monotonic()
                self.png = render_png(fc, battery=batt, events=events,
                                      qr_url=qr_url)
                log.info("rendered dashboard in %.2f s",
                         time.monotonic() - start)
                self.batt = batt
                self.qr_url = qr_url
                self.last_error = None
            except Exception as exc:  # noqa: BLE001 - keep serving the old slide
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("weather fetch/render failed: %s", self.last_error)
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
    setup_logging()
    calendar = Calendar(args.events_file)
    dashboard = Dashboard(
        args.place, args.lat, args.lon, args.cache_ttl, calendar=calendar,
    )
    serve(dashboard, args.host, args.port)


def setup_logging(stream=None):
    """Log INFO and up to stream (default stderr), each line prefixed with
    the local date and time."""
    logging.basicConfig(
        stream=stream or sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )


if __name__ == "__main__":
    main()
