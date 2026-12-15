import secrets
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.crypto import get_random_string


def _room_slug():
    return get_random_string(8, "abcdefghjkmnpqrstuvwxyz23456789")


def _code_secret():
    return secrets.token_hex(32)


class Room(models.Model):
    """A voting room for one meeting (usually a GMM). Members join it by scanning a QR code and typing the
    rotating six-digit code shown on the projector."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=20, unique=True, default=_room_slug)
    gmm = models.ForeignKey("core.GMM", null=True, blank=True, on_delete=models.SET_NULL, related_name="poll_rooms")
    is_open = models.BooleanField(default=False, help_text="Members can only join and vote while the room is open.")
    require_code = models.BooleanField(
        default=True, help_text="Members must type the code on the projector to join (shows they are in the room)."
    )
    max_proxies_per_member = models.PositiveSmallIntegerField(
        default=2, help_text="How many other members' votes one member may carry."
    )
    current_question = models.ForeignKey(
        "Question", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False
    )
    code_secret = models.CharField(max_length=64, default=_code_secret, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("manage_rooms", "Can run voting rooms")]

    def __str__(self):
        return self.name


class Proxy(models.Model):
    """`giver` is absent and lets `holder` vote on their behalf in this room."""

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="proxies")
    giver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    holder = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        verbose_name_plural = "proxies"
        constraints = [models.UniqueConstraint(fields=["room", "giver"], name="polls_one_proxy_per_giver")]

    def __str__(self):
        return f"{self.giver} → {self.holder}"

    def clean(self):
        if self.giver_id and self.giver_id == self.holder_id:
            raise ValidationError("A member cannot give their vote to themselves.")
        if not self.room_id or not self.holder_id:
            return
        others = Proxy.objects.filter(room_id=self.room_id).exclude(pk=self.pk)
        if others.filter(giver_id=self.holder_id).exists():
            raise ValidationError("The holder has given their own vote away, so they cannot carry someone else's.")
        if others.filter(holder_id=self.giver_id).exists():
            raise ValidationError("The giver already carries someone else's vote; proxies cannot be passed on.")
        if others.filter(holder_id=self.holder_id).count() >= self.room.max_proxies_per_member:
            raise ValidationError(f"The holder already carries {self.room.max_proxies_per_member} proxy vote(s).")


class Question(models.Model):
    SINGLE = "single"
    MULTIPLE = "multiple"
    GRID = "grid"
    OPEN = "open"
    KINDS = [
        (SINGLE, "Single choice"),
        (MULTIPLE, "Multiple choice"),
        (GRID, "Grid (one option per row)"),
        (OPEN, "Open answer"),
    ]

    DRAFT = "draft"
    VOTING = "open"
    CLOSED = "closed"
    STATES = [(DRAFT, "Not started"), (VOTING, "Voting"), (CLOSED, "Closed")]

    room = models.ForeignKey(
        Room,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="questions",
        help_text="Leave empty to keep this question as a template.",
    )
    is_template = models.BooleanField(default=False, help_text="Show this question in the list of templates.")
    order = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=KINDS, default=SINGLE)
    anonymous = models.BooleanField(
        default=True, help_text="Anonymous answers have no link to the voter. Untick to see who answered what."
    )
    options = models.JSONField(default=list, blank=True, help_text="Choices (or the grid's columns), one per line.")
    rows = models.JSONField(default=list, blank=True, help_text="Grid only: the rows, e.g. candidates, one per line.")
    min_choices = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Multiple choice: at least this many."
    )
    max_choices = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Multiple choice: at most this many."
    )
    grid_rows_required = models.BooleanField(default=True, help_text="Grid: every row must get an answer.")
    grid_column_limit = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Grid: max rows per option (1 = each position goes to one person).",
    )
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT, editable=False)
    results_revealed = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.title

    def clean(self):
        if self.kind in (self.SINGLE, self.MULTIPLE, self.GRID) and len(self.options) < 2:
            raise ValidationError({"options": "Give at least two options."})
        if self.kind == self.GRID and not self.rows:
            raise ValidationError({"rows": "A grid needs at least one row."})
        if self.min_choices and self.max_choices and self.min_choices > self.max_choices:
            raise ValidationError({"min_choices": "The minimum is larger than the maximum."})
        if len(set(self.options)) != len(self.options):
            raise ValidationError({"options": "Options must be different from each other."})

    def copy_to(self, room):
        """A fresh, not-yet-started copy of this question in `room` (used to start from a template)."""
        fields = [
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
        last = room.questions.order_by("-order").values_list("order", flat=True).first() or 0
        return Question.objects.create(room=room, order=last + 1, **{f: getattr(self, f) for f in fields})


class Ballot(models.Model):
    """The voter list: records THAT a member's vote was cast on a question, never what it was.

    `member` is whose vote it is; `cast_by` is who submitted it (differs when a proxy holder votes).
    The unique constraint makes double voting impossible."""

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="ballots")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    cast_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["question", "member"], name="polls_one_ballot_per_member")]

    def __str__(self):
        return f"{self.member} voted on {self.question}"


class Answer(models.Model):
    """The ballot box. For anonymous questions there is deliberately nothing here that points back to a voter:
    no user, no timestamp, and a random id so the order of answers cannot be matched to the order of ballots."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="answers")
    value = models.JSONField()
    # Only filled in for questions that are not anonymous.
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )

    def __str__(self):
        return f"Answer to {self.question}"
