from django import forms

from apps.polls.models import Question, Room


class LinesField(forms.CharField):
    """A JSON list edited as one item per line."""

    widget = forms.Textarea(attrs={"rows": 5})

    def prepare_value(self, value):
        if isinstance(value, list):
            return "\n".join(value)
        return value

    def to_python(self, value):
        return [line.strip() for line in (value or "").splitlines() if line.strip()]


class QuestionEditorForm(forms.ModelForm):
    options = LinesField(
        required=False,
        label="Options",
        help_text="One per line. For a grid: the choices per row, e.g. Yes / No / Abstain.",
    )
    rows = LinesField(required=False, label="Rows", help_text="Grid only: one per line, e.g. one candidate per line.")
    save_as_template = forms.BooleanField(
        required=False, label="Also save a copy as a template", help_text="So it can be reused at a later GMM."
    )

    class Meta:
        model = Question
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
        labels = {
            "title": "Question",
            "description": "Extra explanation (optional)",
            "kind": "Type",
            "anonymous": "Anonymous",
            "min_choices": "At least",
            "max_choices": "At most",
            "grid_rows_required": "Every row must be answered",
            "grid_column_limit": "Each option at most … times",
        }
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if kind == Question.OPEN:
            cleaned["options"], cleaned["rows"] = [], []
        if kind != Question.GRID:
            cleaned["rows"] = []
            cleaned["grid_column_limit"] = None
        if kind != Question.MULTIPLE:
            cleaned["min_choices"] = cleaned["max_choices"] = None
        return cleaned


class RoomForm(forms.ModelForm):
    class Meta:
        model = Room
        fields = ["name", "gmm", "require_code", "max_proxies_per_member"]
        labels = {"gmm": "GMM (optional)", "require_code": "Require the code from the projector to join"}
