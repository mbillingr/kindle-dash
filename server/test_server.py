import http.client
import io
import logging
import os
import re
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from forecast import Forecast, fetch_forecast, symbol_label  # noqa: E402
from slide import (  # noqa: E402
    LIGHT_GREY,
    LINE,
    TODAY_FILL,
    _calendar_rows,
    _date_label,
    _draw_battery_indicator,
    _draw_status,
    _graph_scale,
    render_calendar,
    render_png,
)
from events import (  # noqa: E402
    MAX_TEXT,
    Calendar,
    Event,
    battery_events,
    bucket,
    load_events,
    parse_line,
)
from server import DashHandler, Dashboard, parse_battery, setup_logging  # noqa: E402

from PIL import Image, ImageChops, ImageDraw  # noqa: E402

UTC = timezone.utc
# Europe/Vienna in December: UTC+1
LOCAL = timezone(timedelta(hours=1))


def png_size(data):
    """Return (width, height) of a PNG's IHDR."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def png_is_grayscale(data):
    """Check the IHDR colour type: 0 = grayscale."""
    return data[25] == 0


def synthetic_forecast(fetched_at=None):
    """Two days of hourly data for the graph."""
    start = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    n = 48
    timestamps = [start + timedelta(hours=i) for i in range(n)]
    series = {
        "2t": [5.0 + i % 10 for i in range(n)],
        "tp": [0.0] * n,
        "sy": [3] * n,
        "10u": [2.0] * n,
        "10v": [0.0] * n,
        "10fg": [8.0] * n,
    }
    return Forecast(fetched_at or start, timestamps, series)


class TestForecastAggregation(unittest.TestCase):
    def test_current_and_window_skip_the_past(self):
        fc = synthetic_forecast()
        # fetched_at is 12:00 UTC; pretend "now" is 15:00 UTC.
        with mock.patch("forecast.datetime") as dt:
            dt.now.return_value = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
            cur = fc.current()
            self.assertEqual(cur["time"].hour, 16)  # 15:00 UTC -> 16:00 Vienna
            window = fc.hourly_window(24)
            self.assertEqual(len(window), 24)
            self.assertEqual(window[0]["time"].hour, 16)

    def test_wind_conversion(self):
        fc = synthetic_forecast()
        hour = fc.hours[0]
        self.assertAlmostEqual(hour["wind"], 7.2, places=1)  # 2 m/s -> 7.2 km/h
        self.assertAlmostEqual(hour["gust"], 28.8, places=1)


class TestLogging(unittest.TestCase):
    def test_weather_request_is_logged(self):
        doc = b'{"timestamps": [], "features": [{"properties": {"parameters": {}}}]}'
        with mock.patch("forecast.urllib.request.urlopen",
                        return_value=io.BytesIO(doc)), \
                self.assertLogs("forecast", "INFO") as logs:
            fetch_forecast(48.0, 14.0)
        self.assertEqual(len(logs.records), 1)
        self.assertRegex(
            logs.output[0],
            r"GET https://dataset\.api\.hub\.geosphere\.at/\S+ "
            r"took \d+\.\d\d s$")

    def test_failed_weather_request_is_logged_with_duration(self):
        with mock.patch("forecast.urllib.request.urlopen",
                        side_effect=OSError("down")), \
                self.assertLogs("forecast", "INFO") as logs, \
                self.assertRaises(OSError):
            fetch_forecast(48.0, 14.0)
        self.assertRegex(logs.output[0], r"GET https://\S+ took \d+\.\d\d s$")

    def test_rendering_is_logged_with_duration(self):
        slide = Dashboard("T", 48.0, 14.0)
        with mock.patch("server.Forecast") as fc, \
                self.assertLogs("server", "INFO") as logs:
            fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
            slide.current((80, False))
        self.assertTrue(
            any(re.search(r"rendered dashboard in \d+\.\d\d s$", line)
                for line in logs.output), logs.output)

    def test_log_lines_start_with_datetime(self):
        root = logging.getLogger()
        saved = root.handlers[:], root.level
        self.addCleanup(lambda: (setattr(root, "handlers", saved[0]),
                                 root.setLevel(saved[1])))
        stream = io.StringIO()
        setup_logging(stream)
        logging.getLogger("x").info("hi")
        self.assertRegex(stream.getvalue(),
                         r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} hi\n$")


class TestRender(unittest.TestCase):
    def test_png_is_600x800_grayscale(self):
        data = render_png(synthetic_forecast())
        self.assertEqual(png_size(data), (600, 800))
        self.assertTrue(png_is_grayscale(data))

    def test_renders_with_no_current_conditions(self):
        fc = synthetic_forecast()
        fc.hours = []  # degenerate: nothing fetched
        data = render_png(fc)
        self.assertEqual(png_size(data), (600, 800))

    def test_graph_axis_is_an_integer_degree_line(self):
        """0 mm/h sits on the x-axis, so the axis must be a grid line."""
        hours = [{"temp": t, "tp": tp}
                 for t, tp in [(2.0, 0.0), (5.7, 0.3), (4.1, 0.05)]]
        lo, hi, k, spacing, mm_step = _graph_scale(hours)
        self.assertEqual(lo, int(lo))


class TestBattery(unittest.TestCase):
    def test_parse_battery_query_params(self):
        self.assertEqual(parse_battery("batt=42&charging=1"), (42, True))
        self.assertEqual(parse_battery("batt=42&charging=0"), (42, False))
        self.assertEqual(parse_battery("batt=42"), (42, None))

    def test_parse_battery_clamps_and_rejects(self):
        self.assertEqual(parse_battery("batt=200"), (100, None))
        self.assertEqual(parse_battery("batt=-5"), (0, None))
        self.assertIsNone(parse_battery("batt=abc"))
        self.assertIsNone(parse_battery("batt="))
        self.assertIsNone(parse_battery(""))
        self.assertIsNone(parse_battery("foo=1"))

    def test_battery_icon_draws_outline_fill_and_text(self):
        img = Image.new("L", (120, 40), 255)
        _draw_battery_indicator(ImageDraw.Draw(img), 115, 20, 50, False)
        self.assertEqual(img.getpixel((115 - 41, 20)), 80)  # icon outline
        # fill area left of the icon's centre is grey, text to its left is dark
        self.assertEqual(img.getpixel((115 - 41 + 8, 20)), 80)
        text_pixels = [
            img.getpixel((x, y))
            for x in range(5, 62) for y in range(5, 35)
        ]
        self.assertTrue(all(v < 255 for v in [min(text_pixels)]))

    def test_battery_charging_adds_bolt(self):
        base = Image.new("L", (120, 40), 255)
        chg = Image.new("L", (120, 40), 255)
        for img, chg_flag in ((base, False), (chg, True)):
            _draw_battery_indicator(ImageDraw.Draw(img), 115, 20, 80, chg_flag)
        diffs = tuple(
            a != b
            for a, b in zip(base.getdata(), chg.getdata())
        )
        self.assertTrue(any(diffs))

    def test_render_png_accepts_battery(self):
        data = render_png(synthetic_forecast(), battery=(73, True))
        self.assertEqual(png_size(data), (600, 800))
        self.assertTrue(png_is_grayscale(data))


class TestSymbols(unittest.TestCase):
    def test_known_code(self):
        self.assertEqual(symbol_label(5), "bedeckt")

    def test_unknown_and_none(self):
        self.assertEqual(symbol_label(99), "Symbol 99")
        self.assertEqual(symbol_label(None), "?")


NOW = datetime(2026, 12, 2, 10, 0, tzinfo=LOCAL)  # Wed, 2 Dec 2026 local


def ev(day, hour=None, text="Termin"):
    minute = hour * 60 if hour is not None else None
    return Event(date(2026, 12, day), minute, text)


class TestEventParsing(unittest.TestCase):
    def test_timed_event(self):
        e, err = parse_line("2026-02-05 14:30 Zahnarzt")
        self.assertIsNone(err)
        self.assertEqual((e.date, e.minute, e.text),
                         (date(2026, 2, 5), 14 * 60 + 30, "Zahnarzt"))
        self.assertEqual(e.time_label(), "14:30")

    def test_all_day_event(self):
        e, err = parse_line("  2026-02-06 Gartenmarkt  ")
        self.assertIsNone(err)
        self.assertIsNone(e.minute)
        self.assertIsNone(e.time_label())
        self.assertEqual(e.text, "Gartenmarkt")

    def test_invalid_lines(self):
        for line in ("05.02.2026 Zahnarzt", "2026-13-40 x", "2026-02-05",
                     "2026-02-05 25:00 x", "2026-02-05 14:61 x"):
            e, err = parse_line(line)
            self.assertIsNone(e, line)
            self.assertTrue(err, line)

    def test_load_events_sorts_all_day_first_and_skips_comments(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8",
        ) as fh:
            fh.write(
                "# comment\n\n"
                "2026-02-05 09:00 Frühtermin\n"
                "2026-02-05 Ganztag\n"
                "2026-02-05 14:00 Nachmittag\n"
                "Müll kein Datum\n"
            )
            path = fh.name
        try:
            events, warnings = load_events(path)
            self.assertEqual([e.text for e in events],
                             ["Ganztag", "Frühtermin", "Nachmittag"])
            self.assertEqual(len(warnings), 1)
            self.assertIn("line 6", warnings[0])
        finally:
            os.unlink(path)

    def test_missing_file_creates_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.txt")
            events, warnings = load_events(path)
            self.assertEqual((events, warnings), ([], []))
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as fh:
                self.assertIn("JJJJ-MM-TT", fh.read())

    def test_unreadable_file_yields_warning_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            events, warnings = load_events(tmp)  # a directory: unreadable
            self.assertEqual(events, [])
            self.assertTrue(warnings)


class TestCalendarAdd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "events.txt")
        self.cal = Calendar(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        with open(self.path, encoding="utf-8") as fh:
            return fh.read()

    def test_appends_timed_and_all_day_lines(self):
        self.cal.add(date(2026, 12, 5), 9 * 60 + 5, "Zahnarzt")
        self.cal.add(date(2026, 12, 6), None, "Gartenmarkt")
        self.assertEqual(self.read(),
                         "2026-12-05 09:05 Zahnarzt\n2026-12-06 Gartenmarkt\n")
        self.assertEqual([e.text for e in self.cal.refresh()],
                         ["Zahnarzt", "Gartenmarkt"])

    def test_keeps_existing_content_without_trailing_newline(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("# header\n2026-12-01 Alt")
        self.cal.add(date(2026, 12, 5), None, "Neu")
        self.assertEqual(self.read(),
                         "# header\n2026-12-01 Alt\n2026-12-05 Neu\n")

    def test_text_is_collapsed_to_one_line(self):
        ev = self.cal.add(date(2026, 12, 5), None, "  Zahn\r\narzt \t x ")
        self.assertEqual(ev.text, "Zahn arzt x")
        self.assertEqual(self.read(), "2026-12-05 Zahn arzt x\n")

    def test_rejects_empty_text(self):
        for text in ("", "  \n "):
            with self.assertRaises(ValueError):
                self.cal.add(date(2026, 12, 5), None, text)
        self.assertFalse(os.path.exists(self.path))

    def test_caps_text_length(self):
        ev = self.cal.add(date(2026, 12, 5), None, "x" * 500)
        self.assertEqual(len(ev.text), MAX_TEXT)


class TestCalendarRemove(unittest.TestCase):
    CONTENT = (
        "# header\n"
        "\n"
        "2026-12-05  9:05 Zahnarzt \n"
        "Müll kein Datum\n"
        "2026-12-06 Gartenmarkt\n"
        "2026-12-06 Gartenmarkt\n"
        "2026-12-07 10:00 Sport\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "events.txt")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(self.CONTENT)
        self.cal = Calendar(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        with open(self.path, encoding="utf-8") as fh:
            return fh.read()

    def test_removes_timed_line_despite_whitespace_and_keeps_the_rest(self):
        ev = self.cal.remove(date(2026, 12, 5), 9 * 60 + 5, "Zahnarzt")
        self.assertEqual(ev.text, "Zahnarzt")
        self.assertEqual(self.read(), self.CONTENT.replace(
            "2026-12-05  9:05 Zahnarzt \n", ""))

    def test_removes_only_first_of_identical_all_day_lines(self):
        self.cal.remove(date(2026, 12, 6), None, "Gartenmarkt")
        self.assertEqual(self.read(), self.CONTENT.replace(
            "2026-12-06 Gartenmarkt\n", "", 1))
        self.assertEqual([e.text for e in self.cal.refresh()],
                         ["Zahnarzt", "Gartenmarkt", "Sport"])

    def test_no_match_raises_and_leaves_file_unchanged(self):
        for d, minute, text in ((date(2026, 12, 7), None, "Sport"),
                                (date(2026, 12, 7), 11 * 60, "Sport"),
                                (date(2026, 12, 8), 10 * 60, "Sport"),
                                (date(2026, 12, 7), 10 * 60, "sport")):
            with self.assertRaises(ValueError):
                self.cal.remove(d, minute, text)
        self.assertEqual(self.read(), self.CONTENT)

    def test_missing_file_is_not_found(self):
        os.unlink(self.path)
        with self.assertRaises(ValueError):
            self.cal.remove(date(2026, 12, 7), 10 * 60, "Sport")


class TestBucketing(unittest.TestCase):
    def test_bucket_splits_relative_to_now(self):
        events = [
            ev(1),                     # before today -> dropped
            ev(2, 8),                  # today, past at 10:00
            ev(2, 15),                 # today, upcoming
            ev(3, 9),                  # tomorrow
            ev(5),                     # later
        ]
        today, tomorrow, later = bucket(events, NOW)
        self.assertEqual([e.text for e in today], ["Termin", "Termin"])
        self.assertEqual(len(tomorrow), 1)
        self.assertEqual([e.date for e in later], [date(2026, 12, 5)])

    def test_is_past(self):
        self.assertTrue(ev(2, 8).is_past(NOW))
        self.assertFalse(ev(2, 15).is_past(NOW))
        self.assertFalse(ev(2).is_past(NOW))  # all-day today: not past
        self.assertTrue(ev(1).is_past(NOW))   # yesterday


class TestBatteryEvents(unittest.TestCase):
    TODAY = date(2026, 12, 2)

    def assert_reminder_on(self, battery, day):
        events = battery_events(battery, self.TODAY)
        self.assertEqual([(e.date, e.minute, e.text) for e in events],
                         [(day, None, "Akku laden")])

    def test_below_21_is_today(self):
        self.assert_reminder_on((20, False), self.TODAY)
        self.assert_reminder_on((0, None), self.TODAY)

    def test_below_30_is_tomorrow(self):
        tomorrow = self.TODAY + timedelta(days=1)
        self.assert_reminder_on((21, False), tomorrow)
        self.assert_reminder_on((29, None), tomorrow)

    def test_no_reminder_when_full_enough_or_unknown(self):
        self.assertEqual(battery_events((30, False), self.TODAY), [])
        self.assertEqual(battery_events(None, self.TODAY), [])

    def test_no_reminder_while_charging(self):
        self.assertEqual(battery_events((10, True), self.TODAY), [])

    def test_below_10_is_urgent(self):
        self.assertTrue(battery_events((9, False), self.TODAY)[0].urgent)
        self.assertFalse(battery_events((10, False), self.TODAY)[0].urgent)
        self.assertFalse(battery_events((25, False), self.TODAY)[0].urgent)


class TestHeader(unittest.TestCase):
    def test_date_label_uses_german_weekday(self):
        self.assertEqual(_date_label(NOW), "Mittwoch, 02.12.")

    def test_time_sits_left_of_battery(self):
        batt = Image.new("L", (300, 40), 255)
        batt_left = _draw_battery_indicator(ImageDraw.Draw(batt), 295, 20, 50, False)
        status = Image.new("L", (300, 40), 255)
        _draw_status(ImageDraw.Draw(status), NOW, (50, False), 295, 20)
        time_box = ImageChops.difference(batt, status).getbbox()
        self.assertIsNotNone(time_box)
        self.assertLess(time_box[2], batt_left)

    def test_header_rule_sits_at_page_header_height(self):
        data = render_png(synthetic_forecast())
        # undo the 90° CW rotation back to the 800x600 landscape canvas
        img = Image.open(io.BytesIO(data)).transpose(Image.Transpose.ROTATE_90)
        self.assertEqual(img.getpixel((5, 52)), LINE)
        self.assertEqual(img.getpixel((5, 44)), 255)

    def test_time_is_flush_right_without_battery(self):
        img = Image.new("L", (300, 40), 255)
        _draw_status(ImageDraw.Draw(img), NOW, None, 295, 20)
        box = ImageChops.invert(img).getbbox()
        self.assertIsNotNone(box)
        self.assertGreater(box[2], 285)


class TestCalendarRender(unittest.TestCase):
    BOX = (300, 0, 770, 400)  # the reserved top-right area

    def render(self, events, now=NOW):
        img = Image.new("L", (800, 600), 255)
        render_calendar(ImageDraw.Draw(img), self.BOX, events, now)
        return img

    def test_rows_have_no_today_header_but_later_header(self):
        today, tomorrow, later = ev(2, 15, "A"), ev(3, None, "B"), ev(10, None, "C")
        rows = _calendar_rows([today, tomorrow, later], NOW)
        self.assertEqual(
            [(kind, p if kind == "header" else p.text) for kind, p, _ in rows],
            [("card", "A"), ("header", "Morgen"), ("card", "B"),
             ("header", "Später"), ("later", "C")],
        )

    def test_upcoming_card_has_border(self):
        img = self.render([ev(3, 9, "Frühstück")])  # tomorrow
        # first card row: x = 300+14, y = 8+44, centred vertically
        self.assertEqual(img.getpixel((314, 80)), LINE)

    def test_rows_style_today_upcoming_past_and_tomorrow(self):
        rows = _calendar_rows([ev(2, 8), ev(2, 15), ev(3, 9)], NOW)
        self.assertEqual([kind for kind, _, _ in rows],
                         ["past", "card", "header", "card"])
        self.assertEqual([style for _, _, style in rows],
                         [None, "today", None, None])

    def test_urgent_event_gets_alert_style(self):
        urgent = Event(date(2026, 12, 2), None, "Akku laden", urgent=True)
        rows = _calendar_rows([urgent, ev(2, 15)], NOW)
        self.assertEqual([style for _, _, style in rows], ["alert", "today"])

    def test_alert_card_is_solid_black(self):
        urgent = Event(date(2026, 12, 2), None, "Akku laden", urgent=True)
        img = self.render([urgent])
        self.assertEqual(img.getpixel((318, 12)), 0)  # filled, not tinted

    def test_past_event_is_a_compact_row(self):
        img = self.render([ev(2, 8, "Vorbei"), ev(2, 15, "Frühstück")])
        # the past row is 34 px; the upcoming card starts right below it
        self.assertEqual(img.getpixel((318, 8 + 34 + 10)), TODAY_FILL)
        self.assertEqual(img.getpixel((318, 20)), 255)  # no card behind it

    def test_today_upcoming_card_is_tinted(self):
        img = self.render([ev(2, 15, "Frühstück")])
        self.assertEqual(img.getpixel((318, 36)), TODAY_FILL)
        self.assertLess(TODAY_FILL, 255)
        self.assertGreater(TODAY_FILL, LINE)  # lighter than the outlines

    def test_tomorrow_card_stays_outlined(self):
        img = self.render([ev(3, 9, "Frühstück")])
        self.assertEqual(img.getpixel((314, 80)), LINE)
        self.assertEqual(img.getpixel((318, 80)), 255)  # white interior

    def test_past_card_is_deemphasized(self):
        # today's cards start at the top, no header: y = 8 .. 8+56
        upcoming = self.render([ev(2, 15, "Frühstück")])
        self.assertEqual(upcoming.getpixel((314, 36)), TODAY_FILL)
        past = self.render([ev(2, 8, "Frühstück")])
        self.assertEqual(past.getpixel((314, 36)), 255)  # no border

    def test_qr_space_is_reserved(self):
        img = self.render([])
        # QR box: right-8-96 .. right-8, bottom-8-96 .. bottom-8
        self.assertEqual(img.getpixel((667, 344)), LIGHT_GREY)
        img2 = self.render([ev(2, 8), ev(2, 9), ev(2, 10), ev(3, 9), ev(4)])
        self.assertEqual(img2.getpixel((667, 344)), LIGHT_GREY)

    def test_qr_code_fills_reserved_corner(self):
        img = Image.new("L", (800, 600), 255)
        render_calendar(ImageDraw.Draw(img), self.BOX, [], NOW,
                        qr_url="http://192.168.0.13:8000/events")
        corner = img.crop((666, 296, 762, 392))  # the CAL_QR square
        self.assertEqual(set(corner.getdata()), {0, 255})  # pure modules
        self.assertGreater(list(corner.getdata()).count(0), 1000)
        # quiet zone: the square's border stays white
        self.assertEqual(img.getpixel((667, 344)), 255)

    def test_qr_code_falls_back_to_placeholder_without_library(self):
        img = Image.new("L", (800, 600), 255)
        with mock.patch("slide.qrcode", None):
            render_calendar(ImageDraw.Draw(img), self.BOX, [], NOW,
                            qr_url="http://x/events")
        self.assertEqual(img.getpixel((667, 344)), LIGHT_GREY)

    def test_overflow_is_dropped_silently(self):
        many = [ev(2, h) for h in range(11, 23)]  # all still upcoming
        fitting = many[:6]  # 6 cards of 48+8 px fit the 400 px box
        self.assertEqual(list(self.render(many).getdata()),
                         list(self.render(fitting).getdata()))
        self.assertNotEqual(list(self.render(many[:5]).getdata()),
                            list(self.render(fitting).getdata()))

    def test_long_title_wraps_inside_the_card(self):
        long = "Sport mit einem ziemlich langen Titel der umbricht"
        img = self.render([ev(2, 15, long)])
        self.assertNotEqual(list(img.getdata()),
                            list(self.render([ev(2, 15, "Sport")]).getdata()))
        # nothing below the 48 px card (y = 8 .. 56)
        below = img.crop((300, 8 + 48 + 2, 770, 290))  # above the QR box
        self.assertEqual(set(below.getdata()), {255})

    def test_later_events_show_date_not_time(self):
        img = self.render([ev(10, 9, "Später")])
        # nothing crashed; some dark text present in the box
        region = img.crop((314, 0, 770, 400))
        self.assertLess(min(region.getdata()), 100)

    def test_render_png_with_events(self):
        data = render_png(synthetic_forecast(),
                                   events=[ev(2, 15), ev(3), ev(10)])
        self.assertEqual(png_size(data), (600, 800))
        self.assertTrue(png_is_grayscale(data))
        # differs from the render without events
        self.assertNotEqual(data, render_png(synthetic_forecast()))


class TestSlideCacheWithEvents(unittest.TestCase):
    def test_event_file_change_rerenders_without_refetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("2026-02-05 14:30 Zahnarzt\n")
            cal = Calendar(path)
            slide = Dashboard("T", 48.0, 14.0, ttl_s=3600, calendar=cal)
            with mock.patch("server.Forecast") as fc:
                fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
                first = slide.current(None)
                slide.current(None)
                self.assertEqual(fc.fetch.call_count, 1)  # cached
                # the edit is picked up from the cached forecast,
                # no second API hit
                tomorrow = (date.today() + timedelta(days=1)).isoformat()
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(f"{tomorrow} Gartenmarkt\n")
                second = slide.current(None)
                self.assertEqual(fc.fetch.call_count, 1)
                self.assertNotEqual(first, second)

    def test_battery_reminder_is_rendered_but_not_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.txt")
            today = date.today()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"{today.isoformat()} 09:00 Zahnarzt\n")
            cal = Calendar(path)
            slide = Dashboard("T", 48.0, 14.0, ttl_s=3600, calendar=cal)
            with mock.patch("server.Forecast") as fc, \
                    mock.patch("server.render_png", return_value=b"png") as r:
                fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
                slide.current((15, False))
            rendered = r.call_args.kwargs["events"]
            self.assertEqual([(e.date, e.text) for e in rendered],
                             [(today, "Akku laden"), (today, "Zahnarzt")])
            self.assertEqual([e.text for e in cal.events], ["Zahnarzt"])

    def test_battery_change_rerenders_without_refetch(self):
        slide = Dashboard("T", 48.0, 14.0, ttl_s=3600)
        with mock.patch("server.Forecast") as fc:
            fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
            first = slide.current((80, False))
            second = slide.current((40, False))
            self.assertEqual(fc.fetch.call_count, 1)
            self.assertNotEqual(first, second)

    def test_forecast_refetched_after_ttl_despite_rerenders(self):
        ttl, t0 = 3600, 1_800_000_000
        slide = Dashboard("T", 48.0, 14.0, ttl_s=ttl)
        with mock.patch("server.Forecast") as fc, \
                mock.patch("server.time.time") as now:
            fc.fetch.return_value = synthetic_forecast(
                datetime.fromtimestamp(t0, UTC))
            now.return_value = t0
            slide.current((80, False))
            now.return_value = t0 + 0.9 * ttl
            slide.current((40, False))
            now.return_value = t0 + 1.1 * ttl
            slide.current((40, False))
            self.assertEqual(fc.fetch.call_count, 2)


class TestEventPage(unittest.TestCase):
    """The add-event page, against a real server on an ephemeral port."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "events.txt")
        self.dash = Dashboard("T", 48.0, 14.0, calendar=Calendar(self.path))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), DashHandler)
        self.httpd.dashboard = self.dash
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.httpd.server_address)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        conn.close()
        return resp, data

    def post(self, form):
        return self.request(
            "POST", "/events", body=urlencode(form),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def file_text(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def test_form_is_mobile_friendly(self):
        resp, body = self.request("GET", "/events")
        self.assertEqual(resp.status, 200)
        self.assertIn("text/html", resp.getheader("Content-Type"))
        self.assertIn('name="viewport"', body)
        self.assertIn('method="post"', body)
        for field in ('type="date"', 'type="time"', 'name="text"'):
            self.assertIn(field, body)
        self.assertIn(date.today().isoformat(), body)  # date defaults to today

    def test_post_appends_event_and_redirects(self):
        resp, _ = self.post({"date": "2026-12-24", "time": "18:00",
                             "text": "Bescherung"})
        self.assertEqual(resp.status, 303)
        self.assertEqual(resp.getheader("Location"), "/events?ok=1")
        self.assertEqual(self.file_text(), "2026-12-24 18:00 Bescherung\n")
        self.post({"date": "2026-12-25", "time": "", "text": "Feiertag"})
        self.assertIn("2026-12-25 Feiertag\n", self.file_text())

    def test_confirmation_and_upcoming_events_are_shown(self):
        tomorrow = date.today() + timedelta(days=1)
        self.post({"date": tomorrow.isoformat(), "text": "Kino <3"})
        _, body = self.request("GET", "/events?ok=1")
        self.assertIn("gespeichert", body)
        self.assertIn("Kino &lt;3", body)

    def test_invalid_input_is_rejected(self):
        for form in ({"date": "2026-12-24", "text": " "},
                     {"date": "24.12.2026", "text": "x"},
                     {"date": "2026-12-24", "time": "25:00", "text": "x"},
                     {"text": "x"}):
            resp, body = self.post(form)
            self.assertEqual(resp.status, 400, form)
            self.assertIn('name="viewport"', body)
        self.assertNotIn("2026", self.file_text())

    def delete(self, form):
        return self.request(
            "POST", "/events/delete", body=urlencode(form),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def test_upcoming_events_have_confirmed_delete_forms(self):
        tomorrow = date.today() + timedelta(days=1)
        self.post({"date": tomorrow.isoformat(), "time": "09:30",
                   "text": "Kino <3"})
        _, body = self.request("GET", "/events")
        self.assertIn('action="/events/delete"', body)
        self.assertIn("confirm(", body)
        self.assertIn(f'type="hidden" name="date" value="{tomorrow}"', body)
        self.assertIn('type="hidden" name="time" value="09:30"', body)
        self.assertIn('type="hidden" name="text" value="Kino &lt;3"', body)

    def test_delete_removes_event_and_redirects(self):
        self.post({"date": "2026-12-24", "time": "18:00", "text": "Bescherung"})
        self.post({"date": "2026-12-25", "text": "Feiertag"})
        resp, _ = self.delete({"date": "2026-12-24", "time": "18:00",
                               "text": "Bescherung"})
        self.assertEqual(resp.status, 303)
        self.assertEqual(resp.getheader("Location"), "/events?deleted=1")
        self.assertEqual(self.file_text(), "2026-12-25 Feiertag\n")
        self.delete({"date": "2026-12-25", "time": "", "text": "Feiertag"})
        self.assertEqual(self.file_text(), "")
        _, body = self.request("GET", "/events?deleted=1")
        self.assertIn("gelöscht", body)

    def test_delete_unknown_event_is_404(self):
        self.post({"date": "2026-12-24", "text": "Bescherung"})
        resp, body = self.delete({"date": "2026-12-24", "text": "Anderes"})
        self.assertEqual(resp.status, 404)
        self.assertIn("nicht gefunden", body)
        self.assertEqual(self.file_text(), "2026-12-24 Bescherung\n")

    def test_delete_invalid_input_is_400(self):
        for form in ({"date": "24.12.2026", "text": "x"},
                     {"date": "2026-12-24", "time": "25:00", "text": "x"}):
            resp, _ = self.delete(form)
            self.assertEqual(resp.status, 400, form)

    def test_dashboard_qr_points_to_event_page_via_host(self):
        self.dash.current = mock.Mock(return_value=b"png")
        self.dash.forecast = synthetic_forecast()  # read by the log line
        self.request("GET", "/dashboard.png?batt=50",
                     headers={"Host": "192.168.0.13:8000"})
        self.dash.current.assert_called_once_with(
            (50, None), "http://192.168.0.13:8000/events")


if __name__ == "__main__":
    unittest.main()
