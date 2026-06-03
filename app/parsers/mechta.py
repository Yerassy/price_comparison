import html as html_lib
import json
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urljoin

import httpx
from app.services.query_utils import normalize_query_text, query_variants, split_query_tokens, transliterate_ru_to_lat
from app.services.search_relevance import filter_marketplace_items


class MechtaParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.base_site_url = "https://www.mechta.kz"
        self.parser_mode = os.getenv("MECHTA_PARSER_MODE", os.getenv("PARSER_MODE", "auto")).lower()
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
        text = re.sub(r"\s+", " ", text).strip()
        return MechtaParser._fix_mojibake_text(text) or text

    @staticmethod
    def _fix_mojibake_text(value: Optional[str]) -> Optional[str]:
        if not value:
            return value
        text = str(value)
        if "Р" not in text and "С" not in text:
            return text
        try:
            repaired = text.encode("cp1251", errors="strict").decode("utf-8", errors="strict")
        except Exception:
            return text
        repaired_cyr = len(re.findall(r"[А-Яа-яЁё]", repaired))
        source_cyr = len(re.findall(r"[А-Яа-яЁё]", text))
        return repaired if repaired_cyr >= source_cyr else text

    @staticmethod
    def _decode_jsonish_string(value: str) -> str:
        raw = value or ""
        try:
            return json.loads(f'"{raw}"')
        except Exception:
            return html_lib.unescape(raw.replace("\\/", "/"))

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

    def _extract_products_from_json_node(self, node: Any) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()

        def add_candidate(data: Dict[str, Any]) -> None:
            if not isinstance(data, dict):
                return
            name = (
                data.get("name")
                or data.get("title")
                or data.get("productName")
                or data.get("fullName")
                or data.get("seoTitle")
            )
            link = data.get("url") or data.get("link") or data.get("productUrl") or data.get("href")
            price = (
                data.get("price")
                or data.get("finalPrice")
                or data.get("discountPrice")
                or data.get("salePrice")
                or data.get("currentPrice")
                or data.get("minPrice")
            )
            rating = data.get("rating") or data.get("ratingValue")
            reviews = data.get("reviewCount") or data.get("reviews") or data.get("commentsCount")
            external_id = (
                data.get("id")
                or data.get("productId")
                or data.get("product_id")
                or data.get("uuid")
                or data.get("code")
            )

            if isinstance(link, str) and link:
                link = self._decode_jsonish_string(link)
                if link.startswith("/"):
                    link = urljoin(self.base_site_url, link)
            else:
                link = None

            clean_name = self._clean_text(str(name or ""))
            clean_price = self._to_price(price)
            if not clean_name or clean_price is None or not link or "/product/" not in link:
                return

            key = str(external_id or link)
            if key in seen:
                return
            seen.add(key)

            try:
                clean_rating = float(str(rating).replace(",", ".")) if rating not in (None, "") else None
            except ValueError:
                clean_rating = None
            try:
                clean_reviews = int(reviews) if reviews not in (None, "") else None
            except (TypeError, ValueError):
                clean_reviews = None

            products.append(
                {
                    "external_id": key,
                    "name": clean_name,
                    "brand": None,
                    "price": clean_price,
                    "rating": clean_rating,
                    "reviews": clean_reviews,
                    "link": link,
                    "marketplace": "Mechta",
                }
            )

        def walk(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    walk(item)
                return
            if isinstance(value, dict):
                add_candidate(value)
                for child in value.values():
                    walk(child)

        walk(node)
        return products

    def _build_search_urls(self, page: int, query: str) -> List[str]:
        p = max(1, int(page))
        q = quote_plus(query)
        base_urls = [
            f"{self.base_site_url}/search/?q={q}",
            f"{self.base_site_url}/search/?q={q}&page={p}",
            f"{self.base_site_url}/search?q={q}",
            f"{self.base_site_url}/search?q={q}&page={p}",
        ]
        section_urls: List[str] = []
        tokens = set(split_query_tokens(query))
        phone_tokens = {"iphone", "айфон", "смартфон", "смартфоны", "телефон", "телефоны"}
        laptop_tokens = {"macbook", "макбук", "ноутбук", "ноутбуки", "noutbuk", "laptop"}
        if tokens & laptop_tokens:
            section_urls.extend(
                [
                    f"{self.base_site_url}/search/?q={q}&section_id=noutbuki",
                    f"{self.base_site_url}/search/?q={q}&section_id=noutbuki&page={p}",
                    f"{self.base_site_url}/search?q={q}&section_id=noutbuki",
                    f"{self.base_site_url}/search?q={q}&section_id=noutbuki&page={p}",
                ]
            )
        if tokens & phone_tokens:
            section_urls.extend(
                [
                    f"{self.base_site_url}/search/?q={q}&section_id=smartfony",
                    f"{self.base_site_url}/search/?q={q}&section_id=smartfony&page={p}",
                    f"{self.base_site_url}/search?q={q}&section_id=smartfony",
                    f"{self.base_site_url}/search?q={q}&section_id=smartfony&page={p}",
                ]
            )
        return section_urls + base_urls

    def _handle_playwright_overlays(self, page_obj: Any) -> None:
        overlay_actions: List[str] = []

        button_names = [
            "Да",
            "Разрешить",
            "Разрешаю",
            "Разрешить доступ",
            "Подтвердить",
            "Понятно",
            "Хорошо",
            "Закрыть",
            "Нет",
            "Не сейчас",
            "Продолжить",
            "Алматы",
            "Астана",
        ]
        text_selectors = [
            "button:has-text('Да')",
            "button:has-text('Разрешить')",
            "button:has-text('Подтвердить')",
            "button:has-text('Продолжить')",
            "button:has-text('Алматы')",
            "button:has-text('Астана')",
            "[role='button']:has-text('Да')",
            "[role='button']:has-text('Разрешить')",
            "[role='button']:has-text('Алматы')",
            "[role='button']:has-text('Астана')",
            "[data-slot='base']:has-text('Алматы')",
            "[data-slot='base']:has-text('Да')",
        ]

        for selector in text_selectors:
            try:
                locator = page_obj.locator(selector).first
                if locator.count() > 0 and locator.is_visible(timeout=500):
                    locator.click(timeout=1500)
                    overlay_actions.append(selector)
            except Exception:
                continue

        for name in button_names:
            try:
                locator = page_obj.get_by_role("button", name=name).first
                if locator.count() > 0 and locator.is_visible(timeout=500):
                    locator.click(timeout=1500)
                    overlay_actions.append(f"role:{name}")
            except Exception:
                continue

        try:
            page_obj.keyboard.press("Escape")
            overlay_actions.append("escape")
        except Exception:
            pass

        if overlay_actions:
            existing = self.last_debug.get("playwright_overlay_actions", [])
            self.last_debug["playwright_overlay_actions"] = existing + overlay_actions

    def _parse_with_playwright(self, page: int, query: str) -> List[Dict[str, Any]]:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self.last_errors.append(f"Mechta Playwright unavailable: {exc}")
            return []

        target_url = self._build_search_urls(page=page, query=query)[0]
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent=self.headers["User-Agent"],
                    locale="ru-RU",
                    viewport={"width": 1440, "height": 1600},
                )
                page_obj = context.new_page()
                json_responses: List[Dict[str, Any]] = []

                def on_response(response: Any) -> None:
                    try:
                        url = response.url
                        headers = response.headers or {}
                        content_type = headers.get("content-type", "")
                        if "json" not in content_type.lower() and "diginetica" not in url.lower():
                            return
                        text = response.text()
                        payload = json.loads(text)
                        json_responses.append({"url": url, "payload": payload})
                    except Exception:
                        return

                page_obj.on("response", on_response)
                page_obj.goto(target_url, wait_until="domcontentloaded", timeout=int(self.timeout_s * 1000))
                self._handle_playwright_overlays(page_obj)
                try:
                    page_obj.wait_for_selector("li[data-product-id], [item-list-name='Category']", timeout=12000)
                except Exception:
                    pass
                try:
                    page_obj.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                self._handle_playwright_overlays(page_obj)
                page_html = page_obj.content()
                final_url = page_obj.url
                title = page_obj.title()
                item_count = page_obj.locator("li[data-product-id]").count()
                href_count = page_obj.locator("a[href^='/product/']").count()

                # Mechta sometimes responds to direct search URLs with a 403-like shell.
                # Retry through the homepage search form to mimic a user flow.
                title_lower = title.lower()
                needs_interaction_retry = (
                    "403" in title_lower
                    or "страница не найдена" in title_lower
                    or (item_count == 0 and href_count == 0)
                )
                if needs_interaction_retry:
                    home = self.base_site_url + "/"
                    try:
                        page_obj.goto(home, wait_until="domcontentloaded", timeout=int(self.timeout_s * 1000))
                        self._handle_playwright_overlays(page_obj)
                        search_selectors = [
                            "input[type='search']",
                            "input[name='q']",
                            "input[placeholder*='Поиск']",
                            "input[placeholder*='поиск']",
                            "input[placeholder*='Search']",
                        ]
                        search_box = None
                        for selector in search_selectors:
                            locator = page_obj.locator(selector).first
                            try:
                                locator.wait_for(timeout=3000)
                                search_box = locator
                                self.last_debug["playwright_search_selector"] = selector
                                break
                            except Exception:
                                continue

                        if search_box is not None:
                            search_box.click()
                            search_box.fill(query)
                            search_box.press("Enter")
                            try:
                                page_obj.wait_for_load_state("networkidle", timeout=10000)
                            except Exception:
                                pass
                            self._handle_playwright_overlays(page_obj)
                            try:
                                page_obj.wait_for_selector("li[data-product-id], [item-list-name='Category']", timeout=12000)
                            except Exception:
                                pass
                            self._handle_playwright_overlays(page_obj)
                            page_html = page_obj.content()
                            final_url = page_obj.url
                            title = page_obj.title()
                            item_count = page_obj.locator("li[data-product-id]").count()
                            href_count = page_obj.locator("a[href^='/product/']").count()
                            self.last_debug["playwright_interaction_retry"] = True
                    except Exception as exc:
                        self.last_debug["playwright_interaction_error"] = str(exc)
                browser.close()

            self.last_attempts.append({"url": target_url, "status_code": 200, "mode": "playwright"})
            self.last_debug["playwright_url"] = target_url
            self.last_debug["playwright_final_url"] = final_url
            self.last_debug["playwright_title"] = title
            self.last_debug["playwright_html_length"] = len(page_html)
            self.last_debug["playwright_item_count"] = item_count
            self.last_debug["playwright_href_count"] = href_count
            self.last_debug["playwright_escaped_href_count"] = len(
                re.findall(r'\\/product\\/', page_html, flags=re.IGNORECASE)
            )
            self.last_debug["playwright_json_response_count"] = len(json_responses)
            if json_responses:
                self.last_debug["playwright_json_urls"] = [item["url"] for item in json_responses[:10]]

            items = self._extract_products_from_markup(page_html)
            if not items:
                items = self._extract_products_from_payloads(page_html)
            if not items and json_responses:
                for response_item in json_responses:
                    items = self._extract_products_from_json_node(response_item["payload"])
                    if items:
                        self.last_debug["playwright_json_match_url"] = response_item["url"]
                        break
            if items:
                self.last_debug["playwright_matched_items"] = len(items)
                return self._filter_relevant(items, query)

            self.last_debug["playwright_html_snippet"] = page_html[:1200]
            return []
        except Exception as exc:
            self.last_errors.append(f"Mechta Playwright error: {exc}")
            return []

    def _extract_products_from_markup(self, html: str) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()
        pattern = re.compile(
            r'<li\b[^>]*data-product-id=["\'](?P<id>[^"\']+)["\'][^>]*>(?P<body>.*?)(?=<li\b[^>]*data-product-id=|</ul>)',
            flags=re.IGNORECASE | re.DOTALL,
        )

        for match in pattern.finditer(html):
            external_id = match.group("id")
            chunk = match.group("body")

            href_match = re.search(
                r'<a\b[^>]*href=["\'](?P<href>/product/[^"\']+/)["\']',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if not href_match:
                continue

            link = urljoin(self.base_site_url, html_lib.unescape(href_match.group("href")))
            if link in seen:
                continue
            seen.add(link)

            title_candidates = re.findall(
                r'<a\b[^>]*href=["\']/product/[^"\']+/["\'][^>]*>(?P<title>.*?)</a>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            name = ""
            for candidate in title_candidates:
                cleaned = self._clean_text(candidate)
                if len(cleaned) >= len(name):
                    name = cleaned

            if not name:
                alt_match = re.search(r'alt=["\'](?P<title>[^"\']+)["\']', chunk, flags=re.IGNORECASE)
                if alt_match:
                    name = self._clean_text(alt_match.group("title"))

            price = None
            price_matches = re.findall(r'(\d[\d\s\xa0]{2,})\s*₸', chunk, flags=re.IGNORECASE)
            for raw_price in price_matches:
                price = self._to_price(raw_price)
                if price is not None:
                    break

            rating = None
            rating_match = re.search(
                r'<small\b[^>]*>(?P<rating>\d+(?:[.,]\d+)?)</small>\s*<div[^>]*>.*?</div>\s*<small\b[^>]*>(?P<reviews>[^<]+)</small>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            reviews = None
            if rating_match:
                try:
                    rating = float(rating_match.group("rating").replace(",", "."))
                except ValueError:
                    rating = None
                reviews_text = self._clean_text(rating_match.group("reviews"))
                reviews_digits = re.search(r"(\d+)", reviews_text)
                if reviews_digits:
                    reviews = int(reviews_digits.group(1))
            else:
                no_reviews = re.search(r'Нет отзывов', chunk, flags=re.IGNORECASE)
                if no_reviews:
                    reviews = 0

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
                    "marketplace": "Mechta",
                }
            )

        return products

    def _extract_products_from_payloads(self, html: str) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()
        link_patterns = [
            r'(?P<link>/product/[^"\']+/)',
            r'(?P<link>\\/product\\/[A-Za-z0-9\\-_%().]+\\/)',
        ]
        title_patterns = [
            r'"(?:name|title|productName|fullName|seoTitle)"\s*:\s*"(?P<value>(?:\\.|[^"\\]){6,})"',
            r'alt=["\'](?P<value>[^"\']{6,})["\']',
            r'title=["\'](?P<value>[^"\']{6,})["\']',
        ]
        price_patterns = [
            r'"(?:price|finalPrice|discountPrice|salePrice|currentPrice|minPrice|maxPrice)"\s*:\s*"?(?P<value>\d[\d\s\xa0]{2,})"?',
            r'(?P<value>\d[\d\s\xa0]{2,})\s*₸',
        ]

        for pattern in link_patterns:
            for match in re.finditer(pattern, html, flags=re.IGNORECASE):
                rel_link = self._decode_jsonish_string(match.group("link"))
                link = urljoin(self.base_site_url, rel_link)
                if "/product/" not in link or link in seen:
                    continue

                start = max(0, match.start() - 5000)
                end = min(len(html), match.end() + 5000)
                chunk = html[start:end]

                name = ""
                for title_pattern in title_patterns:
                    for candidate in re.findall(title_pattern, chunk, flags=re.IGNORECASE | re.DOTALL):
                        cleaned = self._clean_text(self._decode_jsonish_string(candidate))
                        if len(cleaned) > len(name):
                            name = cleaned

                price = None
                for price_pattern in price_patterns:
                    for candidate in re.findall(price_pattern, chunk, flags=re.IGNORECASE | re.DOTALL):
                        price = self._to_price(self._decode_jsonish_string(candidate))
                        if price is not None:
                            break
                    if price is not None:
                        break

                rating = None
                rating_match = re.search(
                    r'"(?:rating|ratingValue)"\s*:\s*"?(?P<value>\d+(?:[.,]\d+)?)"?',
                    chunk,
                    flags=re.IGNORECASE | re.DOTALL,
                )
                if rating_match:
                    try:
                        rating = float(self._decode_jsonish_string(rating_match.group("value")).replace(",", "."))
                    except ValueError:
                        rating = None

                reviews = None
                reviews_match = re.search(
                    r'"(?:reviewCount|reviews|commentsCount)"\s*:\s*"?(?P<value>\d+)"?',
                    chunk,
                    flags=re.IGNORECASE | re.DOTALL,
                )
                if reviews_match:
                    try:
                        reviews = int(self._decode_jsonish_string(reviews_match.group("value")))
                    except ValueError:
                        reviews = None
                elif re.search(r'Нет отзывов', chunk, flags=re.IGNORECASE):
                    reviews = 0

                external_id = link
                id_match = re.search(
                    r'(?:data-product-id|product_id|productId)["\']?\s*[:=]\s*["\'](?P<value>[A-Za-z0-9\-]+)["\']',
                    chunk,
                    flags=re.IGNORECASE,
                )
                if id_match:
                    external_id = id_match.group("value")

                if not name or price is None:
                    continue

                seen.add(link)
                products.append(
                    {
                        "external_id": external_id,
                        "name": name,
                        "brand": None,
                        "price": price,
                        "rating": rating,
                        "reviews": reviews,
                        "link": link,
                        "marketplace": "Mechta",
                    }
                )

        return products

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []

        query_variants = [re.sub(r"\s+", " ", query).strip()]
        for query_variant in self._query_variants(query):
            if query_variant and query_variant not in query_variants:
                query_variants.append(query_variant)

        if self.parser_mode == "playwright":
            for query_variant in query_variants:
                browser_items = self._parse_with_playwright(page=page, query=query_variant)
                if browser_items:
                    return self._filter_relevant(browser_items, query)

            self.last_errors.append("Mechta parser returned no items in Playwright mode.")
            return []

        urls: List[str] = []
        for query_variant in query_variants:
            for url in self._build_search_urls(page=page, query=query_variant):
                if url not in urls:
                    urls.append(url)
        with httpx.Client(
            headers=self.headers,
            timeout=self.timeout_s,
            follow_redirects=True,
        ) as client:
            for url in urls:
                try:
                    resp = client.get(url)
                except httpx.HTTPError as exc:
                    self.last_attempts.append({"url": url, "error": str(exc)})
                    continue

                self.last_attempts.append({"url": str(resp.request.url), "status_code": resp.status_code})
                if resp.status_code != 200:
                    continue

                self.last_debug["html_length"] = len(resp.text)
                self.last_debug["data_product_id_count"] = len(
                    re.findall(r'data-product-id=["\'][^"\']+["\']', resp.text, flags=re.IGNORECASE)
                )
                self.last_debug["product_href_count"] = len(
                    re.findall(r'href=["\'](?:https?://www\.mechta\.kz)?/product/[^"\']+/["\']', resp.text, flags=re.IGNORECASE)
                )
                self.last_debug["escaped_product_href_count"] = len(
                    re.findall(r'\\/product\\/', resp.text, flags=re.IGNORECASE)
                )

                items = self._extract_products_from_markup(resp.text)
                if not items:
                    items = self._extract_products_from_payloads(resp.text)
                if items:
                    self.last_debug["matched_items"] = len(items)
                    return self._filter_relevant(items, query)

                self.last_debug["html_snippet"] = resp.text[:1200]

        if self.parser_mode == "auto":
            for query_variant in query_variants:
                browser_items = self._parse_with_playwright(page=page, query=query_variant)
                if browser_items:
                    return self._filter_relevant(browser_items, query)

        self.last_errors.append("Mechta parser returned no items for this query/page.")
        return []

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        self.last_errors = []
        self.last_debug = {}
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            all_products.extend(self.parse_page(page=page, query=query))
        return all_products
