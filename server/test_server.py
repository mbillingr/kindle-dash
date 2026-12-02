import io
import struct
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from weather import (  # noqa: E402
    Forecast,
    _draw_battery_indicator,
    render_forecast,
    symbol_label,
)
from server import parse_battery  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402

UTC = timezone.utc


def png_size(data):
    """Return (width, height) of a PNG's IHDR."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def png_is_grayscale(data):
    """Check the IHDR colour type: 0 = grayscale."""
    return data[25] == 0


def synthetic_forecast():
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
    return Forecast("Test", start, timestamps, series)


def render_to_png_bytes(fc, battery=None):
    img = render_forecast(fc, battery=battery)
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


if __name__ == "__main__":
    unittest.main()
