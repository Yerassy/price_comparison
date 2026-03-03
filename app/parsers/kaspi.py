import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

import httpx


class KaspiParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.search_url = "https://kaspi.kz/shop/search/"
        self.default_category_url = "https://kaspi.kz/shop/c/categories/"
        self.last_attempts: List[Dict[str, Any]] = []
        self.last_errors: List[str] = []
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        }

    @staticmethod
    def _extract_braced_object(text: str, start_index: int) -> Optional[str]:
        in_string = False
        escape = False
        depth = 0
        start_obj = -1

        for i in range(start_index, len(text)):
            ch = text[i]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue

            if ch == '"':
                in_string = True
            elif ch == "{":
                if depth == 0:
                    start_obj = i
                depth += 1
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and start_obj != -1:
                        return text[start_obj : i + 1]

        return None

    def _extract_cards_from_product_data(self, html: str) -> List[Dict[str, Any]]:
        markers = ["productListData:", '"productListData":']
        for marker in markers:
            idx = html.find(marker)
            if idx == -1:
                continue
            brace_start = html.find("{", idx)
            if brace_start == -1:
                continue
            payload = self._extract_braced_object(html, brace_start)
            if not payload:
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            cards = data.get("cards", []) or []
            if cards:
                return cards
        return []

    def _extract_cards_from_jsonld(self, html: str) -> List[Dict[str, Any]]:
        scripts = re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        cards: List[Dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return

            node_type = str(node.get("@type", "")).lower()
            if "product" in node_type:
                offers = node.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                price = offers.get("price") or node.get("price")
                cards.append(
                    {
                        "id": node.get("sku") or node.get("productID"),
                        "title": node.get("name"),
                        "brand": (node.get("brand") or {}).get("name")
                        if isinstance(node.get("brand"), dict)
                        else node.get("brand"),
                        "unitSalePrice": price,
                        "rating": (node.get("aggregateRating") or {}).get("ratingValue"),
                        "reviewsQuantity": (node.get("aggregateRating") or {}).get("reviewCount"),
                        "shopLink": node.get("url") or "",
                    }
                )

            for value in node.values():
                walk(value)

        for raw in scripts:
            try:
                payload = json.loads(raw.strip())
            except json.JSONDecodeError:
                continue
            walk(payload)

        return cards

    def _extract_cards(self, html: str) -> List[Dict[str, Any]]:
        cards = self._extract_cards_from_product_data(html)
        if cards:
            return cards
        return self._extract_cards_from_jsonld(html)

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        if query:
            url = f"{self.search_url}?text={quote_plus(query)}&page={page}"
        else:
            url = f"{self.default_category_url}?page={page}"

        try:
            response = httpx.get(
                url,
                headers=self.headers,
                timeout=self.timeout_s,
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            self.last_errors.append(str(exc))
            return []

        self.last_attempts.append({"url": str(response.request.url), "status_code": response.status_code})
        if response.status_code != 200:
            self.last_errors.append(f"Kaspi status {response.status_code} for {response.request.url}")
            return []

        cards = self._extract_cards(response.text)
        if not cards:
            self.last_errors.append("Kaspi: cards not found in productListData/jsonld")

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
        self.last_errors = []
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            products = self.parse_page(page=page, query=query)
            all_products.extend(products)
        return all_products
