import asyncio
import os
from typing import Any, Dict, List, Optional

import httpx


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
        self.base_api_url = base_api_url
        self.base_site_url = base_site_url
        self.timeout_s = timeout_s

        city_cookie = city_cookie_value or os.getenv("FREEDOM_CITY_COOKIE", "")
        self.cookies = {"city": city_cookie} if city_cookie else {}

        # Заголовки как у браузера (часто помогают убрать 403)
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/123.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": self.base_site_url + "/",
            "Origin": self.base_site_url,
        }

    async def parse_page(self, page: int = 1, query: Optional[str] = None) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"page": page}
        if query:
            params["search"] = query

        async with httpx.AsyncClient(
            headers=self.headers,
            cookies=self.cookies,
            timeout=self.timeout_s,
            follow_redirects=True,
        ) as client:
            r = await client.get(self.base_api_url, params=params)

            # Если 403 — покажем полезную диагностику
            if r.status_code == 403:
                raise RuntimeError(
                    f"403 Forbidden от Freedom API. "
                    f"Нужно больше cookies/headers. "
                    f"URL={str(r.request.url)}. "
                    f"Пример тела (первые 200): {r.text[:200]!r}"
                )

            r.raise_for_status()

            data = r.json()
            items = (
                data.get("products")
                or data.get("items")
                or (data.get("data") or {}).get("products")
                or []
            )

            products: List[Dict[str, Any]] = []
            for item in items:
                # ПОЛЯ могут отличаться — мы берём безопасно через .get()
                product_url = item.get("url") or item.get("link") or ""
                if product_url and product_url.startswith("/"):
                    product_url = self.base_site_url + product_url
                elif product_url and product_url.startswith("http") is False:
                    product_url = self.base_site_url + "/" + product_url.lstrip("/")

                products.append(
                    {
                        "external_id": item.get("id"),
                        "name": item.get("name"),
                        "price": item.get("price"),
                        "rating": item.get("rating"),
                        "reviews": item.get("reviews") or item.get("reviews_count"),
                        "link": product_url,
                        "marketplace": "Freedom",
                    }
                )

            return products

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

        async def _worker(p: int) -> List[Dict[str, Any]]:
            async with sem:
                return await self.parse_page(p, query=query)

        # батчим по concurrency, чтобы контролировать нагрузку
        for start in range(1, pages + 1, concurrency):
            batch_pages = list(range(start, min(start + concurrency, pages + 1)))
            batch = await asyncio.gather(*[_worker(p) for p in batch_pages], return_exceptions=True)

            for b in batch:
                if isinstance(b, Exception):
                    # не падаем всем парсером, а показываем ошибку и идём дальше
                    print(f"[FreedomParser] Ошибка: {b}")
                    continue
                results.append(b)

            await asyncio.sleep(delay_s)

        # flatten
        flat: List[Dict[str, Any]] = []
        for chunk in results:
            flat.extend(chunk)
        return flat
