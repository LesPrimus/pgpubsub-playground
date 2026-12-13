from django.dispatch import receiver

from events.models import Event
from events.signals import domain_event, model_event

from .domain_events import OrderPlaced
from .models import OrderItem


@receiver(model_event, sender=OrderItem)
def on_order_item(sender, event, type, old, new, **kwargs):
    match type:
        case Event.Type.CREATED:
            print(f"{new.customer_name} added {new.quantity} x {new.product_sku} ({new.path})")
        case Event.Type.UPDATED if old.quantity != new.quantity:
            print(f"item {new.id}: quantity {old.quantity} -> {new.quantity}")
        case Event.Type.DELETED:
            print(f"item {old.id} removed from order {old.order_id}")


@receiver(domain_event, sender=OrderPlaced)
def on_order_placed(sender, event, data: OrderPlaced, **kwargs):
    print(
        f"order {data.order_id} placed by {data.customer_email}: "
        f"{data.item_count} items, total {data.total}"
    )
