import asyncio
import json
import os
import re
from typing import Any, Dict, List, Optional

import httpx
from app.services.query_utils import normalize_query_text, query_variants, split_query_tokens, transliterate_ru_to_lat
from app.services.search_relevance import filter_marketplace_items


class FreedomParser:
    """
    Парсер fmobile.kz через API.
    Работает, если передать правильную cookie city (URL-encoded JSON, как в браузере).
    """

    def __init__(
        self,
        city_cookie_value: Optional[str] = None,
        base_api_url: str = "https://fmobile.kz/api/products",
        base_site_url: str = "https://fmobile.kz",
        timeout_s: float = 20.0,
    ):
        custom_urls = os.getenv("FREEDOM_API_URLS", "")
        extra_urls = [u.strip() for u in custom_urls.split(",") if u.strip()]
        self.base_api_urls = [base_api_url] + [u for u in extra_urls if u != base_api_url]
        self.base_site_url = base_site_url
        self.timeout_s = timeout_s

        city_cookie = city_cookie_value or os.getenv("FREEDOM_CITY_COOKIE", "")
        self.cookies = {"city": city_cookie} if city_cookie else {}
        self.last_attempts: List[Dict[str, Any]] = []
        self.last_errors: List[str] = []

        # Заголовки как у браузера (часто помогают убрать 403)
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/123.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": self.base_site_url + "/",
            "Origin": self.base_site_url,
        }

    def _extract_products(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        items = (
            data.get("products")
            or data.get("items")
            or (data.get("data") or {}).get("products")
            or (data.get("result") or {}).get("products")
            or []
        )
        if not isinstance(items, list):
            return []

        products: List[Dict[str, Any]] = []
        for item in items:
            product_url = item.get("url") or item.get("link") or ""
            if product_url and product_url.startswith("/"):
                product_url = self.base_site_url + product_url
            elif product_url and product_url.startswith("http") is False:
                product_url = self.base_site_url + "/" + product_url.lstrip("/")

            name = self._normalize_text(item.get("name"))

            products.append(
                {
                    "external_id": item.get("id"),
                    "name": name,
                    "price": item.get("price"),
                    "rating": item.get("rating"),
                    "reviews": item.get("reviews") or item.get("reviews_count"),
                    "link": product_url,
                    "marketplace": "Freedom",
                }
            )
        return products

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

    async def _get_sitemap_urls(self, client: httpx.AsyncClient) -> List[str]:
        sitemap_candidates = [
            f"{self.base_site_url}/sitemap.xml",
            f"{self.base_site_url}/sitemap_index.xml",
            f"{self.base_site_url}/sitemap-index.xml",
        ]
        for sitemap_url in sitemap_candidates:
            try:
                r = await client.get(sitemap_url)
            except httpx.HTTPError:
                continue
            if r.status_code != 200:
                continue
            locs = re.findall(r"<loc>(.*?)</loc>", r.text)
            if locs:
                return locs
        return []

    @staticmethod
    def _normalize_text(value: str) -> str:
        if not isinstance(value, str):
            return value
        value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
        # Fix mojibake like "Р—Р°..." that appears when utf-8 text was decoded as cp1251.
        if any(ch in value for ch in ("Р", "С", "Ѓ", "Ñ", "Ð")):
            try:
                fixed = value.encode("cp1251", errors="replace").decode("utf-8", errors="replace")
                if fixed and fixed != value:
                    value = fixed
            except Exception:
                pass
        value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
        value = re.sub(r"^[^\wA-Za-zА-Яа-яЁё]+(?=Apple|Samsung|Xiaomi|Huawei|Honor|Realme|OnePlus|POCO|OPPO|Vivo)\s*", "", value, flags=re.IGNORECASE)
        return value

    def _extract_jsonld_products(self, html: str, page_url: str = "") -> List[Dict[str, Any]]:
        scripts = re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        products: List[Dict[str, Any]] = []

        def collect(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    collect(item)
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
                rating = (node.get("aggregateRating") or {}).get("ratingValue")
                reviews = (node.get("aggregateRating") or {}).get("reviewCount")
                link = node.get("url") or ""
                if link and link.startswith("/"):
                    link = self.base_site_url + link
                if not link:
                    link = page_url

                name = self._normalize_text(node.get("name", ""))

                if name and price is not None:
                    products.append(
                        {
                            "external_id": node.get("sku") or node.get("productID"),
                            "name": name,
                            "price": price,
                            "rating": rating,
                            "reviews": reviews,
                            "link": link,
                            "marketplace": "Freedom",
                        }
                    )

            for value in node.values():
                collect(value)

        for chunk in scripts:
            try:
                payload = json.loads(chunk.strip())
            except json.JSONDecodeError:
                continue
            collect(payload)

        return products

    @staticmethod
    def _token_present(haystack: str, token: str) -> bool:
        token = token.lower()
        if token.isdigit():
            return re.search(rf"(?<!\d){re.escape(token)}(?!\d)", haystack) is not None
        return re.search(rf"\b{re.escape(token)}\b", haystack) is not None

    @classmethod
    def _relevance_score(cls, item: Dict[str, Any], tokens: List[str]) -> int:
        text = f"{item.get('name', '')} {item.get('link', '')}".lower()
        normalized = re.sub(r"[^a-z0-9а-яё]+", " ", text)
        return sum(1 for token in tokens if cls._token_present(normalized, token))

    async def _parse_via_site_pages(
        self,
        client: httpx.AsyncClient,
        query: Optional[str],
        page: int,
    ) -> List[Dict[str, Any]]:
        if not query:
            return []

        tokens = self._split_tokens(query)
        if not tokens:
            return []

        sitemap_urls = await self._get_sitemap_urls(client)
        if not sitemap_urls:
            return []

        content_urls = [
            u for u in sitemap_urls
            if "/category/" in u or "/product/" in u or "/catalog/" in u
        ]

        def normalize_for_match(value: str) -> str:
            lowered = value.lower().replace("-", " ").replace("_", " ").replace("/", " ")
            return re.sub(r"[^a-z0-9а-яё]+", " ", lowered)

        def score(url: str) -> int:
            text = normalize_for_match(url)
            return sum(1 for token in tokens if self._token_present(text, token))

        query_variants = self._query_variants(query)
        intent_phone = any(("iphone" in qv or "apple" in qv) for qv in query_variants)

        if intent_phone:
            content_urls = [
                u for u in content_urls
                if any(x in u.lower() for x in ("/smartfony/", "iphone", "apple"))
            ] or content_urls

        content_urls.sort(key=score, reverse=True)
        start = (page - 1) * 8
        candidates = [u for u in content_urls if score(u) > 0][start:start + 12]
        if not candidates:
            return []

        products: List[Dict[str, Any]] = []
        for url in candidates:
            try:
                r = await client.get(url)
            except httpx.HTTPError as exc:
                self.last_attempts.append({"url": url, "error": str(exc)})
                continue
            self.last_attempts.append({"url": url, "status_code": r.status_code, "mode": "html"})
            if r.status_code != 200:
                continue
            html = r.content.decode("utf-8", errors="replace")
            products.extend(self._extract_jsonld_products(html, page_url=url))

        strict_required = min(2, len(tokens))
        strict_items: List[Dict[str, Any]] = []
        soft_items: List[Dict[str, Any]] = []

        for item in products:
            if not tokens:
                soft_items.append(item)
                continue

            score_value = self._relevance_score(item, tokens)
            if score_value >= strict_required:
                strict_items.append(item)
                continue

            non_numeric = [t for t in tokens if not t.isdigit()]
            if non_numeric and self._relevance_score(item, non_numeric) >= 1:
                soft_items.append(item)

        selected = strict_items if strict_items else soft_items
        selected = filter_marketplace_items(selected, query=query, limit=250)

        unique: Dict[str, Dict[str, Any]] = {}
        for item in selected:
            key = str(item.get("external_id") or item.get("link") or item.get("name"))
            if key and key not in unique:
                if not item.get("external_id"):
                    item["external_id"] = key
                unique[key] = item
        return list(unique.values())

    async def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.last_attempts = []
        search_keys = ["search", "q", "text", "query"] if query else [None]
        query_variants = self._query_variants(query or "") if query else [""]
        async with httpx.AsyncClient(
            headers=self.headers,
            cookies=self.cookies,
            timeout=self.timeout_s,
            follow_redirects=True,
        ) as client:
            for api_url in self.base_api_urls:
                for qv in query_variants:
                    for key in search_keys:
                        params: Dict[str, Any] = {"page": page}
                        if key and qv:
                            params[key] = qv

                        try:
                            r = await client.get(api_url, params=params)
                        except httpx.HTTPError as exc:
                            self.last_attempts.append(
                                {"url": api_url, "params": params, "error": str(exc)}
                            )
                            continue

                        self.last_attempts.append(
                            {"url": str(r.request.url), "status_code": r.status_code}
                        )

                        if r.status_code in (404, 405):
                            continue
                        if r.status_code == 403:
                            raise RuntimeError(
                                f"403 Forbidden от Freedom API. URL={str(r.request.url)}. "
                                f"Пример тела: {r.text[:200]!r}"
                            )
                        if r.status_code >= 400:
                            continue

                        try:
                            data = r.json()
                        except ValueError:
                            continue

                        products = self._extract_products(data)
                        if products:
                            return products

            # fallback: если API умер, пытаемся достать товары со страниц сайта
            page_products = await self._parse_via_site_pages(client, query=query, page=page)
            if page_products:
                return page_products

            attempted = "; ".join(
                [f"{item.get('url')} ({item.get('status_code', item.get('error'))})" for item in self.last_attempts]
            )
            raise RuntimeError(f"Freedom API не вернул товары. Проверенные варианты: {attempted}")

    async def parse_multiple_pages(
        self,
        pages: int = 1,
        query: Optional[str] = None,
        concurrency: int = 3,
        delay_s: float = 0.2,
    ) -> List[Dict[str, Any]]:
        """
        Асинхронно парсим N страниц.
        concurrency — сколько одновременных запросов (не ставь много, чтобы не словить бан).
        delay_s — небольшая задержка между батчами.
        """

        sem = asyncio.Semaphore(concurrency)
        results: List[List[Dict[str, Any]]] = []
        self.last_errors = []

        async def _worker(p: int) -> List[Dict[str, Any]]:
            async with sem:
                return await self.parse_page(p, query=query)

        # батчим по concurrency, чтобы контролировать нагрузку
        for start in range(1, pages + 1, concurrency):
            batch_pages = list(range(start, min(start + concurrency, pages + 1)))
            batch = await asyncio.gather(*[_worker(p) for p in batch_pages], return_exceptions=True)

            for b in batch:
                if isinstance(b, Exception):
                    self.last_errors.append(str(b))
                    continue
                results.append(b)

            await asyncio.sleep(delay_s)

        # flatten
        flat: List[Dict[str, Any]] = []
        for chunk in results:
            flat.extend(chunk)
        return flat
