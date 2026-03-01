from sqlalchemy import Column, Integer, Float, String, ForeignKey, DateTime
from sqlalchemy.sql import func
from app.database import Base

class Price(Base):
    __tablename__ = "prices"

    id = Column(Integer, primary_key=True, index=True)
    marketplace_product_id = Column(Integer, ForeignKey("marketplace_products.id"))
    price_value = Column(Float)
    currency = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
