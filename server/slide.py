#!/usr/bin/env python3
"""Dashboard slide rendering for kindle-dash.

Draws a header (German date, render time, battery), the forecast
(forecast.py) in the left column and the calendar (events.py) in the right
column onto an 800x600 landscape slide, then rotates it 90 degrees
clockwise into a 600x800 grayscale PNG: the Kindle Touch's native eips
format, readable when the Kindle is held landscape.
"""

import functools
import io
import math
from datetime import datetime

from events import bucket
from forecast import LOCAL_TZ, symbol_label
from PIL import Image, ImageDraw, ImageFont

try:
    import qrcode
except ImportError:  # optional: without it the QR corner stays a placeholder
    qrcode = None

# Landscape design canvas, rotated 90 degrees CW into the 600x800 file.
WIDTH, HEIGHT = 800, 600
MARGIN = 30
BG = 255  # white, e-ink grayscale
GREY = 80
LIGHT_GREY = 150
LINE = 180
TODAY_FILL = 220  # light tint behind today's upcoming events

# Header strip across the top: date, update time and battery.
HEADER_H = 52
# Right column used by the calendar, from the header to the bottom edge; the
# weather column (current conditions over the hourly graph) sits left of it.
CALENDAR_W = 500
COLUMN_R = WIDTH - CALENDAR_W - 15  # right edge of the weather column


def render_png(fc, battery=None, events=None, qr_url=None):
    """Render the dashboard slide as 600x800 grayscale PNG bytes.

    fc: forecast.Forecast. battery: (level, charging) as reported by the
    Kindle, or None to omit the indicator. events: list of events.Event for
    the calendar box (empty/None draws the empty-state placeholder).
    qr_url: link encoded as the QR code in the calendar corner (the add-event
    page), or None for the placeholder.
    """
    img = Image.new("L", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)
    right = WIDTH - MARGIN
    calendar_left = WIDTH - CALENDAR_W
    now_local = datetime.now(LOCAL_TZ)

    _draw_header(draw, now_local, battery)
    _draw_current(draw, fc.current(), COLUMN_R - MARGIN)
    hours = fc.hourly_window(24)
    if hours:
        _draw_hourly_graph(img, draw, hours)

    # calendar column (right), with the add-event QR code in its corner
    draw.line([(calendar_left, HEADER_H), (calendar_left, HEIGHT)],
              fill=LINE, width=3)
    render_calendar(
        draw, (calendar_left, HEADER_H, right, HEIGHT), events or [],
        now_local, qr_url=qr_url,
    )

    buf = io.BytesIO()
    img.transpose(Image.Transpose.ROTATE_270).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ------------------------------------------------------------------- header

_WEEKDAYS_LONG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag",
                  "Samstag", "Sonntag"]


def _draw_header(draw, now, battery):
    """Large date on the left; render time and battery small on the right."""
    y = HEADER_H / 2
    date_s = _date_label(now)
    _text(draw, (MARGIN, y), date_s,
          _fitting_font(draw, date_s, 40, WIDTH - 2 * MARGIN - 230, bold=True),
          anchor="lm")
    _draw_status(draw, now, battery, WIDTH - MARGIN - 5, y)
    draw.line([(0, HEADER_H), (WIDTH, HEADER_H)], fill=LINE, width=3)


def _date_label(now):
    """'Mittwoch, 02.12.': German weekday regardless of the system locale."""
    return f"{_WEEKDAYS_LONG[now.weekday()]}, {now.day:02d}.{now.month:02d}."


def _draw_status(draw, now, battery, x_right, y_center):
    """Time of this render, left of the battery indicator (if any).

    Not a clock: it tells when the slide was last refreshed.
    """
    if battery is not None:
        x_right = _draw_battery_indicator(draw, x_right, y_center, *battery) - 16
    _text(draw, (x_right, y_center), now.strftime("%H:%M"), _font(24),
          anchor="rm", fill=GREY)


# ------------------------------------------------------- current conditions

def _draw_current(draw, cur, max_w):
    """Weather column top: temperature and icon, condition label, wind."""
    if not cur:
        return
    icon_r = 32
    temp_s = f"{cur['temp']:.0f}°" if cur["temp"] is not None else "--°"
    _text(draw, (MARGIN, 122), temp_s,
          _fitting_font(draw, temp_s, 96, max_w - 2 * icon_r - 20, bold=True),
          anchor="lm")
    _draw_symbol_icon(draw, MARGIN + max_w - icon_r - 4, 118, icon_r, cur["sy"])

    label = symbol_label(cur["sy"])
    font = _fitting_font(draw, label, 28, max_w, step=2)
    if getattr(font, "size", 0) >= 22:
        _text(draw, (MARGIN, 190), label, font, anchor="lm")
        wind_y = 226
    else:
        lines = _wrap(draw, label, _font(26), max_w, 2)
        for line, ly in zip(lines, (182, 212)):
            _text(draw, (MARGIN, ly), line, _fitting_font(draw, line, 26, max_w),
                  anchor="lm")
        wind_y = 244
    if cur["wind"] is not None:
        line = f"Wind {cur['wind']:.0f} km/h"
        if cur["gust"] is not None and cur["gust"] > cur["wind"] + 5:
            line += f", Böen {cur['gust']:.0f}"
        _text(draw, (MARGIN, wind_y), line, _fitting_font(draw, line, 24, max_w),
              anchor="lm", fill=GREY)


# ------------------------------------------------------------- hourly graph

GRAPH_L, GRAPH_R = 80, 240  # axis tick labels live left and right of these
GRAPH_TOP, GRAPH_BOTTOM = 275, 540
GRID_HOURS = 3  # vertical grid line spacing


def _draw_hourly_graph(img, draw, hours):
    """Next hours under the current conditions: temperature line, rain bars.

    Gridded with vertical lines every GRID_HOURS hours; horizontal lines sit
    at integer temperatures, spaced far enough apart for their labels, and
    double as the precipitation (mm/h) scale on the right.
    """
    graph_h = GRAPH_BOTTOM - GRAPH_TOP
    slot_w = (GRAPH_R - GRAPH_L) / len(hours)
    f_tick = _font(22)

    def tx(i):
        return GRAPH_L + i * slot_w + slot_w / 2

    scale = _graph_scale(hours)
    if scale:
        lo, hi, k, spacing, mm_step = scale

        def ty(t):
            return GRAPH_BOTTOM - (t - lo) / (hi - lo) * graph_h

        for i, h in enumerate(hours):
            x0 = GRAPH_L + i * slot_w
            bar_h = min(graph_h, h["tp"] / mm_step * spacing)
            if bar_h > 0.5:
                draw.rectangle(
                    [x0 + slot_w * 0.15, GRAPH_BOTTOM - bar_h,
                     x0 + slot_w * 0.85, GRAPH_BOTTOM],
                    fill=LIGHT_GREY,
                )
        for v in range(math.ceil(lo), math.floor(hi) + 1, k):
            y = ty(v)
            if v == lo:
                continue  # the x-axis (0 mm/h): its labels would hit the hours
            draw.line([(GRAPH_L, y), (GRAPH_R, y)], fill=LIGHT_GREY, width=1)
            _text(draw, (GRAPH_L - 6, y), f"{v}°", f_tick, anchor="rm")
            if y >= GRAPH_TOP + 28:  # keep clear of the mm/h tag
                mm = (GRAPH_BOTTOM - y) / spacing * mm_step
                mm_s = f"{mm:.1f}" if mm_step < 1 else f"{mm:.0f}"
                _text(draw, (GRAPH_R + 6, y), mm_s, f_tick, anchor="lm")

        pts = [(tx(i), ty(h["temp"]))
               for i, h in enumerate(hours) if h["temp"] is not None]
        if len(pts) >= 2:
            _draw_smooth_line(img, pts)

    for i in range(0, len(hours) + 1, GRID_HOURS):
        x = GRAPH_L + i * slot_w
        draw.line([(x, GRAPH_TOP), (x, GRAPH_BOTTOM)], fill=LIGHT_GREY, width=1)
    draw.line([(MARGIN, GRAPH_BOTTOM), (COLUMN_R, GRAPH_BOTTOM)],
              fill=LINE, width=2)
    _text(draw, (GRAPH_R - 4, GRAPH_TOP + 2), "mm/h", f_tick, anchor="rt",
          fill=GREY)
    for i in (0, len(hours) // 2, len(hours) - 1):
        _text(draw, (tx(i), GRAPH_BOTTOM + 4), hours[i]["time"].strftime("%H"),
              _font(28), anchor="ma")


def _graph_scale(hours):
    """Axis scales for the hourly graph, or None without temperatures.

    Returns (lo, hi, k, spacing, mm_step): the °C range from GRAPH_BOTTOM to
    GRAPH_TOP, the grid step k in °C, its height in px, and the mm/h per grid
    step. lo is a whole degree, so the x-axis is a grid line and 0 mm/h.
    """
    temps = [h["temp"] for h in hours if h["temp"] is not None]
    if not temps:
        return None
    graph_h = GRAPH_BOTTOM - GRAPH_TOP
    tmin, tmax = min(temps), max(temps)
    span = max(tmax - tmin, 4.0)
    pad = (span - (tmax - tmin)) / 2 + 2
    lo, hi = math.floor(tmin - pad), tmax + pad
    px_per_deg = graph_h / (hi - lo)
    # integer-°C lines every k degrees, at least one label height apart
    k = max(1, math.ceil(26 / px_per_deg))
    spacing = k * px_per_deg

    max_tp = max(0.2, max(h["tp"] for h in hours))
    mm_step = next(
        (s for s in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0)
         if max_tp <= graph_h / spacing * s),
        10.0,
    )
    return lo, hi, k, spacing, mm_step


def _draw_smooth_line(img, pts, band=8, ss=4):
    """Anti-aliased black polyline within the graph's vertical band.

    Pillow's draw.line has no anti-aliasing: draw the polyline on a 4x
    supersampled mask covering only the graph band, downscale it, and blend
    the grey edge pixels towards black on the slide. Pasting in place keeps
    the caller's ImageDraw valid for later elements.
    """
    y0 = GRAPH_TOP - band
    h = GRAPH_BOTTOM + band - y0
    mask = Image.new("L", (WIDTH * ss, h * ss), 0)
    ImageDraw.Draw(mask).line(
        [(x * ss, (y - y0) * ss) for x, y in pts],
        fill=255, width=4 * ss, joint="curve",
    )
    img.paste(0, (0, y0, WIDTH, y0 + h),
              mask=mask.resize((WIDTH, h), Image.Resampling.LANCZOS))


# ----------------------------------------------------------------- calendar

CAL_QR = 96  # side of the corner square holding the add-event QR code
CAL_PAD = 14
CAL_TIME_COL = 96  # width of the time column inside an event card
GROUP_HEADER_H, CARD_H, CARD_GAP, LATER_H = 44, 48, 8, 34

_WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def render_calendar(draw, box, events, now, qr_url=None):
    """Render events into the calendar box of the slide.

    box is (left, top, right, bottom). Today's events come first: upcoming
    ones as tinted cards (time + text), past ones as compact grey rows. Then
    tomorrow's cards under 'Morgen', then future events as date + text rows under 'Später'. A
    corner square holds the QR code for qr_url (a placeholder when None).
    Rows that no longer fit are dropped.
    """
    left, top, right, bottom = box
    if events:
        _draw_event_rows(draw, box, events, now)
    else:
        _text(
            draw, ((left + right) / 2, (top + bottom) / 2), "Keine Termine",
            _font(30), anchor="mm", fill=LIGHT_GREY,
        )
    _draw_qr_corner(
        draw, right - 8 - CAL_QR, bottom - 8 - CAL_QR, right - 8, bottom - 8,
        qr_url,
    )


def _draw_event_rows(draw, box, events, now):
    """Card, header and date rows top-down; rows that don't fit are dropped."""
    left, top, right, bottom = box
    x = left + CAL_PAD
    qr_left = right - 8 - CAL_QR
    qr_top = bottom - 8 - CAL_QR

    rows = _calendar_rows(events, now)
    row_h = {"header": GROUP_HEADER_H, "card": CARD_H + CARD_GAP,
             "past": LATER_H, "later": LATER_H}
    y = top + 8
    limit = bottom - 10
    for i, (kind, payload, style) in enumerate(rows):
        h = row_h[kind]
        # a header also needs room for its first row
        need = h + (row_h[rows[i + 1][0]] if kind == "header" else 0)
        if y + need > limit:
            return
        # rows reaching into the QR corner give way to it
        w = (qr_left - 12 - x) if y + h > qr_top - 6 else right - 10 - x
        if kind == "header":
            _text(draw, (x, y + 4), payload, _font(30, bold=True), anchor="la")
        elif kind == "card":
            _draw_event_card(draw, x, y, w, CARD_H, payload, style)
        elif kind == "past":
            _draw_past_row(draw, x, y + LATER_H / 2, w, payload)
        else:
            _draw_later_row(draw, x, y + LATER_H / 2, w, payload)
        y += h


def _calendar_rows(events, now):
    """(kind, payload, style) rows: today's rows, then headed groups.

    Today needs no header: the slide's date line already names the day.
    Today's past events are compact "past" rows, its upcoming ones cards.
    style is the card look: "alert" (urgent today), "today" (upcoming
    today) or None (tomorrow's plain card; all other rows).
    """
    today, tomorrow, later = bucket(events, now)
    rows = [("past", ev, None) if ev.is_past(now)
            else ("card", ev, "alert" if ev.urgent else "today")
            for ev in today]
    if tomorrow:
        rows.append(("header", "Morgen", None))
        rows += [("card", ev, None) for ev in tomorrow]
    if later:
        rows.append(("header", "Später", None))
        rows += [("later", ev, None) for ev in later]
    return rows


def _draw_qr_corner(draw, x0, y0, x1, y1, url):
    """The QR code for url in the corner square, or the placeholder."""
    if url and qrcode is not None:
        _draw_qr(draw, x0, y0, x1, y1, url)
    else:
        _draw_qr_placeholder(draw, x0, y0, x1, y1)


def _draw_qr(draw, x0, y0, x1, y1, url):
    """Black QR modules, whole pixels each, centred in the square.

    The leftover margin around the modules plus the white calendar box form
    the quiet zone.
    """
    qr = qrcode.QRCode(
        border=0, error_correction=qrcode.constants.ERROR_CORRECT_M,
    )
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    px = max(1, (x1 - x0 - 6) // n)  # keep >= 3 px of quiet zone per side
    ox = x0 + (x1 - x0 - n * px) // 2
    oy = y0 + (y1 - y0 - n * px) // 2
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                draw.rectangle(
                    [ox + c * px, oy + r * px,
                     ox + (c + 1) * px - 1, oy + (r + 1) * px - 1],
                    fill=0,
                )


def _draw_qr_placeholder(draw, x0, y0, x1, y1):
    """Empty corner square shown when there is no QR code to draw."""
    draw.rectangle([x0, y0, x1, y1], outline=LIGHT_GREY, width=2)
    _text(
        draw, ((x0 + x1) / 2, (y0 + y1) / 2), "QR",
        _font(26), anchor="mm", fill=LIGHT_GREY,
    )


def _draw_event_card(draw, x, y, w, h, ev, style):
    """Small card with the time on the left and the text next to it.

    style "alert": solid black card, white bold text and a '!' marker, the
    loudest thing on the slide; "today": light-grey card with black text so
    today's upcoming events stand out; None: outlined.
    """
    time_label = ev.time_label() or "–"
    if style == "alert":
        draw.rounded_rectangle([x, y, x + w, y + h], radius=10, fill=0)
        time_fill, text_fill, font = BG, BG, _font(30, bold=True)
        time_label = "!"
    elif style == "today":
        draw.rounded_rectangle([x, y, x + w, y + h], radius=10,
                               fill=TODAY_FILL)
        time_fill, text_fill, font = 0, 0, _font(26)
    else:
        draw.rounded_rectangle(
            [x, y, x + w, y + h], radius=10, outline=LINE, width=2,
        )
        time_fill, text_fill, font = GREY, 0, _font(26)
    _text(
        draw, (x + 16, y + h / 2), time_label,
        _font(28, bold=True), anchor="lm", fill=time_fill,
    )
    tx = x + 16 + CAL_TIME_COL
    max_w = x + w - 16 - tx
    if draw.textlength(ev.text, font=font) <= max_w:
        lines, ys = [ev.text], (y + h / 2,)
    else:  # two lines only fit the card in a smaller font
        font = _font(22)
        lines = _wrap(draw, ev.text, font, max_w, 2)
        ys = (y + h / 2,) if len(lines) == 1 else (y + 12, y + h - 12)
    for line, ly in zip(lines, ys):
        _text(draw, (tx, ly), line, font, anchor="lm", fill=text_fill)


def _draw_past_row(draw, x, y_center, w, ev):
    """One grey line for an event today that is over, aligned with cards."""
    _text(draw, (x + 16, y_center), ev.time_label() or "–",
          _font(26, bold=True), anchor="lm", fill=LIGHT_GREY)
    tx = x + 16 + CAL_TIME_COL
    f = _font(26)
    _text(draw, (tx, y_center), _truncate(draw, ev.text, f, x + w - 16 - tx),
          f, anchor="lm", fill=LIGHT_GREY)


def _draw_later_row(draw, x, y_center, w, ev):
    """One-line row for an event beyond tomorrow: date and text, no time."""
    f_date = _font(26, bold=True)
    date_s = f"{_WEEKDAYS[ev.date.weekday()]}, {ev.date.day:02d}.{ev.date.month:02d}."
    _text(draw, (x, y_center), date_s, f_date, anchor="lm", fill=GREY)
    dx = x + draw.textlength(date_s, font=f_date) + 14
    f = _font(26)
    _text(draw, (dx, y_center), _truncate(draw, ev.text, f, x + w - dx), f,
          anchor="lm")


# ------------------------------------------------------------------ battery

def _draw_battery_indicator(draw, x_right, y_center, level, charging):
    """Battery icon plus percentage, right-aligned at (x_right, y_center).

    `charging` is True/False/None (None = device did not report it): when
    True, a bolt is drawn over the fill. Returns the indicator's left x.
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
    label = f"{level}%"
    _text(draw, (x0 - 8, y_center), label, _font(26), anchor="rm")
    return x0 - 8 - draw.textlength(label, font=_font(26))


# ------------------------------------------------------------ weather icons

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


# -------------------------------------------------------------- text helpers

def _text(draw, xy, s, font, fill=0, anchor=None):
    draw.text(xy, s, font=font, fill=fill, anchor=anchor)


def _fitting_font(draw, s, size, max_w, bold=False, step=4):
    """Largest truetype font of at most `size` whose rendering of s fits max_w."""
    while size > 12:
        font = _font(size, bold=bold)
        if draw.textlength(s, font=font) <= max_w:
            return font
        size -= step
    return _font(size, bold=bold)


@functools.lru_cache(maxsize=None)
def _font(size, bold=False):
    """Load a truetype font, falling back to Pillow's default bitmap font.

    Cached: renders ask for the same few sizes over and over, and font
    objects are only used under the dashboard's render lock.
    """
    names = ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold else ["DejaVuSans.ttf"]
    paths = [f"/usr/share/fonts/truetype/{n}" for n in names]
    paths += [f"/usr/share/fonts/TTF/{n}" for n in names]
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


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


def _truncate(draw, s, font, max_w):
    if draw.textlength(s, font=font) <= max_w:
        return s
    while s and draw.textlength(s + "…", font=font) > max_w:
        s = s[:-1]
    return s + "…"
