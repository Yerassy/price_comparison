import json
import html as html_lib
import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx
from app.services.query_utils import normalize_query_text, query_variants, split_query_tokens, transliterate_ru_to_lat
from app.services.search_relevance import filter_marketplace_items


class SulpakParser:
    def __init__(
        self,
        timeout_s: float = 20.0,
        cookie_string: Optional[str] = None,
        parser_mode: Optional[str] = None,
    ):
        self.timeout_s = timeout_s
        self.base_site_url = "https://www.sulpak.kz"
        self.parser_mode = (parser_mode or os.getenv("PARSER_MODE", "auto")).lower()
        cookie_env = cookie_string or os.getenv("SULPAK_COOKIES", "")
        if not cookie_env and os.getenv("SULPAK_CITY_ID"):
            cookie_env = f"city_id={os.getenv('SULPAK_CITY_ID')}"
        self.cookies = self._parse_cookie_string(cookie_env)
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
    def _parse_cookie_string(cookie_string: str) -> Dict[str, str]:
        """
        Expected format:
        SULPAK_COOKIES="city=almaty; region=77; other=value"
        """
        cookies: Dict[str, str] = {}
        if not cookie_string:
            return cookies
        for part in cookie_string.split(";"):
            chunk = part.strip()
            if not chunk or "=" not in chunk:
                continue
            key, value = chunk.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key:
                cookies[key] = value
        return cookies

    def _build_search_urls(self, page: int, query: str) -> List[str]:
        p = max(1, int(page))
        q = quote_plus(query)
        return [
            f"{self.base_site_url}/Search?query={q}",
            f"{self.base_site_url}/Search?query={q}&page={p}",
            f"{self.base_site_url}/Search/{p}/~/~/~/~/PopularityDesc/tiles?query={q}",
            f"{self.base_site_url}/Search/{p}/~/~/~/~/PopularityDesc/list?query={q}",
            # Keep legacy variant as fallback if Sulpak redirects to it in some sessions.
            f"{self.base_site_url}/Search/{p}/77/~/~/~/~/PopularityDesc/tiles?query={q}",
            f"{self.base_site_url}/Search/{p}/77/~/~/~/~/PopularityDesc/list?query={q}",
        ]

    def _extract_load_products_url(self, html: str) -> Optional[str]:
        # Real catalog page keeps AJAX endpoint in data-url attribute.
        m = re.search(
            r'id=["\']products["\'][^>]*data-url=["\']([^"\']+)["\']',
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not m:
            m = re.search(r'data-url=["\'](/Search/LoadProducts[^"\']+)["\']', html, flags=re.IGNORECASE)
        if not m:
            return None
        raw = html_lib.unescape(m.group(1))
        if raw.startswith("/"):
            return self.base_site_url + raw
        if raw.startswith("http"):
            return raw
        return self.base_site_url + "/" + raw.lstrip("/")

    @staticmethod
    def _extract_verification_token(html: str) -> Optional[str]:
        # ASP.NET anti-forgery token (often required for partial POST endpoints).
        m = re.search(
            r'name=["\']__RequestVerificationToken["\'][^>]*value=["\']([^"\']+)["\']',
            html,
            flags=re.IGNORECASE,
        )
        if m:
            return m.group(1).strip()
        return None

    @staticmethod
    def _to_price(value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        raw = str(value).replace(" ", "")
        raw = re.sub(r"[^\d.]", "", raw)
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    @staticmethod
    def _normalize_text(value: str) -> str:
        if not isinstance(value, str):
            return value
        original = value
        value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
        # Fix mojibake like "РЎРјР°СЂ..." when utf-8 text was decoded as cp1251.
        if any(ch in value for ch in ("Р", "С", "Ñ", "Ð")):
            try:
                fixed = value.encode("cp1251", errors="replace").decode("utf-8", errors="replace")
                if fixed and fixed != value:
                    value = fixed
            except Exception:
                pass
        value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
        phone_markers = (
            "iphone", "galaxy", "redmi", "xiaomi", "huawei", "honor",
            "realme", "oneplus", "oppo", "vivo", "poco", "pixel",
        )
        had_broken_prefix = bool(re.match(r"^[\uFFFD\x00-\x1f\s]{2,}", original or ""))
        if had_broken_prefix and any(marker in value.lower() for marker in phone_markers):
            if "смартфон" not in value.lower():
                value = f"Смартфон {value}"
        return value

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
        text = f"{item.get('name','')} {item.get('link','')}".lower()
        normalized = re.sub(r"[^a-z0-9а-яё]+", " ", text)
        return sum(1 for token in tokens if self._token_present(normalized, token))

    def _filter_relevant(self, items: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        return filter_marketplace_items(items, query=query, limit=250)

    @staticmethod
    def _extract_query_params(url: str) -> Dict[str, str]:
        parsed = urlparse(url)
        raw = parse_qs(parsed.query, keep_blank_values=True)
        result: Dict[str, str] = {}
        for key, values in raw.items():
            if values:
                result[key] = values[0]
        return result

    def _extract_products_from_jsonld(self, html: str) -> List[Dict[str, Any]]:
        scripts = re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        products: List[Dict[str, Any]] = []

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
                price = (
                    offers.get("price")
                    or node.get("price")
                    or ((node.get("aggregateOffer") or {}).get("lowPrice"))
                )
                price = self._to_price(price)
                link = node.get("url") or ""
                if link and link.startswith("/"):
                    link = self.base_site_url + link

                name = node.get("name")
                if name and price is not None:
                    products.append(
                        {
                            "external_id": node.get("sku") or node.get("productID") or link or name,
                            "name": self._normalize_text(name),
                            "brand": (node.get("brand") or {}).get("name")
                            if isinstance(node.get("brand"), dict)
                            else node.get("brand"),
                            "price": price,
                            "rating": (node.get("aggregateRating") or {}).get("ratingValue"),
                            "reviews": (node.get("aggregateRating") or {}).get("reviewCount"),
                            "link": link,
                            "marketplace": "Sulpak",
                        }
                    )

            for value in node.values():
                walk(value)

        for chunk in scripts:
            try:
                payload = json.loads(chunk.strip())
            except json.JSONDecodeError:
                continue
            walk(payload)

        return products

    def _extract_products_from_markup(self, html: str) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []
        seen = set()

        # Typical product links on Sulpak pages.
        link_iter = re.finditer(
            r'href=["\'](?P<link>/(?:g|p|product|Product)/[^"\']+)["\']',
            html,
            flags=re.IGNORECASE,
        )
        for m in link_iter:
            rel_link = m.group("link")
            if rel_link in seen:
                continue
            seen.add(rel_link)

            start = max(0, m.start() - 500)
            end = min(len(html), m.end() + 1500)
            chunk = html[start:end]

            name = None
            for pat in [
                r'data-name=["\']([^"\']{4,220})["\']',
                r'title=["\']([^"\']{4,220})["\']',
                r'>([^<>]{6,220})</a>',
            ]:
                mm = re.search(pat, chunk, flags=re.IGNORECASE)
                if mm:
                    name = re.sub(r"\s+", " ", mm.group(1)).strip()
                    break

            price = None
            price_patterns = [
                r'(\d[\d\s]{2,})\s*₸',
                r'(\d[\d\s]{2,})\s*тг',
                r'price["\']?\s*[:=]\s*["\']?(\d[\d\s]{2,})',
                r'data-price=["\'](\d[\d\s]{2,})["\']',
                r'data-product-price=["\'](\d[\d\s]{2,})["\']',
            ]
            for pp in price_patterns:
                pm = re.search(pp, chunk, flags=re.IGNORECASE)
                if pm:
                    price = self._to_price(pm.group(1))
                    if price is not None:
                        break

            if not name or price is None:
                continue

            full_link = self.base_site_url + rel_link
            products.append(
                {
                    "external_id": full_link,
                    "name": self._normalize_text(name),
                    "brand": None,
                    "price": price,
                    "rating": None,
                    "reviews": None,
                    "link": full_link,
                    "marketplace": "Sulpak",
                }
            )

            if len(products) >= 120:
                break

        return products

    def _extract_products_from_json_payload(self, payload: Any) -> List[Dict[str, Any]]:
        products: List[Dict[str, Any]] = []

        def add_item(item: Dict[str, Any]) -> None:
            if not isinstance(item, dict):
                return
            name = (
                item.get("name")
                or item.get("title")
                or item.get("productName")
                or item.get("Name")
            )
            price = (
                item.get("price")
                or item.get("Price")
                or item.get("finalPrice")
                or item.get("productPrice")
            )
            price = self._to_price(price)

            link = (
                item.get("url")
                or item.get("link")
                or item.get("productUrl")
                or item.get("Url")
                or item.get("Link")
                or ""
            )
            if isinstance(link, str) and link.startswith("/"):
                link = self.base_site_url + link
            elif isinstance(link, str) and link and not link.startswith("http"):
                link = self.base_site_url + "/" + link.lstrip("/")

            if name and price is not None:
                products.append(
                    {
                        "external_id": str(
                            item.get("id")
                            or item.get("Id")
                            or item.get("sku")
                            or link
                            or name
                        ),
                        "name": self._normalize_text(str(name)),
                        "brand": item.get("brand") or item.get("Brand"),
                        "price": price,
                        "rating": self._to_price(item.get("rating") or item.get("Rating")),
                        "reviews": item.get("reviews") or item.get("reviewsCount"),
                        "link": link if isinstance(link, str) else "",
                        "marketplace": "Sulpak",
                    }
                )

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for it in node:
                    walk(it)
                return
            if not isinstance(node, dict):
                return

            # direct item-like dict
            if any(k in node for k in ("name", "Name", "title", "productName")) and any(
                k in node for k in ("price", "Price", "finalPrice", "productPrice")
            ):
                add_item(node)

            # common containers
            for key in ("items", "Items", "products", "Products", "data", "Data", "result", "Result"):
                if key in node:
                    walk(node[key])

        walk(payload)
        return products

    def _parse_load_products_response(self, response: httpx.Response) -> List[Dict[str, Any]]:
        # Endpoint may return either raw HTML fragment or JSON containing html.
        text = response.text
        content_type = (response.headers.get("content-type") or "").lower()
        self.last_debug["load_products"] = {
            "content_type": content_type,
            "text_snippet": text[:300].replace("\n", " "),
            "text_length": len(text),
            "bytes_length": len(response.content),
            "headers": {
                "content-type": response.headers.get("content-type", ""),
                "content-encoding": response.headers.get("content-encoding", ""),
                "set-cookie": response.headers.get("set-cookie", "")[:200],
            },
        }
        html_payload = text
        if "application/json" in content_type:
            try:
                data = response.json()
            except ValueError:
                data = {}
            if isinstance(data, dict):
                self.last_debug["load_products"]["json_keys"] = list(data.keys())[:20]
            json_items = self._extract_products_from_json_payload(data)
            if json_items:
                return json_items
            if isinstance(data, dict):
                html_payload = (
                    data.get("html")
                    or data.get("productsHtml")
                    or data.get("Html")
                    or data.get("ProductsHtml")
                    or data.get("content")
                    or data.get("Content")
                    or text
                )
            elif isinstance(data, str):
                html_payload = data
        else:
            # Sometimes returns JSON string with text/plain content-type.
            if text.strip().startswith("{") and text.strip().endswith("}"):
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    self.last_debug["load_products"]["json_keys"] = list(data.keys())[:20]
                    json_items = self._extract_products_from_json_payload(data)
                    if json_items:
                        return json_items
                    html_payload = (
                        data.get("html")
                        or data.get("productsHtml")
                        or data.get("Html")
                        or data.get("ProductsHtml")
                        or data.get("content")
                        or data.get("Content")
                        or html_payload
                    )

        items = self._extract_products_from_jsonld(html_payload)
        if not items:
            items = self._extract_products_from_markup(html_payload)
        return items

    def _parse_via_selenium(self, page: int, query: str) -> List[Dict[str, Any]]:
        """
        Browser fallback for anti-bot/JS-protected pages.
        Enabled by env SULPAK_SELENIUM_FALLBACK=1 and installed selenium package.
        """
        if self.parser_mode == "http":
            return []
        if self.parser_mode == "auto" and os.getenv("SULPAK_SELENIUM_FALLBACK", "0") != "1":
            return []

        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support import expected_conditions as EC
            from selenium.webdriver.support.ui import WebDriverWait
        except Exception as exc:
            self.last_errors.append(f"Sulpak selenium unavailable: {exc}")
            return []

        url = self._build_search_urls(page=page, query=query)[0]
        driver = None
        try:
            options = Options()
            options.add_argument("--headless=new")
            options.add_argument("--disable-gpu")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--window-size=1440,1080")
            options.add_argument("--lang=ru-RU")
            options.add_argument(
                "user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )

            driver = webdriver.Chrome(options=options)
            driver.get(url)

            # Give page time for hydration and lazy render.
            WebDriverWait(driver, 12).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            time.sleep(2.5)

            html = driver.page_source or ""
            self.last_attempts.append({"url": url, "status_code": 200, "mode": "selenium"})
            self.last_debug["selenium_page_source_len"] = len(html)

            items = self._extract_products_from_jsonld(html)
            if not items:
                items = self._extract_products_from_markup(html)
            return items
        except Exception as exc:
            self.last_errors.append(f"Sulpak selenium error: {exc}")
            return []
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass

    def _parse_via_playwright(self, page: int, query: str) -> List[Dict[str, Any]]:
        if self.parser_mode not in {"playwright", "auto"}:
            return []

        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self.last_errors.append(f"Sulpak Playwright unavailable: {exc}")
            return []

        url = self._build_search_urls(page=page, query=query)[0]
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent=self.headers["User-Agent"],
                    locale="ru-RU",
                    viewport={"width": 1440, "height": 1600},
                )
                pg = context.new_page()
                json_responses: List[Dict[str, Any]] = []

                def on_response(response: Any) -> None:
                    try:
                        resp_url = response.url
                        headers = response.headers or {}
                        content_type = (headers.get("content-type") or "").lower()
                        if "json" not in content_type and not any(
                            marker in resp_url.lower() for marker in ("search", "catalog", "product", "api")
                        ):
                            return
                        text = response.text()
                        if not text or len(text) < 2:
                            return
                        payload = json.loads(text)
                        json_responses.append({"url": resp_url, "payload": payload})
                    except Exception:
                        return

                pg.on("response", on_response)
                pg.goto(url, wait_until="domcontentloaded", timeout=int(self.timeout_s * 1000))
                try:
                    pg.wait_for_selector(
                        "a[href*='/p/'], a[href*='/product/'], [data-name], [data-product-id]",
                        timeout=8000,
                    )
                except Exception:
                    pass
                try:
                    pg.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                pg.wait_for_timeout(2500)
                html = pg.content() or ""

                self.last_attempts.append({"url": url, "status_code": 200, "mode": "playwright"})
                self.last_debug["playwright_url"] = url
                self.last_debug["playwright_final_url"] = pg.url
                self.last_debug["playwright_title"] = self._normalize_text(pg.title())
                self.last_debug["playwright_html_length"] = len(html)
                self.last_debug["playwright_link_count"] = pg.locator("a[href*='/p/'], a[href*='/product/']").count()
                self.last_debug["playwright_data_name_count"] = pg.locator("[data-name]").count()
                self.last_debug["playwright_json_response_count"] = len(json_responses)
                if json_responses:
                    self.last_debug["playwright_json_urls"] = [item["url"] for item in json_responses[:10]]

                items = self._extract_products_from_jsonld(html)
                if not items:
                    items = self._extract_products_from_markup(html)
                if not items and json_responses:
                    for response_item in json_responses:
                        items = self._extract_products_from_json_payload(response_item["payload"])
                        if items:
                            self.last_debug["playwright_json_match_url"] = response_item["url"]
                            break
                self.last_debug["playwright_items_count"] = len(items)
                if not items:
                    self.last_debug["playwright_html_snippet"] = html[:1200]

                browser.close()
                return items
        except Exception as exc:
            self.last_errors.append(f"Sulpak Playwright error: {exc}")
            return []

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        if not query:
            return []
        self.last_debug = {}

        if self.parser_mode == "playwright":
            playwright_items = self._parse_via_playwright(page=page, query=query)
            if playwright_items:
                return self._filter_relevant(playwright_items, query)
            self.last_errors.append("Sulpak playwright mode returned no items for this query/page.")
            return []

        if self.parser_mode == "selenium":
            selenium_items = self._parse_via_selenium(page=page, query=query)
            if selenium_items:
                return self._filter_relevant(selenium_items, query)
            self.last_errors.append("Sulpak selenium mode returned no items for this query/page.")
            return []

        urls = self._build_search_urls(page=page, query=query)
        with httpx.Client(
            headers=self.headers,
            cookies=self.cookies,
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

                html = resp.text
                load_url = self._extract_load_products_url(html)
                token = self._extract_verification_token(html)
                if load_url:
                    self.last_debug["load_url"] = load_url
                if token:
                    self.last_debug["verification_token_found"] = True
                if load_url:
                    try:
                        ajax_headers = {
                            **self.headers,
                            "X-Requested-With": "XMLHttpRequest",
                            "Accept": "text/html, */*; q=0.01",
                            "Referer": str(resp.request.url),
                        }
                        if token:
                            ajax_headers["RequestVerificationToken"] = token

                        # Try GET first in the same session (cookies from search page are important).
                        ajax_resp = client.get(load_url, headers=ajax_headers)
                        self.last_attempts.append(
                            {
                                "url": str(ajax_resp.request.url),
                                "status_code": ajax_resp.status_code,
                                "mode": "load-products-get",
                            }
                        )
                        if ajax_resp.status_code == 200:
                            ajax_items = self._parse_load_products_response(ajax_resp)
                            if ajax_items:
                                return self._filter_relevant(ajax_items, query)

                        # Fallback: some backends expect POST for partials.
                        post_data = self._extract_query_params(load_url)
                        if token:
                            post_data["__RequestVerificationToken"] = token
                        post_url = f"{self.base_site_url}/Search/LoadProducts"
                        ajax_headers_post = {
                            **ajax_headers,
                            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                            "Origin": self.base_site_url,
                        }
                        ajax_resp_post = client.post(
                            post_url,
                            headers=ajax_headers_post,
                            data=post_data,
                        )
                        self.last_attempts.append(
                            {
                                "url": str(ajax_resp_post.request.url),
                                "status_code": ajax_resp_post.status_code,
                                "mode": "load-products-post",
                                "post_data": post_data,
                            }
                        )
                        if ajax_resp_post.status_code == 200:
                            ajax_items = self._parse_load_products_response(ajax_resp_post)
                            if ajax_items:
                                return self._filter_relevant(ajax_items, query)
                    except httpx.HTTPError as exc:
                        self.last_attempts.append({"url": load_url, "error": str(exc), "mode": "load-products"})

                items = self._extract_products_from_jsonld(html)
                if not items:
                    items = self._extract_products_from_markup(html)
                if items:
                    return self._filter_relevant(items, query)

        playwright_items = self._parse_via_playwright(page=page, query=query)
        if playwright_items:
            return self._filter_relevant(playwright_items, query)

        selenium_items = self._parse_via_selenium(page=page, query=query)
        if selenium_items:
            return self._filter_relevant(selenium_items, query)

        self.last_errors.append("Sulpak parser returned no items for this query/page.")
        return []

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        self.last_errors = []
        self.last_debug = {}
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            all_products.extend(self.parse_page(page=page, query=query))
        return all_products
