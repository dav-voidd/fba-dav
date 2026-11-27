import tempfile
import unittest
from pathlib import Path

from tiktok_downloader.products import excel


class FuseSplitTest(unittest.TestCase):
    def test_round_trip(self):
        folder = Path(tempfile.mkdtemp())
        ic, dt = folder / "NOV27IC.xlsx", folder / "NOV27DT.xlsx"
        excel.build(["https://s.shopee.ph/a", "https://s.shopee.ph/b"], ["NOV27ICfan1SHOP", "NOV27ICfan2SHOP"], ic)
        excel.build(["https://s.shopee.ph/c"], ["NOV27DTbag1"], dt)
        fused, total = excel.fuse([ic, dt], folder)
        self.assertEqual((fused.name, total), ("NOV27IC+DT.xlsx", 3))
        parts = excel.split(fused, folder)
        self.assertEqual({k: n for k, (_p, n) in parts.items()}, {"IC": 2, "DT": 1})
        self.assertEqual(excel.read_rows(parts["DT"][0]), [("https://s.shopee.ph/c", "NOV27DTbag1")])

    def test_code(self):
        self.assertEqual(excel.code_of("NOV27ICmosquitoincense1SORASHOP"), "IC")
        self.assertEqual(excel.code_of("Original Link *"), "")


if __name__ == "__main__":
    unittest.main()
