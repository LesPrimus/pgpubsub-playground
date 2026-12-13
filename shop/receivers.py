from django.dispatch import receiver

from events.models import Event
from events.signals import model_event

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
