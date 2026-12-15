import csv
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.polls import logic
from apps.polls.forms import QuestionEditorForm, RoomForm
from apps.polls.models import Ballot, Question, Room


def manager_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not logic.can_manage(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


def _joined_key(room):
    return f"polls_joined_{room.pk}"


def _has_joined(request, room):
    return not room.require_code or request.session.get(_joined_key(room)) == room.code_secret[:8]


# Members ---------------------------------------------------------------------------------------------


@login_required
def index(request):
    rooms = Room.objects.all() if logic.can_manage(request.user) else Room.objects.filter(is_open=True)
    return render(request, "polls/index.html", {"rooms": rooms, "can_manage": logic.can_manage(request.user)})


def _panel_context(request, room):
    question = room.current_question
    members = logic.members_for(room, request.user)
    cast = set()
    if question:
        cast = set(Ballot.objects.filter(question=question, member__in=members).values_list("member_id", flat=True))
    ballots = [{"member": m, "is_self": m == request.user, "cast": m.pk in cast} for m in members]
    return {
        "room": room,
        "question": question,
        "ballots": ballots,
        "pending": [b for b in ballots if not b["cast"]],
        "results": logic.tally(question) if question and question.results_revealed else None,
    }


def _version(request, room):
    question = room.current_question
    if not question:
        return f"{room.is_open}:none"
    mine = Ballot.objects.filter(question=question, cast_by=request.user).count()
    return f"{room.is_open}:{question.pk}:{question.state}:{question.results_revealed}:{mine}"


@login_required
def room_view(request, slug):
    room = get_object_or_404(Room, slug=slug)
    if not logic.can_vote(request.user):
        raise PermissionDenied
    if not room.is_open and not logic.can_manage(request.user):
        return render(request, "polls/closed.html", {"room": room})
    if not _has_joined(request, room):
        if request.method == "POST":
            if logic.check_code(room, request.POST.get("code")):
                request.session[_joined_key(room)] = room.code_secret[:8]
                return redirect("polls:room", slug=room.slug)
            messages.error(request, "That code is not right (or it just changed). Try the one on the screen now.")
        return render(request, "polls/join.html", {"room": room})
    context = _panel_context(request, room)
    context["version"] = _version(request, room)
    return render(request, "polls/room.html", context)


@login_required
def room_state(request, slug):
    room = get_object_or_404(Room, slug=slug)
    return JsonResponse({"version": _version(request, room)})


@login_required
def room_panel(request, slug):
    room = get_object_or_404(Room, slug=slug)
    if not logic.can_vote(request.user) or not _has_joined(request, room):
        raise PermissionDenied
    response = HttpResponse(render_to_string("polls/_panel.html", _panel_context(request, room), request=request))
    response["X-Poll-Version"] = _version(request, room)
    return response


@login_required
@require_POST
def vote(request, slug):
    room = get_object_or_404(Room, slug=slug)
    if not logic.can_vote(request.user) or not _has_joined(request, room):
        raise PermissionDenied
    question = get_object_or_404(Question, pk=request.POST.get("question"), room=room)
    if not room.is_open or room.current_question_id != question.pk:
        messages.error(request, "This question is not open for voting any more.")
        return redirect("polls:room", slug=room.slug)
    member = next((m for m in logic.members_for(room, request.user) if str(m.pk) == request.POST.get("member")), None)
    if member is None:
        raise PermissionDenied
    try:
        value = logic.parse_answer(question, request.POST)
        logic.cast(question, member, request.user, value)
    except logic.VoteError as error:
        messages.error(request, str(error))
    else:
        who = "Your vote" if member == request.user else f"The vote for {member.get_full_name() or member.username}"
        messages.success(request, f"{who} is in.")
    return redirect("polls:room", slug=room.slug)


# Admins ----------------------------------------------------------------------------------------------


def _control_rows(room):
    rows = []
    for q in room.questions.all():
        rows.append({"q": q, "ballots": q.ballots.count(), "results": logic.tally(q) if q.state == q.CLOSED else None})
    return rows


@manager_required
def control(request, slug):
    room = get_object_or_404(Room, slug=slug)
    templates = Question.objects.filter(is_template=True, room=None).order_by("title")
    return render(
        request,
        "polls/control.html",
        {
            "room": room,
            "rows": _control_rows(room),
            "templates": templates,
            "join_url": request.build_absolute_uri(reverse("polls:room", args=[room.slug])),
        },
    )


@manager_required
def control_state(request, slug):
    room = get_object_or_404(Room, slug=slug)
    return JsonResponse({str(q.pk): q.ballots.count() for q in room.questions.all()})


@manager_required
@require_POST
def control_action(request, slug):
    room = get_object_or_404(Room, slug=slug)
    action = request.POST.get("action")
    with transaction.atomic():
        room = Room.objects.select_for_update().get(pk=room.pk)
        if action in ("open_room", "close_room"):
            room.is_open = action == "open_room"
            room.save(update_fields=["is_open"])
            return redirect("polls:control", slug=room.slug)
        if action == "from_template":
            template = get_object_or_404(Question, pk=request.POST.get("template"), is_template=True)
            template.copy_to(room)
            messages.success(request, f"Added “{template.title}”. Edit it before you start the vote if needed.")
            return redirect("polls:control", slug=room.slug)

        question = get_object_or_404(Question, pk=request.POST.get("question"), room=room)
        if action == "start":
            if question.state == Question.CLOSED:
                messages.error(request, "This question is closed; copy it from a template to vote again.")
                return redirect("polls:control", slug=room.slug)
            room.questions.filter(state=Question.VOTING).exclude(pk=question.pk).update(state=Question.CLOSED)
            question.state = Question.VOTING
            question.save(update_fields=["state"])
            room.current_question = question
            room.save(update_fields=["current_question"])
        elif action == "close":
            question.state = Question.CLOSED
            question.save(update_fields=["state"])
        elif action in ("reveal", "hide"):
            question.results_revealed = action == "reveal"
            question.save(update_fields=["results_revealed"])
            if action == "reveal":
                room.current_question = question
                room.save(update_fields=["current_question"])
        elif action == "show":
            room.current_question = question
            room.save(update_fields=["current_question"])
        elif action in ("up", "down"):
            ordered = list(room.questions.all())
            i = ordered.index(question)
            j = i - 1 if action == "up" else i + 1
            if 0 <= j < len(ordered):
                ordered[i], ordered[j] = ordered[j], ordered[i]
                for position, q in enumerate(ordered, start=1):
                    if q.order != position:
                        q.order = position
                        q.save(update_fields=["order"])
        elif action == "delete":
            if question.ballots.exists():
                messages.error(request, "This question already has votes, so it cannot be deleted.")
            else:
                question.delete()
                messages.success(request, "Question deleted.")
    return redirect("polls:control", slug=room.slug)


def _screen_context(request, room):
    code, seconds_left = logic.current_code(room)
    question = room.current_question
    return {
        "room": room,
        "question": question,
        "ballots": question.ballots.count() if question else 0,
        "results": logic.tally(question) if question and question.results_revealed else None,
        "code": code,
        "seconds_left": seconds_left,
        "join_url": request.build_absolute_uri(reverse("polls:room", args=[room.slug])),
    }


@manager_required
def screen(request, slug):
    room = get_object_or_404(Room, slug=slug)
    return render(request, "polls/screen.html", _screen_context(request, room))


@manager_required
def screen_fragment(request, slug):
    room = get_object_or_404(Room, slug=slug)
    return render(request, "polls/_screen.html", _screen_context(request, room))


# Editors ---------------------------------------------------------------------------------------------


@manager_required
def room_new(request):
    form = RoomForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        room = form.save()
        messages.success(request, "Room created. Add the questions, then open the room when the meeting starts.")
        return redirect("polls:control", slug=room.slug)
    return render(request, "polls/room_form.html", {"form": form})


@manager_required
def room_edit(request, slug):
    room = get_object_or_404(Room, slug=slug)
    form = RoomForm(request.POST or None, instance=room)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Room saved.")
        return redirect("polls:control", slug=room.slug)
    return render(request, "polls/room_form.html", {"form": form, "room": room})


def _save_question(request, form, room):
    question = form.save(commit=False)
    if room is not None and question.room_id is None and not question.is_template:
        question.room = room
        last = room.questions.order_by("-order").values_list("order", flat=True).first() or 0
        question.order = last + 1
    question.save()
    if form.cleaned_data.get("save_as_template") and not question.is_template:
        template = Question.objects.get(pk=question.pk)
        template.pk = None
        template.room = None
        template.is_template = True
        template.state = Question.DRAFT
        template.results_revealed = False
        template.save()
    return question


def _question_editor(request, room, question=None):
    if question is not None and question.state != Question.DRAFT:
        messages.error(request, "Voting has started on this question, so it can no longer be changed.")
        return redirect("polls:control", slug=room.slug) if room else redirect("polls:templates")
    form = QuestionEditorForm(request.POST or None, instance=question)
    if question is not None and question.is_template:
        form.fields.pop("save_as_template")
    if request.method == "POST" and form.is_valid():
        if question is None and room is None:
            form.instance.is_template = True
        try:
            form.instance.full_clean(exclude=["room"])
        except Exception as error:  # model-level rules (e.g. at least two options)
            for field, errors in getattr(error, "message_dict", {"__all__": [str(error)]}).items():
                form.add_error(field if field in form.fields else None, errors)
        else:
            _save_question(request, form, room)
            messages.success(request, "Question saved.")
            return redirect("polls:control", slug=room.slug) if room else redirect("polls:templates")
    return render(request, "polls/question_form.html", {"form": form, "room": room, "question": question})


@manager_required
def question_new(request, slug):
    return _question_editor(request, get_object_or_404(Room, slug=slug))


@manager_required
def question_edit(request, slug, pk):
    room = get_object_or_404(Room, slug=slug)
    return _question_editor(request, room, get_object_or_404(Question, pk=pk, room=room))


@manager_required
def templates(request):
    if request.method == "POST":
        template = get_object_or_404(Question, pk=request.POST.get("template"), is_template=True, room=None)
        template.delete()
        messages.success(request, "Template deleted.")
        return redirect("polls:templates")
    return render(
        request,
        "polls/templates.html",
        {"templates": Question.objects.filter(is_template=True, room=None).order_by("title")},
    )


@manager_required
def template_new(request):
    return _question_editor(request, None)


@manager_required
def template_edit(request, pk):
    return _question_editor(request, None, get_object_or_404(Question, pk=pk, is_template=True, room=None))


# Export ----------------------------------------------------------------------------------------------


@manager_required
def export(request, slug):
    room = get_object_or_404(Room, slug=slug)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{room.slug}-results.csv"'
    response.write("\ufeff")  # so Excel opens the accents correctly
    writer = csv.writer(response)
    writer.writerow(
        [
            "#",
            "Question",
            "Type",
            "Anonymous",
            "State",
            "Votes cast",
            "Row",
            "Option / answer",
            "Count",
            "Percent",
            "Who",
        ]
    )
    for number, q in enumerate(room.questions.all(), start=1):
        t = logic.tally(q)
        base = [
            number,
            q.title,
            q.get_kind_display(),
            "yes" if q.anonymous else "no",
            q.get_state_display(),
            t["total"],
        ]
        if "options" in t:
            for o in t["options"]:
                writer.writerow(base + ["", o["label"], o["count"], o["pct"], ", ".join(o["voters"])])
        elif "rows" in t:
            for row in t["rows"]:
                for o in row["options"]:
                    writer.writerow(base + [row["label"], o["label"], o["count"], o["pct"], ", ".join(o["voters"])])
        else:
            texts = t["texts"] or [{"text": "", "by": None}]
            for item in texts:
                writer.writerow(base + ["", item["text"], 1 if item["text"] else 0, "", item["by"] or ""])
    return response
