import tempfile
import unittest
from pathlib import Path

from tiktok_downloader.models import Product, QueueItem
from tiktok_downloader.products import scan_memory


class ScanMemoryTest(unittest.TestCase):
    def test_remember_and_restore(self):
        folder = Path(tempfile.mkdtemp())
        scan_memory.PATH = folder / "scans.json"
        video = folder / "001_test.mp4"
        video.write_bytes(b"x" * 10)
        item = QueueItem(index=1, url="u", saved_path=str(video))
        item.product = Product("Rice Cooker", "rice cooker", 0.9, shop="HOMENEST")
        scan_memory.remember([item])
        again = QueueItem(index=1, url="u", saved_path=str(video))
        self.assertTrue(scan_memory.restore(again))
        self.assertEqual((again.product.short_name, again.product.shop), ("rice cooker", "HOMENEST"))

    def test_shop_counts(self):
        text = "APPLIANCEFAMILY -4\nSALLYBEAUTYPH - 4\nhttps://s.shopee.ph/x\nPINKSHOP2: 9\n"
        self.assertEqual(scan_memory.parse_shop_counts(text),
                         [("APPLIANCEFAMILY", 4), ("SALLYBEAUTYPH", 4), ("PINKSHOP2", 9)])


if __name__ == "__main__":
    unittest.main()
