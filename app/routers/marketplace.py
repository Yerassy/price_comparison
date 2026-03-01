from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import Marketplace
from app.schemas import MarketplaceCreate, Marketplace as MarketplaceSchema

router = APIRouter(
    prefix="/marketplaces",
    tags=["Marketplaces"]
)


@router.post("/")
def create_marketplace(
    marketplace: MarketplaceCreate,
    db: Session = Depends(get_db)
):
    db_marketplace = Marketplace(**marketplace.dict())
    db.add(db_marketplace)
    db.commit()
    db.refresh(db_marketplace)
    return db_marketplace


@router.get("/")
def get_marketplaces(db: Session = Depends(get_db)):
    return db.query(Marketplace).all()