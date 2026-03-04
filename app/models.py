from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import relationship
from app.database import Base


class Marketplace(Base):
    __tablename__ = "marketplaces"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, nullable=False)
    base_url = Column(String, nullable=False)

    products = relationship("Product", back_populates="marketplace")


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    price = Column(Float, nullable=False)

    marketplace_id = Column(Integer, ForeignKey("marketplaces.id"))
    marketplace = relationship("Marketplace", back_populates="products")


class ParsedOffer(Base):
    __tablename__ = "parsed_offers"

    id = Column(Integer, primary_key=True, index=True)
    query = Column(String, nullable=False, index=True)
    query_key = Column(String, nullable=False, index=True)
    pages = Column(Integer, nullable=False, default=1, index=True)

    marketplace = Column(String, nullable=False, index=True)
    external_id = Column(String, nullable=True)
    name = Column(String, nullable=False)
    brand = Column(String, nullable=True)
    price = Column(Float, nullable=True, index=True)
    rating = Column(Float, nullable=True)
    reviews = Column(Integer, nullable=True)
    link = Column(String, nullable=True)

    fetched_at = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
