from decimal import Decimal

from pydantic import BaseModel

from events.domain import domain_event


@domain_event("order.placed")
class OrderPlaced(BaseModel):
    order_id: int
    customer_id: int
    customer_email: str
    total: Decimal
    item_count: int
