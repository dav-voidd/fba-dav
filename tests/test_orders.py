import unittest

from tiktok_downloader.products import orders

LIST = """APPLIANCEFAMILY
https://shopee.ph/product/1781020829/44660236192/

SALLYBEAUTYPH
https://shopee.ph/product/1747729983/53018058369/

https://shopee.ph/product/1921629997/26697113724/
2 vids each for IC

HEFANG (FINDITO):
https://shopee.ph/product/581105225/43358697179/
https://shopee.ph/product/581105225/43358697179/
1 video each for IC

Jack (HOMENEST)
https://s.shopee.ph/AKcQFkMUmQ
For IC 3 videos each
"""


class OrdersTest(unittest.TestCase):
    def test_parse(self):
        items = orders.parse(LIST)
        self.assertEqual([i.shop for i in items],
                         ["APPLIANCEFAMILY", "SALLYBEAUTYPH", "", "FINDITO", "FINDITO", "HOMENEST"])
        self.assertEqual([i.videos for i in items], [2, 2, 2, 1, 1, 3])
        self.assertEqual([i.duplicate for i in items], [False, False, False, False, True, False])

    def test_title(self):
        self.assertEqual(orders.clean_title("Buy Rice Cooker 1L | Shopee Philippines"), "Rice Cooker 1L")


if __name__ == "__main__":
    unittest.main()
