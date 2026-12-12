from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from shop.models import Customer, Order, OrderItem, Product


class Command(BaseCommand):
    help = "Seed the database with sample customers, products and orders."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        alice, _ = Customer.objects.get_or_create(
            email="alice@example.com", defaults={"name": "Alice"}
        )
        bob, _ = Customer.objects.get_or_create(email="bob@example.com", defaults={"name": "Bob"})

        catalog = [
            ("PY-001", "Python mug", Decimal("12.50"), 40),
            ("DJ-001", "Django sticker pack", Decimal("4.00"), 100),
            ("PG-001", "Postgres elephant plush", Decimal("25.00"), 6),
        ]
        products = {
            sku: Product.objects.get_or_create(
                sku=sku, defaults={"name": name, "price": price, "stock": stock}
            )[0]
            for sku, name, price, stock in catalog
        }

        if not Order.objects.exists():
            order = Order.objects.create(customer=alice)
            for sku, qty in [("PY-001", 2), ("PG-001", 1)]:
                product = products[sku]
                OrderItem.objects.create(
                    order=order, product=product, quantity=qty, unit_price=product.price
                )
            Order.objects.create(customer=bob, status=Order.Status.PAID)

        self.stdout.write(self.style.SUCCESS("Seeded sample data."))
