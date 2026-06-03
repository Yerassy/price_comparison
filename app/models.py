from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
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
    description = Column(String, nullable=True)
    category = Column(String, nullable=True)
    price = Column(Float, nullable=False)

    marketplace_id = Column(Integer, ForeignKey("marketplaces.id"))
    marketplace = relationship("Marketplace", back_populates="products")

    prices = relationship("Price", back_populates="product")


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


class SearchHistory(Base):
    __tablename__ = "search_history"

    id = Column(Integer, primary_key=True, index=True)
    query = Column(String, nullable=False, index=True)
    query_key = Column(String, nullable=False, index=True)
    pages = Column(Integer, nullable=False, default=1, index=True)
    source = Column(String, nullable=False, index=True)
    offers_count = Column(Integer, nullable=False, default=0)
    best_items_count = Column(Integer, nullable=False, default=0)
    errors = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )


class Source(Base):
    __tablename__ = "sources"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, nullable=False, index=True)
    base_url = Column(String, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)

    prices = relationship("Price", back_populates="source")


class Price(Base):
    __tablename__ = "prices"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    source_id = Column(Integer, ForeignKey("sources.id"), nullable=False, index=True)
    value = Column(Float, nullable=False, index=True)
    currency = Column(String, nullable=False, default="KZT")
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    product = relationship("Product", back_populates="prices")
    source = relationship("Source", back_populates="prices")
    history = relationship("PriceHistory", back_populates="price")


class PriceHistory(Base):
    __tablename__ = "price_history"

    id = Column(Integer, primary_key=True, index=True)
    price_id = Column(Integer, ForeignKey("prices.id"), nullable=False, index=True)
    old_value = Column(Float, nullable=True)
    new_value = Column(Float, nullable=False)
    changed_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    price = relationship("Price", back_populates="history")
