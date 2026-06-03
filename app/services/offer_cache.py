import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import ParsedOffer, SearchHistory
from app.parsers.freedom import FreedomParser
from app.parsers.kaspi import KaspiParser
from app.parsers.mechta import MechtaParser
from app.parsers.sulpak import SulpakParser
from app.parsers.technodom import TechnodomParser
from app.services.search_relevance import (
    filter_marketplace_items,
    normalize_query,
)


def filter_offers_by_query(offers: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
    return filter_marketplace_items(offers, query=query, limit=250)


def to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def clean_offer_name(name: str | None) -> str | None:
    if not isinstance(name, str):
        return name
    value = name.strip()
    value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
    if any(ch in value for ch in ("Р", "С", "Ѓ", "Ñ", "Ð")):
        try:
            fixed = value.encode("cp1251", errors="replace").decode("utf-8", errors="replace")
            if fixed and fixed != value:
                value = fixed
        except Exception:
            pass
    value = re.sub(r"^[\uFFFD\x00-\x1f\s]+", "", value).strip()
    value = re.sub(
        r"^[^\wA-Za-zА-Яа-яЁё]+(?=Apple|Samsung|Xiaomi|Huawei|Honor|Realme|OnePlus|POCO|OPPO|Vivo)\s*",
        "",
        value,
        flags=re.IGNORECASE,
    )
    return value


def normalize_name(name: str) -> str:
    cleaned_name = clean_offer_name(name) or ""
    cleaned = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ]+", " ", cleaned_name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def best_prices(offers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for offer in offers:
        name = clean_offer_name(offer.get("name"))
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
    mechta_count = sum(1 for o in offers if (o.get("marketplace") or "").lower() == "mechta")
    sulpak_count = sum(1 for o in offers if (o.get("marketplace") or "").lower() == "sulpak")
    technodom_count = sum(1 for o in offers if (o.get("marketplace") or "").lower() == "technodom")
    return {
        "kaspi_count": kaspi_count,
        "freedom_count": freedom_count,
        "mechta_count": mechta_count,
        "sulpak_count": sulpak_count,
        "technodom_count": technodom_count,
        "total_offers": len(offers),
        "best_items": len(best_prices(offers)),
    }


def save_search_history(
    db: Session,
    query: str,
    query_key: str,
    pages: int,
    source: str,
    offers: List[Dict[str, Any]],
    errors: List[str] | None = None,
) -> SearchHistory:
    row = SearchHistory(
        query=query,
        query_key=query_key,
        pages=pages,
        source=source,
        offers_count=len(offers),
        best_items_count=len(best_prices(offers)),
        errors="\n".join(errors or []) or None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def load_recent_searches(db: Session, limit: int = 10) -> List[Dict[str, Any]]:
    rows = (
        db.query(SearchHistory)
        .order_by(SearchHistory.created_at.desc(), SearchHistory.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "query": row.query,
            "pages": row.pages,
            "source": row.source,
            "offers_count": row.offers_count,
            "best_items_count": row.best_items_count,
            "errors": row.errors.splitlines() if row.errors else [],
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


def popular_searches(db: Session, limit: int = 10) -> List[Dict[str, Any]]:
    rows = (
        db.query(
            SearchHistory.query_key,
            func.max(SearchHistory.query).label("query"),
            func.count(SearchHistory.id).label("search_count"),
            func.max(SearchHistory.created_at).label("last_searched_at"),
        )
        .group_by(SearchHistory.query_key)
        .order_by(func.count(SearchHistory.id).desc(), func.max(SearchHistory.created_at).desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "query": row.query,
            "query_key": row.query_key,
            "search_count": row.search_count,
            "last_searched_at": row.last_searched_at.isoformat() if row.last_searched_at else None,
        }
        for row in rows
    ]


async def fetch_live_offers(query: str, pages: int) -> Dict[str, Any]:
    parser_mode = os.getenv("PARSER_MODE", "auto").lower()
    parser_timeout_s = float(os.getenv("LIVE_PARSER_TIMEOUT_SECONDS", "30"))
    kaspi_parser = KaspiParser(timeout_s=parser_timeout_s)
    freedom_parser = FreedomParser(
        city_cookie_value=os.getenv("FREEDOM_CITY_COOKIE"),
        timeout_s=parser_timeout_s,
    )
    mechta_parser = MechtaParser(timeout_s=parser_timeout_s)
    sulpak_parser = SulpakParser(timeout_s=parser_timeout_s, parser_mode=parser_mode)
    technodom_parser = TechnodomParser(timeout_s=parser_timeout_s)
    errors: List[str] = []

    async def run_parser(label: str, parser: Any, parser_call: Any) -> Tuple[str, Any, Exception | None]:
        try:
            result = await asyncio.wait_for(parser_call, timeout=parser_timeout_s)
            return label, result, None
        except TimeoutError as exc:
            return label, [], exc
        except Exception as exc:
            return label, [], exc

    def parser_error_details(parser: Any) -> str:
        details = [
            str(error).strip()
            for error in (getattr(parser, "last_errors", None) or [])
            if str(error).strip()
        ]
        return f": {'; '.join(details[:3])}" if details else "."

    parser_calls = [
        ("Kaspi", kaspi_parser, asyncio.to_thread(kaspi_parser.parse_multiple_pages, pages, query)),
        ("Freedom", freedom_parser, freedom_parser.parse_multiple_pages(pages=pages, query=query, concurrency=2)),
        ("Mechta", mechta_parser, asyncio.to_thread(mechta_parser.parse_multiple_pages, pages, query)),
        ("Sulpak", sulpak_parser, asyncio.to_thread(sulpak_parser.parse_multiple_pages, pages, query)),
        ("Technodom", technodom_parser, asyncio.to_thread(technodom_parser.parse_multiple_pages, pages, query)),
    ]

    results = await asyncio.gather(
        *(run_parser(label, parser, call) for label, parser, call in parser_calls),
        return_exceptions=False,
    )

    offers: List[Dict[str, Any]] = []
    for label, result, exc in results:
        if exc is not None:
            if isinstance(exc, TimeoutError):
                errors.append(f"{label} parser timed out after {parser_timeout_s:g}s.")
            else:
                errors.append(f"{label} parser temporarily unavailable for this query: {exc}")
            continue

        parser = next(p for current_label, p, _ in parser_calls if current_label == label)
        result = result or []
        offers.extend(result)
        if getattr(parser, "last_errors", None) and not result:
            errors.append(f"{label} parser returned no items{parser_error_details(parser)}")

    offers = filter_offers_by_query(offers, query=query)
    return {"offers": offers, "errors": errors}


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
                "name": clean_offer_name(row.name),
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


def load_related_cached_offers(
    db: Session,
    query: str,
    limit: int = 250,
) -> Tuple[List[Dict[str, Any]], datetime | None]:
    scan_limit = int(os.getenv("CACHE_FALLBACK_SCAN_LIMIT", "2000"))
    rows = (
        db.query(ParsedOffer)
        .order_by(ParsedOffer.fetched_at.desc(), ParsedOffer.id.desc())
        .limit(scan_limit)
        .all()
    )
    if not rows:
        return [], None

    offers = [
        {
            "external_id": row.external_id,
            "name": clean_offer_name(row.name),
            "brand": row.brand,
            "price": row.price,
            "rating": row.rating,
            "reviews": row.reviews,
            "link": row.link,
            "marketplace": row.marketplace,
        }
        for row in rows
    ]
    filtered = filter_offers_by_query(offers, query=query)[:limit]
    if not filtered:
        return [], None
    return filtered, max((row.fetched_at for row in rows), default=None)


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
                name=(clean_offer_name(offer.get("name")) or "Unknown"),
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
