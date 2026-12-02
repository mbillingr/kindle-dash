#!/usr/bin/env python3
"""kindle-dash server: serves a rotating dashboard image for an e-ink Kindle.

Endpoints:
  GET /dashboard.png  -> the current slide; advances to the next slide when
                         the hold interval has expired (Kindle polls every
                         few minutes, so rotation rate == poll rate).
  GET /healthz        -> "ok" if at least one image is available.
  GET /               -> simple status page.

Stdlib only, so it runs on a bare Raspberry Pi. Images are served as-is from
the images directory; prepare them as 800x600 8-bit grayscale PNGs for eips.
"""

import argparse
import email.utils
import html
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class Rotation:
    """Rotates over the image files in a directory, holding each for a minimum interval."""

    def __init__(self, images_dir, hold_seconds):
        self.images_dir = images_dir
        self.hold_seconds = hold_seconds
        self.lock = threading.Lock()
        self.index = 0
        self.hold_until = 0.0
        self.started = False

    def list_images(self):
        try:
            names = sorted(
                name
                for name in os.listdir(self.images_dir)
                if name.lower().endswith(".png")
            )
        except FileNotFoundError:
            return []
        return [
            name
            for name in names
            if os.path.isfile(os.path.join(self.images_dir, name))
        ]

    def current(self):
        """Return (path, just_advanced) for the slide to serve now."""
        with self.lock:
            images = self.list_images()
            if not images:
                return None, False
            now = time.monotonic()
            just_advanced = False
            if not self.started:
                self.started = True
                self.hold_until = now + self.hold_seconds
            elif now >= self.hold_until:
                self.index = (self.index + 1) % len(images)
                self.hold_until = now + self.hold_seconds
                just_advanced = True
            self.index = min(self.index, len(images) - 1)
            return os.path.join(self.images_dir, images[self.index]), just_advanced


def read_png(path):
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    return data


class DashHandler(BaseHTTPRequestHandler):
    server_version = "kindle-dash/0.1"

    rotation = None  # set by serve()

    def do_GET(self):
        if self.path == "/dashboard.png":
            self.send_dashboard()
        elif self.path == "/healthz":
            self.send_health()
        elif self.path == "/":
            self.send_status()
        else:
            self.send_error(404)

    def send_dashboard(self):
        path, just_advanced = self.rotation.current()
        if path is None:
            self.send_error(
                503,
                explain="No images found in the images directory. "
                "Copy 800x600 8-bit grayscale PNGs there.",
            )
            return
        try:
            data = read_png(path)
        except (OSError, ValueError) as exc:
            print(f"error reading {path}: {exc}", file=sys.stderr, flush=True)
            self.send_error(500, explain=str(exc))
            return
        name = os.path.basename(path)
        if just_advanced:
            print(f"serving slide {name}", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Slide", name)
        self.end_headers()
        self.wfile.write(data)

    def send_health(self):
        if self.rotation.list_images():
            body = b"ok"
            code = 200
        else:
            body = b"no images"
            code = 503
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_status(self):
        images = self.rotation.list_images()
        now = time.time()
        rows = "".join(f"<li>{html.escape(name)}</li>" for name in images)
        page = f"""<!doctype html>
<html><head><title>kindle-dash</title></head>
<body style="font-family: sans-serif">
<h1>kindle-dash</h1>
<p>{len(images)} image(s) in rotation, each held {self.rotation.hold_seconds}s.</p>
<ul>{rows}</ul>
<p>Dashboard endpoint: <a href="/dashboard.png">/dashboard.png</a></p>
<p>Server time: {email.utils.formatdate(now, usegmt=True)}</p>
</body></html>"""
        data = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        # quiet by default; /dashboard.png hits every few minutes
        pass


def serve(images_dir, host, port, hold_seconds):
    rotation = Rotation(images_dir, hold_seconds)
    DashHandler.rotation = rotation
    httpd = ThreadingHTTPServer((host, port), DashHandler)
    print(
        f"kindle-dash serving {os.path.abspath(images_dir)} "
        f"on http://{host}:{port}/dashboard.png (hold {hold_seconds}s)",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="kindle-dash image server")
    parser.add_argument(
        "--images-dir",
        default=os.environ.get("DASH_IMAGES_DIR", "images"),
        help="directory with the PNG slides (default: ./images or $DASH_IMAGES_DIR)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("DASH_HOST", "0.0.0.0"),
        help="bind address (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("DASH_PORT", "8000")),
        help="port (default: 8000 or $DASH_PORT)",
    )
    parser.add_argument(
        "--hold-seconds",
        type=int,
        default=int(os.environ.get("DASH_HOLD_SECONDS", "300")),
        help="minimum seconds each image stays current (default: 300; match the Kindle cron interval)",
    )
    args = parser.parse_args(argv)
    if not os.path.isdir(args.images_dir):
        parser.error(f"images dir does not exist: {args.images_dir}")
    serve(args.images_dir, args.host, args.port, args.hold_seconds)


if __name__ == "__main__":
    main()
