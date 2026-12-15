from django import forms
from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from apps.polls import logic
from apps.polls.forms import LinesField
from apps.polls.models import Proxy, Question, Room


class ManagerAccessMixin:
    """Whoever may run voting rooms (the current board, superusers, the manage_rooms permission) may also edit
    them in the admin, without having to hand out model permissions every board year."""

    def has_module_permission(self, request):
        return logic.can_manage(request.user)

    def has_view_permission(self, request, obj=None):
        return logic.can_manage(request.user)

    def has_add_permission(self, request, *args):
        return logic.can_manage(request.user)

    def has_change_permission(self, request, obj=None):
        return logic.can_manage(request.user)

    def has_delete_permission(self, request, obj=None):
        return logic.can_manage(request.user)


class QuestionForm(forms.ModelForm):
    options = LinesField(required=False, help_text="One per line. For a grid: the columns, e.g. Yes / No / Abstain.")
    rows = LinesField(required=False, help_text="Grid only: one row per line, e.g. one candidate per line.")

    class Meta:
        model = Question
        fields = [
            "room",
            "is_template",
            "order",
            "title",
            "description",
            "kind",
            "anonymous",
            "options",
            "rows",
            "min_choices",
            "max_choices",
            "grid_rows_required",
            "grid_column_limit",
        ]


class LockedOnceStartedMixin:
    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.pk and obj.state != Question.DRAFT:
            return [
                "kind",
                "anonymous",
                "options",
                "rows",
                "min_choices",
                "max_choices",
                "grid_rows_required",
                "grid_column_limit",
            ]
        return []


class QuestionInline(ManagerAccessMixin, admin.StackedInline):
    model = Question
    form = QuestionForm
    extra = 0
    show_change_link = True
    fields = [
        "order",
        "title",
        "kind",
        "anonymous",
        "options",
        "rows",
        "min_choices",
        "max_choices",
        "grid_rows_required",
        "grid_column_limit",
        "description",
    ]

    def get_readonly_fields(self, request, obj=None):
        return []


class ProxyFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        rows = [f.cleaned_data for f in self.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
        givers = [r["giver"] for r in rows if r.get("giver")]
        holders = [r["holder"] for r in rows if r.get("holder")]
        if len(givers) != len(set(givers)):
            raise forms.ValidationError("Someone is listed as giving their vote away twice.")
        if set(givers) & set(holders):
            raise forms.ValidationError(
                "Someone gives their vote away and also carries one; proxies cannot be passed on."
            )
        limit = self.instance.max_proxies_per_member
        for holder in set(holders):
            if holders.count(holder) > limit:
                raise forms.ValidationError(f"{holder} would carry more than {limit} proxy votes.")


class ProxyInline(ManagerAccessMixin, admin.TabularInline):
    model = Proxy
    formset = ProxyFormSet
    extra = 0
    autocomplete_fields = ["giver", "holder"]
    verbose_name = "proxy (giver hands their vote to holder)"


@admin.register(Room)
class RoomAdmin(ManagerAccessMixin, admin.ModelAdmin):
    list_display = ["name", "gmm", "is_open", "links"]
    fields = ["name", "gmm", "is_open", "require_code", "max_proxies_per_member", "slug"]
    inlines = [QuestionInline, ProxyInline]

    @admin.display(description="Run")
    def links(self, obj):
        return format_html(
            '<a href="{}">Control</a> · <a href="{}" target="_blank">Projector</a>',
            reverse("polls:control", args=[obj.slug]),
            reverse("polls:screen", args=[obj.slug]),
        )


@admin.register(Question)
class QuestionAdmin(ManagerAccessMixin, LockedOnceStartedMixin, admin.ModelAdmin):
    form = QuestionForm
    list_display = ["title", "kind", "room", "is_template", "anonymous", "state"]
    list_filter = ["is_template", "kind", "room"]
    search_fields = ["title"]
    actions = ["make_template"]

    @admin.action(description="Save a copy as template")
    def make_template(self, request, queryset):
        for q in queryset:
            copy = Question.objects.get(pk=q.pk)
            copy.pk = None
            copy.room = None
            copy.is_template = True
            copy.state = Question.DRAFT
            copy.results_revealed = False
            copy.save()
        self.message_user(request, f"Saved {queryset.count()} template(s).")
