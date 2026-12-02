import re

from django.contrib.auth.models import Group
from django.db import models
from django_better_admin_arrayfield.models.fields import ArrayField

from apps.utils import AspectRatioValidator


class Board(models.Model):
    """
    Extension of Django Group modelt to store extra data of the board.

    - `name`, `permissions`: self-explanatory

    To get all groups of a user you can do this:

    - user.groups.all()

    To get all users of a group:

    - group.user_set.all()
    """

    group = models.OneToOneField(Group, on_delete=models.CASCADE)
    description = models.TextField(blank=True)
    period_from = models.DateField(blank=False)
    period_to = models.DateField()
    pretix_organizer_token = models.CharField(max_length=20, blank=True)
    members = ArrayField(models.CharField(max_length=100, blank=True), blank=True, default=list)
    display_name = models.CharField(max_length=50, blank=False, default="None")
    slug = models.SlugField(blank=False, unique=True, default="None")

    photo = models.ImageField(
        upload_to="boards",
        default="boards/default.jpg",
        validators=[AspectRatioValidator(1.5)],
    )

    def __str__(self):
        return f"{self.name}: {self.description}"

    @property
    def title(self):
        """The display name without the years in brackets: "15th Board (2025-2026)" becomes "15th Board"."""
        return re.sub(r"\s*\([^)]*\)\s*$", "", self.display_name)

    @property
    def years(self):
        return f"{self.period_from.year}\u2013{self.period_to.year}"

    @property
    def member_roles(self):
        """Members as (name, role) pairs: "Ada Lovelace (Chairperson)" becomes ("Ada Lovelace", "Chairperson")."""
        pairs = []
        for member in self.members:
            match = re.fullmatch(r"(.*?)\s*\(([^)]*)\)", member.strip())
            pairs.append((match.group(1), match.group(2)) if match else (member.strip(), ""))
        return pairs

    @property
    def name(self):
        return self.group.name

    @property
    def permissions(self):
        return self.group.permissions
