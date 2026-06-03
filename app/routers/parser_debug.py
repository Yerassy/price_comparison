import asyncio
from time import perf_counter
from typing import Any, Awaitable, Callable, Dict, List

from fastapi import APIRouter, Query

from app.parsers.freedom import FreedomParser
from app.parsers.kaspi import KaspiParser
from app.parsers.mechta import MechtaParser
from app.parsers.sulpak import SulpakParser
from app.parsers.technodom import TechnodomParser

router = APIRouter(prefix="/parsers", tags=["Parsers"])


def _parser_report(
    parser_name: str,
    query: str,
    pages: int,
    products: List[Dict[str, Any]],
    attempts: List[Dict[str, Any]],
    errors: List[str],
    debug: Dict[str, Any] | None = None,
    started_at: float | None = None,
    extra: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    first_attempt = attempts[0] if attempts else None
    last_attempt = attempts[-1] if attempts else None
    elapsed_ms = round((perf_counter() - started_at) * 1000, 2) if started_at else None
    report: Dict[str, Any] = {
        "parser": parser_name,
        "query": query,
        "pages": pages,
        "count": len(products),
        "sample": products[:5],
        "first_attempt": first_attempt,
        "last_attempt": last_attempt,
        "attempts": attempts,
        "errors": errors,
        "debug": debug or {},
    }
    if elapsed_ms is not None:
        report["elapsed_ms"] = elapsed_ms
    if extra:
        report.update(extra)
    return report


async def _run_sync_parser(
    parser_name: str,
    query: str,
    pages: int,
    parser_factory: Callable[[], Any],
) -> Dict[str, Any]:
    parser = parser_factory()
    started_at = perf_counter()
    errors: List[str] = []
    products: List[Dict[str, Any]] = []

    try:
        products = await asyncio.to_thread(parser.parse_multiple_pages, pages, query)
    except Exception as exc:
        errors.append(str(exc))

    errors.extend(getattr(parser, "last_errors", []) or [])
    return _parser_report(
        parser_name=parser_name,
        query=query,
        pages=pages,
        products=products,
        attempts=getattr(parser, "last_attempts", []) or [],
        errors=errors,
        debug=getattr(parser, "last_debug", {}) or {},
        started_at=started_at,
    )


async def _run_freedom_parser(query: str, pages: int) -> Dict[str, Any]:
    parser = FreedomParser()
    started_at = perf_counter()
    errors: List[str] = []
    products: List[Dict[str, Any]] = []

    try:
        products = await parser.parse_multiple_pages(pages=pages, query=query, concurrency=2)
    except Exception as exc:
        errors.append(str(exc))

    errors.extend(parser.last_errors or [])
    return _parser_report(
        parser_name="freedom",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=errors,
        started_at=started_at,
    )


@router.get("/kaspi-test")
def kaspi_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    parser = KaspiParser()
    products = parser.parse_multiple_pages(pages=pages, query=query)
    return _parser_report(
        parser_name="kaspi",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=parser.last_errors,
        debug=parser.last_debug,
    )


@router.get("/freedom-test")
async def freedom_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    parser = FreedomParser()
    errors: List[str] = []
    products: List[Dict[str, Any]] = []

    try:
        products = await parser.parse_multiple_pages(pages=pages, query=query, concurrency=2)
    except Exception as exc:
        errors.append(str(exc))

    errors.extend(parser.last_errors or [])
    return _parser_report(
        parser_name="freedom",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=errors,
    )


@router.get("/sulpak-test")
def sulpak_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
    cookie_string: str | None = Query(None, description="Например: city_id=1"),
) -> Dict[str, Any]:
    parser = SulpakParser(cookie_string=cookie_string)
    products = parser.parse_multiple_pages(pages=pages, query=query)
    return _parser_report(
        parser_name="sulpak",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=parser.last_errors,
        debug=parser.last_debug,
        extra={"cookies_used": list(parser.cookies.keys())},
    )


@router.get("/technodom-test")
def technodom_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    parser = TechnodomParser()
    products = parser.parse_multiple_pages(pages=pages, query=query)
    return _parser_report(
        parser_name="technodom",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=parser.last_errors,
        debug=parser.last_debug,
    )


@router.get("/mechta-test")
def mechta_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    parser = MechtaParser()
    products = parser.parse_multiple_pages(pages=pages, query=query)
    return _parser_report(
        parser_name="mechta",
        query=query,
        pages=pages,
        products=products,
        attempts=parser.last_attempts,
        errors=parser.last_errors,
        debug=parser.last_debug,
    )


@router.get("/test-all")
async def test_all_parsers(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    started_at = perf_counter()
    tasks: List[Awaitable[Dict[str, Any]]] = [
        _run_sync_parser("kaspi", query, pages, KaspiParser),
        _run_freedom_parser(query, pages),
        _run_sync_parser("mechta", query, pages, MechtaParser),
        _run_sync_parser("sulpak", query, pages, SulpakParser),
        _run_sync_parser("technodom", query, pages, TechnodomParser),
    ]
    results = await asyncio.gather(*tasks)

    return {
        "query": query,
        "pages": pages,
        "total_count": sum(item["count"] for item in results),
        "elapsed_ms": round((perf_counter() - started_at) * 1000, 2),
        "parsers": {item["parser"]: item for item in results},
    }
