from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.offer_cache import (
    best_prices,
    fetch_live_offers,
    filter_offers_by_query,
    is_fresh,
    last_global_successful_update,
    load_cached_offers,
    load_recent_searches,
    load_related_cached_offers,
    popular_searches,
    normalize_query,
    save_cached_offers,
    save_search_history,
    summarize,
)

router = APIRouter(prefix="/compare", tags=["Compare"])


@router.get("/")
async def compare_prices(
    query: str = Query(..., min_length=2, description="Что ищем, например: iPhone 15"),
    pages: int = Query(1, ge=1, le=5),
    force_refresh: bool = Query(False, description="Игнорировать кэш и сходить в источники"),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query_key = normalize_query(query)
    cached_offers, cached_last_success = load_cached_offers(db=db, query_key=query_key, pages=pages)
    cached_offers = filter_offers_by_query(cached_offers, query=query)

    if cached_offers and not force_refresh and is_fresh(cached_last_success):
        best = best_prices(cached_offers)
        history = save_search_history(
            db=db,
            query=query,
            query_key=query_key,
            pages=pages,
            source="cache",
            offers=cached_offers,
            errors=[],
        )
        return {
            "query": query,
            "pages": pages,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "cache",
            "search_history_id": history.id,
            "last_successful_update": cached_last_success.isoformat() if cached_last_success else None,
            "summary": summarize(cached_offers),
            "offers": cached_offers,
            "best_prices": best,
            "errors": [],
        }

    live = await fetch_live_offers(query=query, pages=pages)
    live_offers: List[Dict[str, Any]] = filter_offers_by_query(live["offers"], query=query)
    live_errors: List[str] = live["errors"]

    if live_offers:
        last_success = save_cached_offers(
            db=db,
            query=query,
            query_key=query_key,
            pages=pages,
            offers=live_offers,
        )
        history = save_search_history(
            db=db,
            query=query,
            query_key=query_key,
            pages=pages,
            source="live",
            offers=live_offers,
            errors=live_errors,
        )
        best = best_prices(live_offers)
        return {
            "query": query,
            "pages": pages,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "live",
            "search_history_id": history.id,
            "last_successful_update": last_success.isoformat(),
            "summary": summarize(live_offers),
            "offers": live_offers,
            "best_prices": best,
            "errors": live_errors,
        }

    if cached_offers:
        best = best_prices(cached_offers)
        errors = live_errors or ["Live parsing failed, showing stale cache."]
        history = save_search_history(
            db=db,
            query=query,
            query_key=query_key,
            pages=pages,
            source="stale_cache",
            offers=cached_offers,
            errors=errors,
        )
        return {
            "query": query,
            "pages": pages,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "stale_cache",
            "search_history_id": history.id,
            "last_successful_update": cached_last_success.isoformat() if cached_last_success else None,
            "summary": summarize(cached_offers),
            "offers": cached_offers,
            "best_prices": best,
            "errors": errors,
        }

    fallback_offers, fallback_last_success = load_related_cached_offers(db=db, query=query)
    if fallback_offers:
        best = best_prices(fallback_offers)
        errors = (live_errors or []) + [
            "Live parsing did not find items, showing saved offers from previous searches."
        ]
        history = save_search_history(
            db=db,
            query=query,
            query_key=query_key,
            pages=pages,
            source="fallback_cache",
            offers=fallback_offers,
            errors=errors,
        )
        return {
            "query": query,
            "pages": pages,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "fallback_cache",
            "search_history_id": history.id,
            "last_successful_update": fallback_last_success.isoformat() if fallback_last_success else None,
            "summary": summarize(fallback_offers),
            "offers": fallback_offers,
            "best_prices": best,
            "errors": errors,
        }

    global_last = last_global_successful_update(db)
    errors = live_errors or ["No cached data and no live offers found."]
    history = save_search_history(
        db=db,
        query=query,
        query_key=query_key,
        pages=pages,
        source="empty",
        offers=[],
        errors=errors,
    )
    return {
        "query": query,
        "pages": pages,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "empty",
        "search_history_id": history.id,
        "last_successful_update": global_last.isoformat() if global_last else None,
        "summary": summarize([]),
        "offers": [],
        "best_prices": [],
        "errors": errors,
    }


@router.get("/history")
def search_history(
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return {
        "recent": load_recent_searches(db=db, limit=limit),
        "popular": popular_searches(db=db, limit=limit),
    }
