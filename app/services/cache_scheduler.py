import os
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.database import SessionLocal
from app.services.offer_cache import fetch_live_offers, normalize_query, save_cached_offers

scheduler: AsyncIOScheduler | None = None


def _popular_queries() -> list[str]:
    raw = os.getenv("POPULAR_QUERIES", "iphone 15,samsung galaxy s24,airpods pro")
    return [q.strip() for q in raw.split(",") if q.strip()]


async def refresh_popular_queries_job() -> None:
    pages = int(os.getenv("CACHE_PRELOAD_PAGES", "1"))
    for query in _popular_queries():
        db = SessionLocal()
        try:
            result = await fetch_live_offers(query=query, pages=pages)
            offers = result["offers"]
            if offers:
                save_cached_offers(
                    db=db,
                    query=query,
                    query_key=normalize_query(query),
                    pages=pages,
                    offers=offers,
                )
        finally:
            db.close()


def start_scheduler() -> None:
    global scheduler
    if scheduler and scheduler.running:
        return

    scheduler = AsyncIOScheduler(timezone=os.getenv("SCHEDULER_TIMEZONE", "Asia/Almaty"))
    cron_expr = os.getenv("CACHE_REFRESH_CRON", "*/30 * * * *")
    try:
        trigger = CronTrigger.from_crontab(cron_expr)
    except Exception:
        trigger = CronTrigger(minute="*/30")

    scheduler.add_job(
        refresh_popular_queries_job,
        trigger=trigger,
        id="refresh-popular-queries",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    if os.getenv("RUN_REFRESH_ON_STARTUP", "1") == "1":
        scheduler.add_job(
            refresh_popular_queries_job,
            trigger="date",
            run_date=datetime.now(timezone.utc) + timedelta(seconds=3),
            id="refresh-on-startup",
            replace_existing=True,
        )

    scheduler.start()


def stop_scheduler() -> None:
    global scheduler
    if scheduler:
        scheduler.shutdown(wait=False)
        scheduler = None
