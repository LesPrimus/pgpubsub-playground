from django.dispatch import Signal

# Sent by `manage.py run_events` once per event, with sender=<the model class>:
#   event: Event                      the app_event row
#   type:  Event.Type                 created | updated | deleted
#   old:   <schema> | None            payload["old"], validated with the model's EmitEvents schema
#   new:   <schema> | None            payload["new"], likewise
# Receivers may be sync or async; both run inside the transaction that marks the event
# processed, so a receiver's DB writes commit or roll back together with it.
model_event = Signal()

# Sent by `manage.py run_events` once per domain event, with sender=<the DomainEvent class>:
#   event: Event                      the app_event row
#   data:  <DomainEvent>              the payload, validated with the event class
# Same transaction rules as model_event.
domain_event = Signal()
