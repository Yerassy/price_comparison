from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from app.database import engine
from app import models
from app.routers import compare, marketplace, parser_debug, product
from app.services.cache_scheduler import start_scheduler, stop_scheduler

models.Base.metadata.create_all(bind=engine)

app = FastAPI()

app.include_router(product.router)
app.include_router(marketplace.router)
app.include_router(compare.router)
app.include_router(parser_debug.router)

static_dir = Path(__file__).resolve().parent / "static"
index_file = static_dir / "index.html"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(index_file)


@app.get("/health", include_in_schema=False)
def health_check():
    return {"status": "ok"}


@app.on_event("startup")
async def on_startup():
    start_scheduler()


@app.on_event("shutdown")
async def on_shutdown():
    stop_scheduler()
