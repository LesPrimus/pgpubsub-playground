from decimal import Decimal

from events.domain import DomainEvent


class OrderPlaced(DomainEvent):
    topic = "order.placed"

    order_id: int
    customer_id: int
    customer_email: str
    total: Decimal
    item_count: int
