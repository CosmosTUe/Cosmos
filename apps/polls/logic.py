import datetime
import hashlib
import hmac
import random
import struct
import time
from collections import Counter

from django.db import IntegrityError, transaction

from apps.polls.models import Answer, Ballot, Proxy, Question

CODE_STEP_SECONDS = 20
OPEN_ANSWER_MAX_LENGTH = 2000


class VoteError(Exception):
    pass


# Who may do what ---------------------------------------------------------------------------------


def can_vote(user):
    """Any active Cosmos account may vote.

    TODO(SEC): once the SEC has defined what an "active member" is, also require that here."""
    return user.is_authenticated and user.is_active


def current_board_group():
    from apps.users.models import Board

    today = datetime.date.today()
    board = Board.objects.filter(period_from__lte=today).order_by("-period_from").first()
    return board.group if board else None


def can_manage(user):
    """The current board, superusers and anyone given the "Can run voting rooms" permission."""
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser or user.has_perm("polls.manage_rooms"):
        return True
    group = current_board_group()
    return group is not None and user.groups.filter(pk=group.pk).exists()


# Rotating join code (like an authenticator app) ----------------------------------------------------


def code_at(room, step):
    digest = hmac.new(room.code_secret.encode(), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def current_code(room, now=None):
    now = time.time() if now is None else now
    step = int(now // CODE_STEP_SECONDS)
    return code_at(room, step), CODE_STEP_SECONDS - int(now % CODE_STEP_SECONDS)


def check_code(room, code, now=None):
    """The current code and the one before it are accepted, so someone typing as it changes is not rejected."""
    now = time.time() if now is None else now
    step = int(now // CODE_STEP_SECONDS)
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    return any(hmac.compare_digest(code, code_at(room, s)) for s in (step, step - 1))


# Whose votes a user can cast ------------------------------------------------------------------------


def members_for(room, user):
    """The members this user casts votes for in this room: themselves (unless they gave their vote away)
    and everyone who gave them a proxy."""
    members = []
    if not Proxy.objects.filter(room=room, giver=user).exists():
        members.append(user)
    members += [p.giver for p in Proxy.objects.filter(room=room, holder=user).select_related("giver")]
    return members


# Reading and checking a submitted answer --------------------------------------------------------------


def parse_answer(question, data):
    """Turn submitted form data into the stored value, or raise VoteError with a message for the voter."""
    kind = question.kind
    if kind == Question.SINGLE:
        choice = data.get("choice")
        if choice not in question.options:
            raise VoteError("Pick one of the options.")
        return choice

    if kind == Question.MULTIPLE:
        chosen = [c for c in question.options if c in data.getlist("choice")]
        if len(chosen) != len(set(data.getlist("choice"))):
            raise VoteError("That is not one of the options.")
        low = question.min_choices if question.min_choices is not None else 1
        high = question.max_choices
        if len(chosen) < low:
            raise VoteError(f"Pick at least {low}.")
        if high is not None and len(chosen) > high:
            raise VoteError(f"Pick at most {high}.")
        return chosen

    if kind == Question.GRID:
        value = {}
        for i, row in enumerate(question.rows):
            choice = data.get(f"row-{i}", "")
            if choice == "":
                if question.grid_rows_required:
                    raise VoteError(f"Give an answer for {row}.")
                continue
            if choice not in question.options:
                raise VoteError(f"That is not one of the options for {row}.")
            value[row] = choice
        if question.grid_column_limit:
            for option, count in Counter(value.values()).items():
                if count > question.grid_column_limit:
                    times = "once" if question.grid_column_limit == 1 else f"{question.grid_column_limit} times"
                    raise VoteError(f"{option} can be given at most {times}.")
        return value

    text = (data.get("text") or "").strip()
    if not text:
        raise VoteError("Write an answer first.")
    if len(text) > OPEN_ANSWER_MAX_LENGTH:
        raise VoteError(f"Keep it under {OPEN_ANSWER_MAX_LENGTH} characters.")
    return text


def cast(question, member, cast_by, value):
    """Put one ballot in the box. The voter list (Ballot) and the box (Answer) are written together, and for
    anonymous questions the Answer carries nothing that identifies the voter."""
    if question.state != Question.VOTING:
        raise VoteError("Voting on this question is closed.")
    try:
        with transaction.atomic():
            Ballot.objects.create(question=question, member=member, cast_by=cast_by)
            Answer.objects.create(question=question, value=value, member=None if question.anonymous else member)
    except IntegrityError:
        raise VoteError("This vote has already been cast.")


# Results -------------------------------------------------------------------------------------------


def _pct(count, total):
    return round(100 * count / total) if total else 0


def tally(question):
    answers = list(question.answers.select_related("member"))
    total = len(answers)
    result = {"total": total, "kind": question.kind}
    name = lambda a: a.member.get_full_name() or a.member.username if a.member else None  # noqa: E731

    if question.kind in (Question.SINGLE, Question.MULTIPLE):
        counts = Counter()
        voters = {o: [] for o in question.options}
        for a in answers:
            picks = [a.value] if question.kind == Question.SINGLE else a.value
            for p in picks:
                counts[p] += 1
                if a.member:
                    voters.setdefault(p, []).append(name(a))
        result["options"] = [
            {"label": o, "count": counts[o], "pct": _pct(counts[o], total), "voters": sorted(voters.get(o, []))}
            for o in question.options
        ]
    elif question.kind == Question.GRID:
        rows = []
        for row in question.rows:
            counts = Counter(a.value.get(row) for a in answers if a.value.get(row))
            answered = sum(counts.values())
            rows.append(
                {
                    "label": row,
                    "answered": answered,
                    "options": [
                        {
                            "label": o,
                            "count": counts[o],
                            "pct": _pct(counts[o], answered),
                            "voters": sorted(name(a) for a in answers if a.member and a.value.get(row) == o),
                        }
                        for o in question.options
                    ],
                }
            )
        result["rows"] = rows
    else:
        texts = [{"text": a.value, "by": name(a)} for a in answers]
        if question.anonymous:
            random.shuffle(texts)
        else:
            texts.sort(key=lambda t: t["by"] or "")
        result["texts"] = texts
    return result
