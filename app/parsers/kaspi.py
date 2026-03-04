import json
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urljoin

import httpx


class KaspiParser:
    def __init__(self, timeout_s: float = 20.0):
        self.timeout_s = timeout_s
        self.search_url = "https://kaspi.kz/shop/search/"
        self.default_category_url = "https://kaspi.kz/shop/c/categories/"
        self.extra_api_urls = [
            u.strip() for u in os.getenv("KASPI_API_URLS", "").split(",") if u.strip()
        ]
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
        # Last-resort fallback: parse links/prices directly from HTML.
        cards: List[Dict[str, Any]] = []
        seen = set()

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

            start = max(0, m.start() - 600)
            end = min(len(html), m.end() + 1200)
            chunk = html[start:end]

            title = None
            title_match = re.search(r'title=["\']([^"\']{4,200})["\']', chunk, flags=re.IGNORECASE)
            if title_match:
                title = title_match.group(1).strip()
            if not title:
                text_match = re.search(r'>([^<>]{5,180})</a>', chunk, flags=re.IGNORECASE)
                if text_match:
                    title = re.sub(r"\s+", " ", text_match.group(1)).strip()

            price = None
            price_match = re.search(r'(\d[\d\s]{2,})\s*₸', chunk)
            if price_match:
                raw_price = price_match.group(1).replace(" ", "")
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

    def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        self.last_debug = {}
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

        try:
            html = self._decode_html(response.content)
            cards = self._extract_cards(html, query=query, page=page, source_url=str(response.request.url))
            if not cards:
                self.last_errors.append("Kaspi: cards not found in known payloads (productListData/cards/json scripts/jsonld)")
                self.last_errors.append(html[:220].replace("\n", " "))
                self.last_debug = self._collect_script_diagnostics(html)
        except Exception as exc:
            self.last_errors.append(f"Kaspi parser internal error: {exc}")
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

        return products

    def parse_multiple_pages(self, pages: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_errors = []
        all_products: List[Dict[str, Any]] = []
        for page in range(1, pages + 1):
            products = self.parse_page(page=page, query=query)
            all_products.extend(products)
        return all_products
