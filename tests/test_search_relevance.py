import unittest

from app.services.search_relevance import filter_marketplace_items, split_query_tokens


class SearchRelevanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.offers = [
            {"name": "Apple iPhone 16 128GB Black", "price": 449990, "link": ""},
            {"name": "Чехол для Apple iPhone 16", "price": 4990, "link": ""},
            {"name": "Телевизор LG OLED C4 55 дюйм", "price": 699990, "link": ""},
            {"name": "Ноутбук Apple MacBook Air M2", "price": 489990, "link": ""},
            {"name": "Холодильник Samsung RB33B", "price": 299990, "link": ""},
            {"name": "Игровая консоль Sony PlayStation 5 Slim", "price": 319990, "link": ""},
        ]

    def names_for(self, query: str) -> list[str]:
        return [item["name"] for item in filter_marketplace_items(self.offers, query=query)]

    def test_phone_query_excludes_accessories(self) -> None:
        names = self.names_for("iPhone 16")
        self.assertIn("Apple iPhone 16 128GB Black", names)
        self.assertNotIn("Чехол для Apple iPhone 16", names)

    def test_accessory_query_excludes_phone(self) -> None:
        names = self.names_for("чехол айфон 16")
        self.assertEqual(names, ["Чехол для Apple iPhone 16"])

    def test_generic_categories_match(self) -> None:
        self.assertEqual(self.names_for("телевизор lg c4 55"), ["Телевизор LG OLED C4 55 дюйм"])
        self.assertEqual(self.names_for("макбук air"), ["Ноутбук Apple MacBook Air M2"])
        self.assertEqual(self.names_for("samsung холодильник"), ["Холодильник Samsung RB33B"])
        self.assertEqual(self.names_for("плейстейшн 5"), ["Игровая консоль Sony PlayStation 5 Slim"])

    def test_query_tokens_include_aliases(self) -> None:
        tokens = split_query_tokens("макбук эйр")
        self.assertIn("макбук", tokens)
        self.assertIn("macbook", tokens)
        self.assertIn("air", tokens)


if __name__ == "__main__":
    unittest.main()
