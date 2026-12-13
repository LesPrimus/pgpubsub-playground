from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, computed_field

from events.emit import Source


class ProductEventSchema(BaseModel):
    id: int
    sku: str
    name: str
    price: Decimal
    stock: int
    low_stock_threshold: int


class OrderItemEventSchema(BaseModel):
    id: int
    order_id: int
    product_id: int
    quantity: int
    unit_price: Decimal
    # copied from related rows when the item changes (snapshot), via LEFT JOINs
    order_status: Annotated[str | None, Source("order__status")]
    customer_name: Annotated[str | None, Source("order__customer__name")]
    customer_email: Annotated[str | None, Source("order__customer__email")]
    product_sku: Annotated[str | None, Source("product__sku")]
    product_name: Annotated[str | None, Source("product__name")]

    @computed_field
    @property
    def path(self) -> list[str]:
        """Where the item sits: its order, then itself, e.g. ["order:89", "pk:78"]."""
        return [f"order:{self.order_id}", f"pk:{self.id}"]
