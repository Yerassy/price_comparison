import os
import html as html_lib
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urljoin

import httpx
from app.services.query_utils import normalize_query_text, query_variants, split_query_tokens, transliterate_ru_to_lat
from app.services.search_relevance import filter_marketplace_items


class TechnodomParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.base_site_url = "https://www.technodom.kz"
        self.parser_mode = os.getenv("TECHNODOM_PARSER_MODE", os.getenv("PARSER_MODE", "auto")).lower()
        self.last_attempts: List[Dict[str, Any]] = []
        self.last_errors: List[str] = []
        self.last_debug: Dict[str, Any] = {}
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": self.base_site_url + "/",
        }

    @staticmethod
    def _clean_text(value: str) -> str:
        text = html_lib.unescape(value or "")
        text = re.sub(r"<[^>]+>", " ", text)
        text = text.replace("\xa0", " ")
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _to_price(value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        raw = str(value).replace("\xa0", " ").replace(" ", "")
        raw = re.sub(r"[^\d.]", "", raw)
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    @staticmethod
    def _normalize_query_text(value: str) -> str:
        return normalize_query_text(value)

    @classmethod
    def _transliterate_ru_to_lat(cls, value: str) -> str:
        return transliterate_ru_to_lat(value)

    @classmethod
    def _query_variants(cls, query: str) -> List[str]:
        return query_variants(query)

    @classmethod
    def _split_tokens(cls, query: str) -> List[str]:
        return split_query_tokens(query)

    @staticmethod
    def _token_present(haystack: str, token: str) -> bool:
        if token.isdigit():
            return re.search(rf"(?<!\d){re.escape(token)}(?!\d)", haystack) is not None
        return re.search(rf"\b{re.escape(token.lower())}\b", haystack) is not None

    def _relevance_score(self, item: Dict[str, Any], tokens: List[str]) -> int:
        text = f"{item.get('name', '')} {item.get('link', '')}".lower()
        normalized = re.sub(r"[^a-z0-9а-яё]+", " ", text)
        return sum(1 for token in tokens if self._token_present(normalized, token))

    def _filter_relevant(self, items: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        return filter_marketplace_items(items, query=query, limit=250)

    def _build_search_urls(self, page: int, query: str) -> List[str]:
        p = max(1, int(page))
        q = quote_plus(query)
        return [
            f"{self.base_site_url}/search?recommended_by=instant_search&source=search&recommended_code={q}&r46_search_query={q}&r46_input_query={q}",
            f"{self.base_site_url}/search?recommended_by=instant_search&source=search&recommended_code={q}&r46_search_query={q}&r46_input_query={q}&page={p}",
            f"{self.base_site_url}/search?recommended_by=full_search&recommended_code={q}&source=search_results",
            f"{self.base_site_url}/search?recommended_code={q}&r46_search_query={q}",
            f"{self.base_site_url}/search?recommended_by=instant_search&recommended_code={q}&r46_search_query={q}",
            f"{self.base_site_url}/search?recommended_code={q}&r46_search_query={q}&page={p}",
            f"{self.base_site_url}/search?recommended_by=full_search&recommended_code={q}&source=search_results&page={p}",
            f"{self.base_site_url}/search?q={q}",
            f"{self.base_site_url}/search?q={q}&page={p}",
        ]

    def _extract_products_from_markup(self, html: str) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()
        pattern = re.compile(
            r'<li\b[^>]*data-testid=["\']category-page-list-item["\'][^>]*>(?P<body>.*?)</li>',
            flags=re.IGNORECASE | re.DOTALL,
        )

        for match in pattern.finditer(html):
            chunk = match.group("body")

            href_match = re.search(
                r'<a\b[^>]*class=["\'][^"\']*ProductItem_itemLink[^"\']*["\'][^>]*href=["\'](?P<href>[^"\']+)["\']',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            title_match = re.search(
                r'<p\b[^>]*data-testid=["\']product-title["\'][^>]*>(?P<title>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            price_match = re.search(
                r'<p\b[^>]*data-testid=["\']product-price["\'][^>]*>(?P<price>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            rating_match = re.search(
                r'<p\b[^>]*class=["\'][^"\']*RatingAndReviewsCount_rating[^"\']*["\'][^>]*>(?P<rating>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            reviews_match = re.search(
                r'<p\b[^>]*class=["\'][^"\']*RatingAndReviewsCount_review[^"\']*["\'][^>]*>(?P<reviews>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )

            if not href_match or not title_match or not price_match:
                continue

            link = urljoin(self.base_site_url, html_lib.unescape(href_match.group("href")))
            if link in seen:
                continue
            seen.add(link)

            name = self._clean_text(title_match.group("title"))
            price = self._to_price(self._clean_text(price_match.group("price")))
            rating_text = self._clean_text(rating_match.group("rating")) if rating_match else ""
            reviews_text = self._clean_text(reviews_match.group("reviews")) if reviews_match else ""

            rating = None
            if rating_text:
                try:
                    rating = float(rating_text.replace(",", "."))
                except ValueError:
                    rating = None

            reviews = None
            if reviews_text:
                reviews_digits = re.search(r"\((\d+)\)", reviews_text)
                if reviews_digits:
                    reviews = int(reviews_digits.group(1))
                elif "нет отзыв" in reviews_text.lower():
                    reviews = 0

            external_id_match = re.search(r"-(\d+)(?:\?|$)", link)
            external_id = external_id_match.group(1) if external_id_match else link

            if not name or price is None:
                continue

            products.append(
                {
                    "external_id": external_id,
                    "name": name,
                    "brand": None,
                    "price": price,
                    "rating": rating,
                    "reviews": reviews,
                    "link": link,
                    "marketplace": "Technodom",
                }
            )

        if products:
            return products

        return self._extract_products_from_generic_markup(html)

    def _extract_products_from_generic_markup(self, html: str) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()
        link_iter = re.finditer(
            r'<a\b[^>]*href=["\'](?P<href>/p/[^"\']+)["\'][^>]*>',
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )

        for match in link_iter:
            rel_link = html_lib.unescape(match.group("href"))
            link = urljoin(self.base_site_url, rel_link)
            if link in seen:
                continue
            seen.add(link)

            start = max(0, match.start() - 300)
            end = min(len(html), match.end() + 5000)
            chunk = html[start:end]

            title_match = re.search(
                r'data-testid=["\']product-title["\'][^>]*>(?P<title>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            price_match = re.search(
                r'data-testid=["\']product-price["\'][^>]*>(?P<price>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if not price_match:
                price_match = re.search(r'(\d[\d\s\xa0]{2,})\s*₸', chunk, flags=re.IGNORECASE)

            rating_match = re.search(
                r'RatingAndReviewsCount_rating[^>]*>(?P<rating>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            reviews_match = re.search(
                r'RatingAndReviewsCount_review[^>]*>(?P<reviews>.*?)</p>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )

            name = self._clean_text(title_match.group("title")) if title_match else ""
            price_raw = price_match.group("price") if price_match and "price" in price_match.groupdict() else price_match.group(1) if price_match else ""
            price = self._to_price(self._clean_text(price_raw))
            rating_text = self._clean_text(rating_match.group("rating")) if rating_match else ""
            reviews_text = self._clean_text(reviews_match.group("reviews")) if reviews_match else ""

            rating = None
            if rating_text:
                try:
                    rating = float(rating_text.replace(",", "."))
                except ValueError:
                    rating = None

            reviews = None
            if reviews_text:
                reviews_digits = re.search(r"\((\d+)\)", reviews_text)
                if reviews_digits:
                    reviews = int(reviews_digits.group(1))
                elif "нет отзыв" in reviews_text.lower():
                    reviews = 0

            external_id_match = re.search(r"-(\d+)(?:\?|$)", link)
            external_id = external_id_match.group(1) if external_id_match else link

            if not name or price is None:
                continue

            products.append(
                {
                    "external_id": external_id,
                    "name": name,
                    "brand": None,
                    "price": price,
                    "rating": rating,
                    "reviews": reviews,
                    "link": link,
                    "marketplace": "Technodom",
                }
            )

            if len(products) >= 120:
                break

        return products

    def _parse_via_playwright(self, page: int, query: str) -> List[Dict[str, Any]]:
        if self.parser_mode not in {"playwright", "auto"}:
            return []

        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self.last_errors.append(f"Technodom Playwright unavailable: {exc}")
            return []

        search_url = self._build_search_urls(page=page, query=query)[0]
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent=self.headers["User-Agent"],
                    locale="ru-RU",
                    viewport={"width": 1440, "height": 1600},
                )
                pg = context.new_page()
                pg.goto(search_url, wait_until="domcontentloaded", timeout=int(self.timeout_s * 1000))
                pg.wait_for_timeout(3000)
                try:
                    pg.wait_for_selector('[data-testid="category-page-list-item"]', timeout=8000)
                except Exception:
                    pass

                cards = pg.locator('[data-testid="category-page-list-item"]')
                count = cards.count()
                items: List[Dict[str, Any]] = []
                for i in range(min(count, 120)):
                    card = cards.nth(i)
                    link_el = card.locator('a[href*="/p/"]').first
                    title_el = card.locator('[data-testid="product-title"]').first
                    price_el = card.locator('[data-testid="product-price"]').first
                    if link_el.count() == 0 or title_el.count() == 0 or price_el.count() == 0:
                        continue

                    href = link_el.get_attribute("href") or ""
                    name = (title_el.inner_text() or "").strip()
                    price_text = (price_el.inner_text() or "").strip()
                    raw_price = re.sub(r"[^\d.]", "", price_text.replace("\xa0", " ").replace(" ", ""))
                    try:
                        price = float(raw_price) if raw_price else None
                    except ValueError:
                        price = None
                    if not name or price is None:
                        continue

                    rating = None
                    rating_el = card.locator('[class*="RatingAndReviewsCount_rating"]').first
                    if rating_el.count() > 0:
                        rating_text = (rating_el.inner_text() or "").strip().replace(",", ".")
                        try:
                            rating = float(rating_text)
                        except ValueError:
                            rating = None

                    reviews = None
                    reviews_el = card.locator('[class*="RatingAndReviewsCount_review"]').first
                    if reviews_el.count() > 0:
                        reviews_text = reviews_el.inner_text() or ""
                        m = re.search(r"\((\d+)\)", reviews_text)
                        if m:
                            reviews = int(m.group(1))
                        elif "нет отзыв" in reviews_text.lower():
                            reviews = 0

                    full_link = urljoin(self.base_site_url, href)
                    external_id_match = re.search(r"-(\d+)(?:\?|$)", full_link)
                    external_id = external_id_match.group(1) if external_id_match else full_link
                    items.append(
                        {
                            "external_id": external_id,
                            "name": name,
                            "brand": None,
                            "price": price,
                            "rating": rating,
                            "reviews": reviews,
                            "link": full_link,
                            "marketplace": "Technodom",
                        }
                    )

                self.last_attempts.append({"url": search_url, "status_code": 200, "mode": "playwright"})
                self.last_debug["playwright_cards_count"] = count
                self.last_debug["playwright_url"] = search_url
                browser.close()
                return items
        except Exception as exc:
            self.last_errors.append(f"Technodom Playwright error: {exc}")
            return []

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []

        if self.parser_mode == "playwright":
            playwright_items = self._parse_via_playwright(page=page, query=query)
            if playwright_items:
                filtered = self._filter_relevant(playwright_items, query)
                return filtered or playwright_items
            self.last_errors.append("Technodom parser returned no items in Playwright mode.")
            return []

        query_variants = [re.sub(r"\s+", " ", query).strip()]
        for query_variant in self._query_variants(query):
            if query_variant and query_variant not in query_variants:
                query_variants.append(query_variant)
        with httpx.Client(
            headers=self.headers,
            timeout=self.timeout_s,
            follow_redirects=True,
        ) as client:
            for query_variant in query_variants:
                for url in self._build_search_urls(page=page, query=query_variant):
                    try:
                        resp = client.get(url)
                    except httpx.HTTPError as exc:
                        self.last_attempts.append({"url": url, "error": str(exc)})
                        continue

                    self.last_attempts.append({"url": str(resp.request.url), "status_code": resp.status_code})
                    if resp.status_code != 200:
                        continue

                    self.last_debug = {
                        "content_length": len(resp.text),
                        "url": str(resp.request.url),
                        "snippet": resp.text[:300].replace("\n", " "),
                    }
                    items = self._extract_products_from_markup(resp.text)
                    if items:
                        filtered = self._filter_relevant(items, query)
                        return filtered or items

        if self.parser_mode == "auto":
            playwright_items = self._parse_via_playwright(page=page, query=query)
            if playwright_items:
                filtered = self._filter_relevant(playwright_items, query)
                return filtered or playwright_items

        self.last_errors.append("Technodom parser returned no items for this query/page.")
        return []

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        self.last_errors = []
        self.last_debug = {}
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            all_products.extend(self.parse_page(page=page, query=query))
        return all_products
