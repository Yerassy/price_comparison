from sqlalchemy import Column, Integer, String, Boolean
from app.database import Base

class Marketplace(Base):
    __tablename__ = "marketplaces"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    base_url = Column(String)
    is_active = Column(Boolean, default=True)
