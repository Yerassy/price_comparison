import unittest
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import ParsedOffer
from app.services.offer_cache import load_related_cached_offers


class OfferCacheFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)

    def test_load_related_cached_offers_filters_saved_offers_by_query(self) -> None:
        db = self.Session()
        now = datetime.now(timezone.utc)
        db.add_all(
            [
                ParsedOffer(
                    query="iphone 16",
                    query_key="iphone 16",
                    pages=1,
                    marketplace="Test",
                    name="Apple iPhone 16 128GB Black",
                    price=449990,
                    link="https://example.test/iphone-16",
                    fetched_at=now,
                ),
                ParsedOffer(
                    query="macbook air",
                    query_key="macbook air",
                    pages=1,
                    marketplace="Test",
                    name="Apple MacBook Air M2",
                    price=489990,
                    link="https://example.test/macbook-air",
                    fetched_at=now,
                ),
            ]
        )
        db.commit()

        offers, last_success = load_related_cached_offers(db=db, query="iphone 16")

        self.assertIsNotNone(last_success)
        self.assertEqual([offer["name"] for offer in offers], ["Apple iPhone 16 128GB Black"])


if __name__ == "__main__":
    unittest.main()
