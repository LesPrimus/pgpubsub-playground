from collections.abc import Sequence

from django.db import transaction

from events.domain import publish

from .domain_events import OrderPlaced
from .models import Customer, Order, OrderItem, Product


class OutOfStock(Exception):
    pass


def place_order(customer: Customer, lines: Sequence[tuple[Product, int]]) -> Order:
    """Create an order for ``(product, quantity)`` lines, taking the stock, and publish it."""
    with transaction.atomic():
        quantities = {product.pk: quantity for product, quantity in lines}
        # Lock in pk order so concurrent orders for the same products can't deadlock.
        products = Product.objects.select_for_update().filter(pk__in=quantities).order_by("pk")
        order = Order.objects.create(customer=customer)
        items = []
        for product in products:
            quantity = quantities[product.pk]
            if product.stock < quantity:
                raise OutOfStock(f"{product.sku}: {product.stock} left, {quantity} wanted")
            product.stock -= quantity
            product.save(update_fields=["stock", "updated_at"])
            items.append(
                OrderItem(order=order, product=product, quantity=quantity, unit_price=product.price)
            )
        OrderItem.objects.bulk_create(items)
        publish(
            OrderPlaced(
                order_id=order.pk,
                customer_id=customer.pk,
                customer_email=customer.email,
                total=sum((i.quantity * i.unit_price for i in items), start=0),
                item_count=len(items),
            ),
            object_id=str(order.pk),
        )
    return order
