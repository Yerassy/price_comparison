import json
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlencode, urljoin

import httpx
from app.services.query_utils import normalize_query_text, query_variants, transliterate_ru_to_lat
from app.services.search_relevance import filter_marketplace_items


class KaspiParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.search_url = "https://kaspi.kz/shop/search/"
        self.default_category_url = "https://kaspi.kz/shop/c/categories/"
        self.parser_mode = os.getenv("KASPI_PARSER_MODE", os.getenv("PARSER_MODE", "auto")).lower()
        self.extra_api_urls = [
            u.strip() for u in os.getenv("KASPI_API_URLS", "").split(",") if u.strip()
        ]
        self.zone_filter = os.getenv("KASPI_ZONE_FILTER", ":availableInZones:Magnum_ZONE1")
        self.last_attempts: List[Dict[str, Any]] = []
        self.last_errors: List[str] = []
        self.last_debug: Dict[str, Any] = {}
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://kaspi.kz/",
        }

    @staticmethod
    def _normalize_query_text(value: str) -> str:
        return normalize_query_text(value)

    @classmethod
    def _transliterate_ru_to_lat(cls, value: str) -> str:
        return transliterate_ru_to_lat(value)

    @classmethod
    def _query_variants(cls, query: str) -> List[str]:
        return query_variants(query)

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

    @staticmethod
    def _extract_bracket_array(text: str, start_index: int) -> Optional[str]:
        in_string = False
        escape = False
        depth = 0
        start_arr = -1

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
            elif ch == "[":
                if depth == 0:
                    start_arr = i
                depth += 1
            elif ch == "]":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and start_arr != -1:
                        return text[start_arr : i + 1]
        return None

    @staticmethod
    def _looks_like_card(item: Any) -> bool:
        if not isinstance(item, dict):
            return False
        has_name = any(k in item for k in ("title", "name"))
        has_price = any(k in item for k in ("unitSalePrice", "price", "salePrice"))
        has_link = any(k in item for k in ("shopLink", "url", "link"))
        return has_name and has_price and has_link

    def _find_cards_in_json(self, node: Any) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []

        def walk(value: Any) -> None:
            if isinstance(value, list):
                if value and all(self._looks_like_card(x) for x in value):
                    found.extend(value)
                    return
                for item in value:
                    walk(item)
                return

            if isinstance(value, dict):
                cards = value.get("cards")
                if isinstance(cards, list) and cards and all(self._looks_like_card(x) for x in cards):
                    found.extend(cards)
                for child in value.values():
                    walk(child)

        walk(node)
        return found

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

    def _extract_cards_by_cards_key(self, html: str) -> List[Dict[str, Any]]:
        marker = '"cards":'
        idx = html.find(marker)
        if idx == -1:
            return []
        arr_start = html.find("[", idx)
        if arr_start == -1:
            return []
        arr_payload = self._extract_bracket_array(html, arr_start)
        if not arr_payload:
            return []
        try:
            items = json.loads(arr_payload)
        except json.JSONDecodeError:
            return []
        if isinstance(items, list):
            return [x for x in items if self._looks_like_card(x)]
        return []

    def _extract_cards_from_app_json_scripts(self, html: str) -> List[Dict[str, Any]]:
        # Typical SSR hydration blocks.
        scripts = re.findall(
            r'<script[^>]*(?:id=["\'][^"\']*(?:NEXT|NUXT)[^"\']*["\'])[^>]*>(.*?)</script>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for raw in scripts:
            payload = raw.strip()
            if not payload:
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            cards = self._find_cards_in_json(data)
            if cards:
                return cards
        return []

    def _extract_cards_from_json_parse_strings(self, html: str) -> List[Dict[str, Any]]:
        # Some builds keep state as JSON.parse('...') in inline scripts.
        patterns = [
            r"JSON\.parse\(\s*'((?:\\'|[^'])*)'\s*\)",
            r'JSON\.parse\(\s*"((?:\\"|[^"])*)"\s*\)',
        ]

        for pattern in patterns:
            for raw in re.findall(pattern, html, flags=re.DOTALL):
                try:
                    unescaped = bytes(raw, "utf-8").decode("unicode_escape")
                except Exception:
                    continue
                try:
                    data = json.loads(unescaped)
                except json.JSONDecodeError:
                    continue

                cards = self._find_cards_in_json(data)
                if cards:
                    return cards
        return []

    @staticmethod
    def _sanitize_url(url: str) -> Optional[str]:
        if not isinstance(url, str):
            return None
        cleaned = re.sub(r"[\x00-\x1f\x7f]", "", url).strip()
        cleaned = cleaned.rstrip("',);")
        if not cleaned.startswith(("http://", "https://")):
            return None
        if re.search(r"\s", cleaned):
            return None
        return cleaned

    def _extract_candidate_api_urls(self, html: str, base_url: str) -> List[str]:
        candidates: List[str] = []

        for m in re.findall(r'https?://[^\s"\'<>]+/api/[^\s"\'<>]*', html, flags=re.IGNORECASE):
            candidates.append(m.rstrip("',); "))

        for m in re.findall(r'["\'](/[^"\']*/api/[^"\']*)["\']', html, flags=re.IGNORECASE):
            candidates.append(urljoin(base_url, m.rstrip("',); ")))

        for m in re.findall(r'https?://[^\s"\'<>]*kaspi[^\s"\'<>]*', html, flags=re.IGNORECASE):
            if "api" in m.lower():
                candidates.append(m.rstrip("',); "))
        for m in re.findall(r'["\'](/[^"\']*(?:api|graphql)[^"\']*)["\']', html, flags=re.IGNORECASE):
            candidates.append(urljoin(base_url, m.rstrip("',); ")))

        unique: List[str] = []
        seen = set()
        for url in candidates + self.extra_api_urls:
            safe_url = self._sanitize_url(url)
            if not safe_url:
                continue
            low = safe_url.lower()
            # Skip obviously unrelated endpoints to keep attempts focused.
            if any(x in low for x in ("/checkout/", "/invoice/", "/delivery/", "/review-view/", "/address-book/")):
                continue
            if safe_url not in seen:
                seen.add(safe_url)
                unique.append(safe_url)
        return unique[:30]

    @staticmethod
    def _extract_script_srcs(html: str, base_url: str) -> List[str]:
        srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, flags=re.IGNORECASE)
        normalized: List[str] = []
        seen = set()
        for src in srcs:
            full = urljoin(base_url, src)
            if full not in seen:
                seen.add(full)
                normalized.append(full)
        return normalized

    def _try_api_from_external_scripts(self, html: str, query: Optional[str], page: int, source_url: str) -> List[Dict[str, Any]]:
        script_urls = self._extract_script_srcs(html, source_url)[:8]
        if not script_urls:
            return []

        discovered_api_candidates: List[str] = []
        visited_scripts = set()
        queue = list(script_urls)
        depth = 0
        while queue and depth < 2:
            current_level = queue
            queue = []
            depth += 1
            for script_url in current_level:
                if script_url in visited_scripts:
                    continue
                visited_scripts.add(script_url)
                try:
                    script_resp = httpx.get(
                        script_url,
                        headers=self.headers,
                        timeout=self.timeout_s,
                        follow_redirects=True,
                    )
                except httpx.HTTPError as exc:
                    self.last_attempts.append(
                        {"url": script_url, "error": str(exc), "mode": "script-fetch"}
                    )
                    continue

                self.last_attempts.append(
                    {
                        "url": str(script_resp.request.url),
                        "status_code": script_resp.status_code,
                        "mode": "script-fetch",
                    }
                )

                if script_resp.status_code != 200:
                    continue

                script_text = script_resp.text
                candidates = self._extract_candidate_api_urls(script_text, source_url)
                for c in candidates:
                    if c not in discovered_api_candidates:
                        discovered_api_candidates.append(c)

                # Discover lazy-loaded chunks and inspect them as well.
                chunk_hits = re.findall(
                    r'https?://[^\s"\'<>]+\.js|/shop/front/sa/stable/desktop/scripts/[^\s"\'<>]+\.js',
                    script_text,
                    flags=re.IGNORECASE,
                )
                for hit in chunk_hits[:30]:
                    full = urljoin(source_url, hit)
                    safe = self._sanitize_url(full)
                    if safe and safe not in visited_scripts and safe not in queue:
                        queue.append(safe)

                if len(discovered_api_candidates) >= 40:
                    break
            if len(discovered_api_candidates) >= 40:
                break

        if not discovered_api_candidates:
            return []

        # Save for debug endpoint.
        self.last_debug["bundle_api_candidates"] = discovered_api_candidates[:20]

        html_with_candidates = "\n".join(discovered_api_candidates)
        return self._try_api_candidates(html_with_candidates, query=query, page=page, source_url=source_url)

    def _try_api_candidates(self, html: str, query: Optional[str], page: int, source_url: str) -> List[Dict[str, Any]]:
        api_urls = self._extract_candidate_api_urls(html, source_url)
        if not api_urls:
            return []

        param_variants = [{"page": page}]
        if query:
            param_variants = [
                {"page": page, "text": query},
                {"page": page, "q": query},
                {"page": page, "query": query},
                {"page": page, "search": query},
            ]

        for api_url in api_urls:
            for params in param_variants:
                try:
                    r = httpx.get(
                        api_url,
                        headers=self.headers,
                        params=params,
                        timeout=self.timeout_s,
                        follow_redirects=True,
                    )
                except httpx.HTTPError as exc:
                    self.last_attempts.append(
                        {"url": api_url, "params": params, "error": str(exc), "mode": "api-candidate"}
                    )
                    continue

                self.last_attempts.append(
                    {
                        "url": str(r.request.url),
                        "status_code": r.status_code,
                        "mode": "api-candidate",
                    }
                )
                if r.status_code != 200:
                    continue

                try:
                    data = r.json()
                except ValueError:
                    continue

                cards = self._find_cards_in_json(data)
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

    def _parse_via_playwright(self, page: int, query: str) -> List[Dict[str, Any]]:
        if self.parser_mode not in {"playwright", "auto"}:
            return []

        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self.last_errors.append(f"Kaspi Playwright unavailable: {exc}")
            return []

        request_variants = self._build_search_request_variants(page=page, query=query)
        search_url = request_variants[0]["url"] if request_variants else f"{self.search_url}?text={quote_plus(query)}&page={page}"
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
                pg.wait_for_timeout(4000)
                try:
                    pg.wait_for_selector(".item-card__name-link", timeout=8000)
                except Exception:
                    pass
                html = pg.content()
                self.last_attempts.append({"url": search_url, "status_code": 200, "mode": "playwright"})
                self.last_debug["playwright_url"] = search_url
                self.last_debug["playwright_final_url"] = pg.url
                self.last_debug["playwright_title"] = self._fix_mojibake_text(pg.title())
                self.last_debug["playwright_html_length"] = len(html)
                self.last_debug["playwright_search_result_count"] = pg.locator(".search-result").count()
                self.last_debug["playwright_item_card_count"] = pg.locator(".item-card").count()
                self.last_debug["playwright_name_link_count"] = pg.locator(".item-card__name-link").count()
                self.last_debug["playwright_html_snippet"] = html[:600]

                cards = pg.locator(".item-card")
                count = cards.count()
                items: List[Dict[str, Any]] = []
                for i in range(min(count, 120)):
                    card = cards.nth(i)
                    link_el = card.locator(".item-card__name-link").first
                    if link_el.count() == 0:
                        continue

                    name = self._fix_mojibake_text((link_el.inner_text() or "").strip()) or ""
                    href = link_el.get_attribute("href") or ""
                    price_text = ""
                    price_nodes = card.locator(".item-card__prices-price")
                    if price_nodes.count() > 0:
                        price_text = (price_nodes.first.inner_text() or "").strip()

                    raw_price = re.sub(r"[^\d.]", "", price_text.replace("\xa0", " ").replace(" ", ""))
                    try:
                        price = float(raw_price) if raw_price else None
                    except ValueError:
                        price = None
                    if not name or price is None:
                        continue

                    reviews = None
                    review_link = card.locator('a[href*="tab=reviews"]').first
                    if review_link.count() > 0:
                        review_text = review_link.inner_text() or ""
                        m = re.search(r"\((\d+)", review_text)
                        if m:
                            reviews = int(m.group(1))

                    rating = None
                    rating_node = card.locator(".rating").first
                    if rating_node.count() > 0:
                        cls = rating_node.get_attribute("class") or ""
                        m = re.search(r"_(\d{2})\b", cls)
                        if m:
                            rating = int(m.group(1)) / 10.0

                    product_id = card.get_attribute("data-product-id") or href
                    full_link = urljoin("https://kaspi.kz", href)
                    items.append(
                        {
                            "id": product_id,
                            "title": name,
                            "unitSalePrice": price,
                            "rating": rating,
                            "reviewsQuantity": reviews,
                            "shopLink": full_link,
                        }
                    )
                self.last_debug["playwright_cards_count"] = count
                if items:
                    browser.close()
                    return items

                extracted_cards = self._extract_cards_from_markup(html)
                self.last_debug["playwright_markup_cards_count"] = len(extracted_cards)
                if extracted_cards:
                    browser.close()
                    return extracted_cards

                browser.close()
                return []
        except Exception as exc:
            self.last_errors.append(f"Kaspi Playwright error: {exc}")
            return []

    @staticmethod
    def _decode_html(raw: bytes) -> str:
        # Try utf-8 first, fallback to cp1251 if text looks like mojibake (РџРѕРёСЃРє...).
        utf = raw.decode("utf-8", errors="replace")
        mojibake_score = utf.count("Р") + utf.count("С")
        cyr_score = len(re.findall(r"[А-Яа-яЁё]", utf))
        if mojibake_score > 20 and cyr_score < 10:
            try:
                cp = raw.decode("cp1251", errors="replace")
                cp_cyr = len(re.findall(r"[А-Яа-яЁё]", cp))
                if cp_cyr > cyr_score:
                    return cp
            except Exception:
                pass
        return utf

    def _extract_cards_from_markup(self, html: str) -> List[Dict[str, Any]]:
        # Parse real Kaspi search cards from SSR HTML.
        cards: List[Dict[str, Any]] = []
        seen = set()
        link_iter = re.finditer(
            r'<a\b[^>]*class=["\'][^"\']*item-card__name-link[^"\']*["\'][^>]*href=["\'](?P<link>/shop/p/[^"\']+)["\'][^>]*>(?P<title>.*?)</a>',
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )

        for match in link_iter:
            link = match.group("link")
            if link in seen:
                continue
            seen.add(link)

            start = max(0, match.start() - 1500)
            end = min(len(html), match.end() + 2500)
            chunk = html[start:end]

            id_match = re.search(
                r'data-product-id=["\'](?P<id>\d+)["\']',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            price_match = re.search(
                r'<span\b[^>]*class=["\'][^"\']*item-card__prices-price[^"\']*["\'][^>]*>(?P<price>.*?)</span>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            reviews_match = re.search(
                r'<a\b[^>]*tab=reviews[^>]*>\((?P<reviews>\d+)\s+[^\)]*\)</a>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            rating_match = re.search(
                r'<span\b[^>]*class=["\'][^"\']*rating[^"\']*_(?P<rating>\d{2})[^"\']*["\']',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )

            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group("title"))).strip()
            title = self._fix_mojibake_text(title) or title

            price = None
            if price_match:
                raw_price = re.sub(r"<[^>]+>", " ", price_match.group("price"))
                raw_price = raw_price.replace("\xa0", " ").replace(" ", "")
                raw_price = re.sub(r"[^\d.]", "", raw_price)
                try:
                    price = float(raw_price)
                except ValueError:
                    price = None

            if not title or price is None:
                continue

            rating = None
            if rating_match:
                try:
                    rating = int(rating_match.group("rating")) / 10.0
                except ValueError:
                    rating = None

            reviews = None
            if reviews_match:
                try:
                    reviews = int(reviews_match.group("reviews"))
                except ValueError:
                    reviews = None

            cards.append(
                {
                    "id": id_match.group("id") if id_match else link,
                    "title": title,
                    "unitSalePrice": price,
                    "rating": rating,
                    "reviewsQuantity": reviews,
                    "shopLink": link,
                }
            )

            if len(cards) >= 120:
                break

        if cards:
            return cards

        # Generic fallback for unexpected markup variants.
        link_matches = re.finditer(
            r'href=["\'](?P<link>/shop/p/[^"\']+)["\']',
            html,
            flags=re.IGNORECASE,
        )
        for m in link_matches:
            link = m.group("link")
            if link in seen:
                continue
            seen.add(link)

            start = max(0, m.start() - 800)
            end = min(len(html), m.end() + 2500)
            chunk = html[start:end]

            title_match = re.search(
                r'item-card__name-link[^>]*>(?P<title>.*?)</a>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )
            price_match = re.search(
                r'item-card__prices-price[^>]*>(?P<price>.*?)</span>',
                chunk,
                flags=re.IGNORECASE | re.DOTALL,
            )

            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", title_match.group("title"))).strip() if title_match else None
            title = self._fix_mojibake_text(title) if title else title
            price = None
            if price_match:
                raw_price = re.sub(r"<[^>]+>", " ", price_match.group("price"))
                raw_price = raw_price.replace("\xa0", " ").replace(" ", "")
                raw_price = re.sub(r"[^\d.]", "", raw_price)
                try:
                    price = float(raw_price)
                except ValueError:
                    price = None

            if not title or price is None:
                continue

            cards.append(
                {
                    "id": link,
                    "title": title,
                    "unitSalePrice": price,
                    "shopLink": link,
                }
            )

            if len(cards) >= 120:
                break

        return cards

    def _extract_cards(self, html: str, query: Optional[str], page: int, source_url: str) -> List[Dict[str, Any]]:
        cards = self._extract_cards_from_product_data(html)
        if cards:
            return cards
        cards = self._extract_cards_by_cards_key(html)
        if cards:
            return cards
        cards = self._extract_cards_from_app_json_scripts(html)
        if cards:
            return cards
        cards = self._extract_cards_from_json_parse_strings(html)
        if cards:
            return cards
        cards = self._extract_cards_from_jsonld(html)
        if cards:
            return cards
        cards = self._extract_cards_from_markup(html)
        if cards:
            return cards
        cards = self._try_api_from_external_scripts(html, query=query, page=page, source_url=source_url)
        if cards:
            return cards
        return self._try_api_candidates(html, query=query, page=page, source_url=source_url)

    def _collect_script_diagnostics(self, html: str) -> Dict[str, Any]:
        scripts = re.findall(
            r"<script([^>]*)>(.*?)</script>",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        keywords = [
            "productListData",
            "cards",
            "__NEXT_DATA__",
            "__NUXT__",
            "JSON.parse(",
            "products",
            "unitSalePrice",
        ]
        result: Dict[str, Any] = {
            "script_count": len(scripts),
            "matched_scripts": [],
            "title": "",
            "script_src": [],
            "api_candidates": [],
            "bundle_api_candidates": [],
        }

        title_match = re.search(r"<title>(.*?)</title>", html, flags=re.DOTALL | re.IGNORECASE)
        if title_match:
            result["title"] = title_match.group(1).strip()

        for attrs, body in scripts:
            src_match = re.search(r'src=["\']([^"\']+)["\']', attrs, flags=re.IGNORECASE)
            if src_match and len(result["script_src"]) < 12:
                result["script_src"].append(src_match.group(1))

            lowered = body.lower()
            hits = [k for k in keywords if k.lower() in lowered]
            if not hits:
                continue

            id_match = re.search(r'id=["\']([^"\']+)["\']', attrs, flags=re.IGNORECASE)
            script_info = {
                "id": id_match.group(1) if id_match else None,
                "attrs": attrs.strip()[:160],
                "length": len(body),
                "hits": hits,
                "snippet": body.strip()[:260].replace("\n", " "),
            }
            result["matched_scripts"].append(script_info)

            if len(result["matched_scripts"]) >= 8:
                break

        result["api_candidates"] = self._extract_candidate_api_urls(html, "https://kaspi.kz")[:12]

        return result

    def _build_search_request_variants(self, page: int, query: Optional[str]) -> List[Dict[str, Any]]:
        if not query:
            return [{"url": self.default_category_url, "params": {"page": page}}]

        variants: List[Dict[str, Any]] = []
        seen = set()

        def add(url: str, params: Optional[Dict[str, Any]]) -> None:
            if params is None:
                key = (url, None)
            else:
                key = (url, tuple(sorted((str(k), str(v)) for k, v in params.items())))
            if key in seen:
                return
            seen.add(key)
            variants.append({"url": url, "params": params})

        query_variants = [re.sub(r"\s+", " ", query).strip()]
        for query_variant in self._query_variants(query):
            if query_variant and query_variant not in query_variants:
                query_variants.append(query_variant)

        for query_variant in query_variants:
            browser_params = {
                "text": query_variant,
                "q": self.zone_filter,
                "sort": "relevance",
                "filteredByCategory": "false",
                "sc": "",
            }
            browser_url = f"{self.search_url}?{urlencode(browser_params)}"
            browser_page_url = f"{browser_url}&page={page}"

            # This mirrors the URL Kaspi opens from the browser search box.
            add(browser_url, None)
            add(browser_page_url, None)
            add(
                self.search_url,
                {
                    **browser_params,
                    "page": page,
                },
            )
            add(self.search_url, browser_params)
            add(self.search_url, {"text": query_variant, "page": page})
            add(self.search_url, {"text": query_variant})
            add(f"{self.search_url}?text={quote_plus(query_variant)}&page={page}", None)

        return variants

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        self.last_debug = {}
        if query and self.parser_mode == "playwright":
            playwright_cards = self._parse_via_playwright(page=page, query=query)
            if playwright_cards:
                items = [
                    {
                        "external_id": card.get("id"),
                        "name": card.get("title") or card.get("name"),
                        "brand": card.get("brand"),
                        "price": card.get("unitSalePrice") or card.get("salePrice") or card.get("price"),
                        "rating": card.get("rating"),
                        "reviews": card.get("reviewsQuantity") or card.get("reviews") or card.get("reviews_count"),
                        "link": card.get("shopLink") or card.get("url") or card.get("link"),
                        "marketplace": "Kaspi",
                    }
                    for card in playwright_cards
                ]
                return filter_marketplace_items(items, query=query, limit=250)
            self.last_errors.append("Kaspi parser returned no items in Playwright mode.")
            return []
        request_variants = self._build_search_request_variants(page=page, query=query)

        cards: List[Dict[str, Any]] = []
        final_html = ""
        final_url = ""
        for rv in request_variants:
            try:
                response = httpx.get(
                    rv["url"],
                    params=rv["params"],
                    headers=self.headers,
                    timeout=self.timeout_s,
                    follow_redirects=True,
                )
            except httpx.HTTPError as exc:
                self.last_errors.append(str(exc))
                continue

            self.last_attempts.append({"url": str(response.request.url), "status_code": response.status_code})
            if response.status_code != 200:
                continue

            final_html = self._decode_html(response.content)
            final_url = str(response.request.url)
            try:
                cards = self._extract_cards(final_html, query=query, page=page, source_url=final_url)
            except Exception as exc:
                self.last_errors.append(f"Kaspi parser internal error: {exc}")
                cards = []
            if cards:
                break

        if not cards:
            if query and self.parser_mode == "auto":
                playwright_cards = self._parse_via_playwright(page=page, query=query)
                if playwright_cards:
                    items = [
                        {
                            "external_id": card.get("id"),
                            "name": card.get("title") or card.get("name"),
                            "brand": card.get("brand"),
                            "price": card.get("unitSalePrice") or card.get("salePrice") or card.get("price"),
                            "rating": card.get("rating"),
                            "reviews": card.get("reviewsQuantity") or card.get("reviews") or card.get("reviews_count"),
                            "link": card.get("shopLink") or card.get("url") or card.get("link"),
                            "marketplace": "Kaspi",
                        }
                        for card in playwright_cards
                    ]
                    return filter_marketplace_items(items, query=query, limit=250)

            if self.last_attempts:
                last_status = self.last_attempts[-1].get("status_code")
                if last_status and last_status != 200:
                    self.last_errors.append(f"Kaspi status {last_status}")
            self.last_errors.append("Kaspi: cards not found in known payloads (productListData/cards/json scripts/jsonld)")
            if final_html:
                self.last_errors.append(final_html[:220].replace("\n", " "))
                self.last_debug = self._collect_script_diagnostics(final_html)
            return []

        products = []

        for card in cards:
            shop_link = card.get("shopLink") or card.get("url") or card.get("link") or ""
            full_link = "https://kaspi.kz" + shop_link if shop_link.startswith("/") else shop_link
            products.append(
                {
                    "external_id": card.get("id"),
                    "name": card.get("title") or card.get("name"),
                    "brand": card.get("brand"),
                    "price": card.get("unitSalePrice") or card.get("salePrice") or card.get("price"),
                    "rating": card.get("rating"),
                    "reviews": card.get("reviewsQuantity") or card.get("reviews") or card.get("reviews_count"),
                    "link": full_link,
                    "marketplace": "Kaspi",
                }
            )

        return filter_marketplace_items(products, query=query, limit=250) if query else products

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_errors = []
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            products = self.parse_page(page=page, query=query)
            all_products.extend(products)
        return all_products
