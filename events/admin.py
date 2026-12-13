from django.contrib import admin

from .models import Event


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "topic",
        "type",
        "object_id",
        "created_at",
        "attempts",
        "processed_at",
        "failed_at",
    ]
    list_filter = ["topic", "type"]
    search_fields = ["object_id"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
