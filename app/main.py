from fastapi import FastAPI
from app.database import engine
from app import models
from app.routers import product, marketplace

models.Base.metadata.create_all(bind=engine)

app = FastAPI()

app.include_router(product.router)
app.include_router(marketplace.router)