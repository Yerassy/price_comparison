import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import ParsedOffer
from app.parsers.freedom import FreedomParser
from app.parsers.kaspi import KaspiParser


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", (query or "").strip().lower())


def to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ]+", " ", (name or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def best_prices(offers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for offer in offers:
        name = offer.get("name")
        price = to_float(offer.get("price"))
        if not name or price is None:
            continue

        key = normalize_name(name)
        if not key:
            continue

        bucket = grouped.setdefault(
            key,
            {"name": name, "min_price": price, "offers": []},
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


def summarize(offers: List[Dict[str, Any]]) -> Dict[str, int]:
    kaspi_count = sum(1 for o in offers if (o.get("marketplace") or "").lower() == "kaspi")
    freedom_count = sum(1 for o in offers if (o.get("marketplace") or "").lower() == "freedom")
    return {
        "kaspi_count": kaspi_count,
        "freedom_count": freedom_count,
        "total_offers": len(offers),
        "best_items": len(best_prices(offers)),
    }


async def fetch_live_offers(query: str, pages: int) -> Dict[str, Any]:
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

    offers: List[Dict[str, Any]] = []
    if isinstance(kaspi_result, Exception):
        errors.append(f"Kaspi parser error: {kaspi_result}")
    else:
        offers.extend(kaspi_result)
        if kaspi_parser.last_errors:
            errors.extend([f"Kaspi parser error: {msg}" for msg in kaspi_parser.last_errors[:3]])

    if isinstance(freedom_result, Exception):
        errors.append(f"Freedom parser error: {freedom_result}")
    else:
        offers.extend(freedom_result)
        if freedom_parser.last_errors:
            errors.extend([f"Freedom parser error: {msg}" for msg in freedom_parser.last_errors[:3]])

    offers.sort(key=lambda x: to_float(x.get("price")) or float("inf"))
    return {"offers": offers[:250], "errors": errors}


def load_cached_offers(
    db: Session,
    query_key: str,
    pages: int,
) -> Tuple[List[Dict[str, Any]], datetime | None]:
    rows = (
        db.query(ParsedOffer)
        .filter(ParsedOffer.query_key == query_key, ParsedOffer.pages == pages)
        .order_by(ParsedOffer.price.is_(None), ParsedOffer.price.asc(), ParsedOffer.id.asc())
        .all()
    )
    if not rows:
        return [], None

    offers: List[Dict[str, Any]] = []
    for row in rows:
        offers.append(
            {
                "external_id": row.external_id,
                "name": row.name,
                "brand": row.brand,
                "price": row.price,
                "rating": row.rating,
                "reviews": row.reviews,
                "link": row.link,
                "marketplace": row.marketplace,
            }
        )

    last_success = max((r.fetched_at for r in rows), default=None)
    return offers, last_success


def save_cached_offers(
    db: Session,
    query: str,
    query_key: str,
    pages: int,
    offers: List[Dict[str, Any]],
) -> datetime:
    fetched_at = datetime.now(timezone.utc)
    db.query(ParsedOffer).filter(
        ParsedOffer.query_key == query_key,
        ParsedOffer.pages == pages,
    ).delete(synchronize_session=False)

    for offer in offers:
        db.add(
            ParsedOffer(
                query=query,
                query_key=query_key,
                pages=pages,
                marketplace=(offer.get("marketplace") or "Unknown"),
                external_id=str(offer.get("external_id")) if offer.get("external_id") is not None else None,
                name=(offer.get("name") or "Unknown"),
                brand=offer.get("brand"),
                price=to_float(offer.get("price")),
                rating=to_float(offer.get("rating")),
                reviews=int(offer["reviews"]) if str(offer.get("reviews", "")).isdigit() else None,
                link=offer.get("link"),
                fetched_at=fetched_at,
            )
        )

    db.commit()
    return fetched_at


def is_fresh(last_success: datetime | None) -> bool:
    if not last_success:
        return False
    ttl_minutes = int(os.getenv("CACHE_TTL_MINUTES", "120"))
    return datetime.now(timezone.utc) - last_success <= timedelta(minutes=ttl_minutes)


def last_global_successful_update(db: Session) -> datetime | None:
    return db.query(func.max(ParsedOffer.fetched_at)).scalar()
