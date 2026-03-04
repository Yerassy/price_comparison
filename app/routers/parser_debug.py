from typing import Any, Dict, List

from fastapi import APIRouter, Query

from app.parsers.freedom import FreedomParser
from app.parsers.kaspi import KaspiParser

router = APIRouter(prefix="/parsers", tags=["Parsers"])


@router.get("/kaspi-test")
def kaspi_test(
    query: str = Query(..., min_length=2),
    pages: int = Query(1, ge=1, le=5),
) -> Dict[str, Any]:
    parser = KaspiParser()
    products = parser.parse_multiple_pages(pages=pages, query=query)
    return {
        "parser": "kaspi",
        "query": query,
        "pages": pages,
        "count": len(products),
        "sample": products[:5],
        "attempts": parser.last_attempts,
        "errors": parser.last_errors,
        "debug": parser.last_debug,
    }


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

    return {
        "parser": "freedom",
        "query": query,
        "pages": pages,
        "count": len(products),
        "sample": products[:5],
        "attempts": parser.last_attempts,
        "errors": errors,
    }
