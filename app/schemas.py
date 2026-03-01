from pydantic import BaseModel

# Для создания маркетплейса (POST)
class MarketplaceCreate(BaseModel):
    name: str
    base_url: str

# Для возврата маркетплейса (GET)
class Marketplace(BaseModel):
    id: int
    name: str
    base_url: str

    class Config:
        orm_mode = True


# Для продуктов
class ProductCreate(BaseModel):
    name: str
    price: float
    marketplace_id: int

class Product(BaseModel):
    id: int
    name: str
    price: float
    marketplace_id: int

    class Config:
        orm_mode = True