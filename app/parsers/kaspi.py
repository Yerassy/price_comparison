import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

import requests


class KaspiParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.search_url = "https://kaspi.kz/shop/search/"
        self.default_category_url = "https://kaspi.kz/shop/c/categories/"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        }

    def _extract_cards(self, html: str) -> List[Dict[str, Any]]:
        patterns = [
            r"productListData:\s*(\{.*?\})\s*,\s*\n",
            r"productListData:\s*(\{.*?\})\s*,\s*filters",
            r'"productListData"\s*:\s*(\{.*?\})\s*,\s*"quickFilters"',
        ]

        payload = None
        for pattern in patterns:
            match = re.search(pattern, html, re.DOTALL)
            if match:
                payload = match.group(1)
                break

        if not payload:
            return []

        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return []

        return data.get("cards", []) or []

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if query:
            url = f"{self.search_url}?text={quote_plus(query)}&page={page}"
        else:
            url = f"{self.default_category_url}?page={page}"

        response = requests.get(url, headers=self.headers, timeout=self.timeout_s)
        if response.status_code != 200:
            return []

        cards = self._extract_cards(response.text)
        products = []

        for card in cards:
            shop_link = card.get("shopLink", "")
            full_link = "https://kaspi.kz" + shop_link if shop_link.startswith("/") else shop_link
            products.append(
                {
                    "external_id": card.get("id"),
                    "name": card.get("title"),
                    "brand": card.get("brand"),
                    "price": card.get("unitSalePrice"),
                    "rating": card.get("rating"),
                    "reviews": card.get("reviewsQuantity"),
                    "link": full_link,
                    "marketplace": "Kaspi",
                }
            )

        return products

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            products = self.parse_page(page=page, query=query)
            all_products.extend(products)
        return all_products
