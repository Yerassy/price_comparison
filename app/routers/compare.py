import asyncio
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Query

from app.parsers.freedom import FreedomParser
from app.parsers.kaspi import KaspiParser

router = APIRouter(prefix="/compare", tags=["Compare"])


def _normalize_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ]+", " ", (name or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _best_prices(offers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for offer in offers:
        name = offer.get("name")
        price = _to_float(offer.get("price"))
        if not name or price is None:
            continue

        key = _normalize_name(name)
        if not key:
            continue

        bucket = grouped.setdefault(
            key,
            {
                "name": name,
                "min_price": price,
                "offers": [],
            },
        )

        if price < bucket["min_price"]:
            bucket["min_price"] = price
            bucket["name"] = name

        bucket["offers"].append(
            {
                "marketplace": offer.get("marketplace"),
                "price": price,
                "link": offer.get("link"),
            }
        )

    result = list(grouped.values())
    result.sort(key=lambda x: x["min_price"])
    return result[:100]


@router.get("/")
async def compare_prices(
    query: str = Query(..., min_length=2, description="Что ищем, например: iPhone 15"),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    kaspi_parser = KaspiParser()
    freedom_parser = FreedomParser(city_cookie_value=os.getenv("FREEDOM_CITY_COOKIE"))

    errors: List[str] = []

    kaspi_task = asyncio.to_thread(kaspi_parser.parse_multiple_pages, pages, query)
    freedom_task = freedom_parser.parse_multiple_pages(pages=pages, query=query, concurrency=2)

    kaspi_result, freedom_result = await asyncio.gather(
        kaspi_task,
        freedom_task,
        return_exceptions=True,
    )

    kaspi_products: List[Dict[str, Any]] = []
    freedom_products: List[Dict[str, Any]] = []

    if isinstance(kaspi_result, Exception):
        errors.append(f"Kaspi parser error: {kaspi_result}")
    else:
        kaspi_products = kaspi_result

    if isinstance(freedom_result, Exception):
        errors.append(f"Freedom parser error: {freedom_result}")
    else:
        freedom_products = freedom_result
        if freedom_parser.last_errors:
            errors.extend([f"Freedom parser error: {msg}" for msg in freedom_parser.last_errors])

    offers = kaspi_products + freedom_products
    offers.sort(key=lambda x: _to_float(x.get("price")) or float("inf"))

    best_prices = _best_prices(offers)

    return {
        "query": query,
        "pages": pages,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "kaspi_count": len(kaspi_products),
            "freedom_count": len(freedom_products),
            "total_offers": len(offers),
            "best_items": len(best_prices),
        },
        "offers": offers[:250],
        "best_prices": best_prices,
        "errors": errors,
    }
