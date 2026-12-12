from django.contrib import admin

from .models import CentrifugoOutbox


@admin.register(CentrifugoOutbox)
class CentrifugoOutboxAdmin(admin.ModelAdmin):
    list_display = ["id", "method", "payload", "partition", "created_at"]
    list_filter = ["method"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
