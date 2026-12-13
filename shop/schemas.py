from decimal import Decimal

from pydantic import BaseModel


class ProductEventSchema(BaseModel):
    id: int
    sku: str
    name: str
    price: Decimal
    stock: int
    low_stock_threshold: int
