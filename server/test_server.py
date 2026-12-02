import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.dirname(__file__))
from server import Rotation  # noqa: E402


def tiny_png(path, pixel=0):
    """Write a minimal valid 1x1 8-bit grayscale PNG."""
    idat = zlib.compress(b"\x00" + bytes([pixel]))  # filter byte + one pixel
    crc = lambda chunk: zlib.crc32(chunk) & 0xFFFFFFFF
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + ihdr
        + struct.pack(">I", crc(b"IHDR" + ihdr))
        + struct.pack(">I", len(idat))
        + b"IDAT"
        + idat
        + struct.pack(">I", crc(b"IDAT" + idat))
        + struct.pack(">I", 0)
        + b"IEND"
        + struct.pack(">I", crc(b"IEND"))
    )
    with open(path, "wb") as f:
        f.write(data)


class TestRotation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        for name in ("a.png", "b.png", "c.png"):
            tiny_png(os.path.join(self.dir, name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_dir_serves_none(self):
        empty = tempfile.mkdtemp()
        rot = Rotation(empty, hold_seconds=300)
        path, _ = rot.current()
        self.assertIsNone(path)

    def test_holds_then_advances_in_order(self):
        rot = Rotation(self.dir, hold_seconds=300)
        first, advanced = rot.current()
        self.assertFalse(advanced)  # first call serves slide 1 as-is
        self.assertTrue(first.endswith("a.png"))
        # within the hold window every request returns the same slide
        for _ in range(3):
            path, advanced = rot.current()
            self.assertFalse(advanced)
            self.assertTrue(path.endswith("a.png"))

    def test_advances_after_hold(self):
        rot = Rotation(self.dir, hold_seconds=0)
        seen = [rot.current()[0] for _ in range(6)]
        names = [os.path.basename(p) for p in seen]
        self.assertEqual(names, ["a.png", "b.png", "c.png", "a.png", "b.png", "c.png"])

    def test_single_image_stays(self):
        one = tempfile.mkdtemp()
        tiny_png(os.path.join(one, "only.png"))
        rot = Rotation(one, hold_seconds=0)
        for _ in range(3):
            path, _ = rot.current()
            self.assertTrue(path.endswith("only.png"))

    def test_index_clamps_when_images_shrink(self):
        rot = Rotation(self.dir, hold_seconds=0)
        for _ in range(3):
            rot.current()  # index now wraps fully; remove b.png mid-cycle
        os.remove(os.path.join(self.dir, "b.png"))
        rot.index = 2
        path, _ = rot.current()
        self.assertTrue(path.endswith(("a.png", "c.png")))

    def test_ignores_non_png(self):
        with open(os.path.join(self.dir, "notes.txt"), "w") as f:
            f.write("not an image")
        rot = Rotation(self.dir, hold_seconds=0)
        self.assertEqual(len(rot.list_images()), 3)


if __name__ == "__main__":
    unittest.main()
