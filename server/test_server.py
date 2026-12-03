import io
import os
import struct
import sys
import tempfile
import unittest
import zlib
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from weather import (  # noqa: E402
    Forecast,
    LIGHT_GREY,
    LINE,
    _draw_battery_indicator,
    render_calendar,
    render_forecast,
    symbol_label,
)
from events import Calendar, Event, bucket, load_events, parse_line  # noqa: E402
from server import WeatherSlide, parse_battery  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402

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
    """Two days of hourly data so both the graph and day rows render."""
    start = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    n = 48
    timestamps = [start + timedelta(hours=i) for i in range(n)]
    series = {
        "2t": [5.0 + i % 10 for i in range(n)],
        "tp": [0.0] * n,
        "tcc": [50.0] * n,
        "sy": [3] * n,
        "10u": [2.0] * n,
        "10v": [0.0] * n,
        "10fg": [8.0] * n,
    }
    return Forecast("Test", fetched_at or start, timestamps, series)


def render_to_png_bytes(fc, battery=None, events=None):
    img = render_forecast(fc, battery=battery, events=events)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestForecastAggregation(unittest.TestCase):
    def test_days_groups_by_local_date(self):
        fc = synthetic_forecast()
        days = fc.days()
        # 12:00 UTC = 13:00 Vienna; 48 h span three local calendar days.
        self.assertEqual(len(days), 3)
        self.assertEqual(days[0]["tmin"], 5.0)
        self.assertEqual(days[0]["tmax"], 14.0)
        self.assertAlmostEqual(days[0]["precip"], 0.0)

    def test_current_and_window_skip_the_past(self):
        fc = synthetic_forecast()
        # fetched_at is 12:00 UTC; pretend "now" is 15:00 UTC.
        with mock.patch("weather.datetime") as dt:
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


class TestRender(unittest.TestCase):
    def test_png_is_600x800_grayscale(self):
        data = render_to_png_bytes(synthetic_forecast())
        self.assertEqual(png_size(data), (600, 800))
        self.assertTrue(png_is_grayscale(data))

    def test_renders_with_no_current_conditions(self):
        fc = synthetic_forecast()
        fc.hours = []  # degenerate: nothing fetched
        data = render_to_png_bytes(fc)
        self.assertEqual(png_size(data), (600, 800))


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

    def test_render_forecast_accepts_battery(self):
        data = render_to_png_bytes(synthetic_forecast(), battery=(73, True))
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


class TestCalendarRender(unittest.TestCase):
    BOX = (300, 0, 770, 400)  # the reserved top-right area

    def render(self, events, now=NOW):
        img = Image.new("L", (800, 600), 255)
        render_calendar(ImageDraw.Draw(img), self.BOX, events, now)
        return img

    def test_upcoming_card_has_border(self):
        img = self.render([ev(3, 9, "Frühstück")])  # tomorrow
        # first card row: x = 300+14, y = 8+44, centred vertically
        self.assertEqual(img.getpixel((314, 80)), LINE)

    def test_past_card_is_deemphasized(self):
        past = self.render([ev(2, 8, "Frühstück")])
        self.assertEqual(past.getpixel((314, 80)), 255)  # no border

    def test_qr_space_is_reserved(self):
        img = self.render([])
        # QR box: right-8-96 .. right-8, bottom-8-96 .. bottom-8
        self.assertEqual(img.getpixel((667, 344)), LIGHT_GREY)
        img2 = self.render([ev(2, 8), ev(2, 9), ev(2, 10), ev(3, 9), ev(4)])
        self.assertEqual(img2.getpixel((667, 344)), LIGHT_GREY)

    def test_overflow_is_summarised(self):
        many = [ev(2, h) for h in range(8, 20)]
        few = [ev(2, 9)]
        self.assertTrue(any(a != b for a, b in
                            zip(self.render(many).getdata(),
                                self.render(few).getdata())))

    def test_later_events_show_date_not_time(self):
        img = self.render([ev(10, 9, "Später")])
        # nothing crashed; some dark text present in the box
        region = img.crop((314, 0, 770, 400))
        self.assertLess(min(region.getdata()), 100)

    def test_render_forecast_with_events(self):
        data = render_to_png_bytes(synthetic_forecast(),
                                   events=[ev(2, 15), ev(3), ev(10)])
        self.assertEqual(png_size(data), (600, 800))
        self.assertTrue(png_is_grayscale(data))
        # differs from the render without events
        self.assertNotEqual(data, render_to_png_bytes(synthetic_forecast()))


class TestSlideCacheWithEvents(unittest.TestCase):
    def test_event_file_change_rerenders_without_refetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("2026-02-05 14:30 Zahnarzt\n")
            cal = Calendar(path)
            slide = WeatherSlide("T", 48.0, 14.0, ttl_s=3600, calendar=cal)
            with mock.patch("server.Forecast") as fc:
                fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
                first, _ = slide.current()
                slide.current()
                self.assertEqual(fc.fetch.call_count, 1)  # cached
                # the edit is picked up from the cached forecast,
                # no second API hit
                tomorrow = (date.today() + timedelta(days=1)).isoformat()
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(f"{tomorrow} Gartenmarkt\n")
                second, _ = slide.current()
                self.assertEqual(fc.fetch.call_count, 1)
                self.assertNotEqual(first, second)

    def test_battery_change_rerenders_without_refetch(self):
        slide = WeatherSlide("T", 48.0, 14.0, ttl_s=3600)
        with mock.patch("server.Forecast") as fc:
            fc.fetch.return_value = synthetic_forecast(datetime.now(UTC))
            first, _ = slide.current((80, False))
            second, _ = slide.current((40, False))
            self.assertEqual(fc.fetch.call_count, 1)
            self.assertNotEqual(first, second)

    def test_forecast_refetched_after_ttl_despite_rerenders(self):
        ttl, t0 = 3600, 1_800_000_000
        slide = WeatherSlide("T", 48.0, 14.0, ttl_s=ttl)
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


if __name__ == "__main__":
    unittest.main()
