import datetime

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.test import Client, TestCase

from apps.polls import logic
from apps.polls.models import Answer, Ballot, Proxy, Question, Room
from apps.users.models import Board


def user(name, **kwargs):
    return User.objects.create_user(username=f"{name}@student.tue.nl", password="pw", first_name=name, **kwargs)


def form(**data):
    q = QueryDict(mutable=True)
    for key, value in data.items():
        if isinstance(value, list):
            q.setlist(key, value)
        else:
            q[key] = value
    return q


class LogicTest(TestCase):
    def setUp(self):
        self.room = Room.objects.create(name="GMM", is_open=True)
        self.ada = user("Ada")
        self.alan = user("Alan")

    def question(self, **kwargs):
        defaults = {"room": self.room, "title": "Q", "kind": Question.SINGLE, "options": ["Yes", "No", "Abstain"]}
        defaults.update(kwargs)
        q = Question.objects.create(**defaults)
        q.state = Question.VOTING
        q.save()
        return q

    def test_anonymous_answer_has_no_link_to_the_voter(self):
        q = self.question()
        logic.cast(q, self.ada, self.ada, logic.parse_answer(q, form(choice="Yes")))
        answer = Answer.objects.get()
        self.assertIsNone(answer.member)
        self.assertEqual(answer.value, "Yes")
        self.assertEqual(Ballot.objects.get().member, self.ada)
        self.assertFalse(any(f.get_internal_type() == "DateTimeField" for f in Answer._meta.fields))

    def test_named_answer_keeps_the_voter(self):
        q = self.question(anonymous=False)
        logic.cast(q, self.ada, self.ada, "No")
        self.assertEqual(Answer.objects.get().member, self.ada)
        self.assertEqual(logic.tally(q)["options"][1]["voters"], ["Ada"])

    def test_cannot_vote_twice(self):
        q = self.question()
        logic.cast(q, self.ada, self.ada, "Yes")
        with self.assertRaises(logic.VoteError):
            logic.cast(q, self.ada, self.ada, "No")
        self.assertEqual(Answer.objects.count(), 1)

    def test_cannot_vote_when_not_open(self):
        q = self.question()
        q.state = Question.CLOSED
        q.save()
        with self.assertRaises(logic.VoteError):
            logic.cast(q, self.ada, self.ada, "Yes")

    def test_single_choice_must_be_an_option(self):
        q = self.question()
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form(choice="Maybe"))

    def test_multiple_choice_limits(self):
        q = self.question(kind=Question.MULTIPLE, options=["A", "B", "C", "D"], min_choices=1, max_choices=2)
        self.assertEqual(logic.parse_answer(q, form(choice=["B", "D"])), ["B", "D"])
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form(choice=["A", "B", "C"]))
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form())

    def test_grid_one_per_row_and_column_limit(self):
        q = self.question(kind=Question.GRID, rows=["Ada", "Alan"], options=["Chair", "Treasurer"], grid_column_limit=1)
        self.assertEqual(
            logic.parse_answer(q, form(**{"row-0": "Chair", "row-1": "Treasurer"})),
            {"Ada": "Chair", "Alan": "Treasurer"},
        )
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form(**{"row-0": "Chair", "row-1": "Chair"}))
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form(**{"row-0": "Chair"}))

    def test_grid_tally_per_row(self):
        q = self.question(kind=Question.GRID, rows=["Ada"], options=["Yes", "No", "Abstain"])
        logic.cast(q, self.ada, self.ada, {"Ada": "Yes"})
        logic.cast(q, self.alan, self.alan, {"Ada": "No"})
        row = logic.tally(q)["rows"][0]
        self.assertEqual(
            [(o["label"], o["count"], o["pct"]) for o in row["options"]],
            [("Yes", 1, 50), ("No", 1, 50), ("Abstain", 0, 0)],
        )

    def test_open_answer(self):
        q = self.question(kind=Question.OPEN, options=[])
        self.assertEqual(logic.parse_answer(q, form(text="  Margherita ")), "Margherita")
        with self.assertRaises(logic.VoteError):
            logic.parse_answer(q, form(text=" "))

    def test_proxy_gives_holder_an_extra_ballot_and_giver_none(self):
        Proxy.objects.create(room=self.room, giver=self.alan, holder=self.ada)
        self.assertEqual(logic.members_for(self.room, self.ada), [self.ada, self.alan])
        self.assertEqual(logic.members_for(self.room, self.alan), [])

    def test_proxy_rules(self):
        grace, linus, ken = user("Grace"), user("Linus"), user("Ken")
        Proxy.objects.create(room=self.room, giver=self.alan, holder=self.ada)
        Proxy.objects.create(room=self.room, giver=grace, holder=self.ada)
        with self.assertRaises(ValidationError):  # third proxy for the same holder (limit 2)
            Proxy(room=self.room, giver=linus, holder=self.ada).full_clean()
        with self.assertRaises(ValidationError):  # proxies cannot be passed on
            Proxy(room=self.room, giver=self.ada, holder=ken).full_clean()
        with self.assertRaises(ValidationError):
            Proxy(room=self.room, giver=ken, holder=ken).full_clean()

    def test_rotating_code(self):
        now = 1_000_000.0
        code, _ = logic.current_code(self.room, now)
        self.assertEqual(len(code), 6)
        self.assertTrue(logic.check_code(self.room, code, now))
        self.assertTrue(logic.check_code(self.room, code, now + logic.CODE_STEP_SECONDS))  # grace period
        self.assertFalse(logic.check_code(self.room, code, now + 3 * logic.CODE_STEP_SECONDS))

    def test_who_can_manage(self):
        board = user("Board")
        group = Group.objects.create(name="Board 2025-2026")
        board.groups.add(group)
        Board.objects.create(
            group=group,
            slug="2025",
            display_name="15th Board",
            period_from=datetime.date.today() - datetime.timedelta(days=30),
            period_to=datetime.date.today() + datetime.timedelta(days=300),
        )
        self.assertTrue(logic.can_manage(board))
        self.assertFalse(logic.can_manage(self.ada))
        self.assertTrue(logic.can_vote(self.ada))
        self.ada.is_active = False
        self.assertFalse(logic.can_vote(self.ada))


class ViewTest(TestCase):
    def setUp(self):
        self.room = Room.objects.create(name="GMM", is_open=True)
        self.q = Question.objects.create(room=self.room, title="Approve the budget?", options=["Yes", "No"])
        self.ada = user("Ada")
        self.admin = User.objects.create_superuser("admin@cosmostue.nl", password="pw")
        self.board = Client()
        self.board.force_login(self.admin)

    def act(self, action):
        self.board.post(f"/polls/{self.room.slug}/control/action/", {"action": action, "question": self.q.pk})

    def join(self, who):
        self.client.force_login(who)
        code, _ = logic.current_code(self.room)
        self.client.post(f"/polls/{self.room.slug}/", {"code": code})

    def test_must_log_in(self):
        response = self.client.get(f"/polls/{self.room.slug}/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_wrong_code_does_not_join(self):
        self.client.force_login(self.ada)
        response = self.client.post(f"/polls/{self.room.slug}/", {"code": "000000"}, follow=True)
        self.assertContains(response, "That code is not right")
        self.assertEqual(self.client.get(f"/polls/{self.room.slug}/panel/").status_code, 403)

    def test_full_flow(self):
        self.act("start")
        self.join(self.ada)
        page = self.client.get(f"/polls/{self.room.slug}/")
        self.assertContains(page, "Approve the budget?")
        self.assertContains(page, "Submit ballot")
        self.client.post(
            f"/polls/{self.room.slug}/vote/", {"question": self.q.pk, "member": self.ada.pk, "choice": "Yes"}
        )
        self.assertContains(self.client.get(f"/polls/{self.room.slug}/"), "Your vote is in.")
        again = self.client.post(
            f"/polls/{self.room.slug}/vote/",
            {"question": self.q.pk, "member": self.ada.pk, "choice": "No"},
            follow=True,
        )
        self.assertContains(again, "already been cast")
        self.assertEqual(Answer.objects.get().value, "Yes")

        self.act("close")
        self.act("reveal")
        self.assertContains(self.client.get(f"/polls/{self.room.slug}/panel/"), "1 · 100%")

    def test_results_hidden_until_revealed(self):
        self.act("start")
        self.join(self.ada)
        self.client.post(
            f"/polls/{self.room.slug}/vote/", {"question": self.q.pk, "member": self.ada.pk, "choice": "Yes"}
        )
        self.act("close")
        self.assertContains(self.client.get(f"/polls/{self.room.slug}/panel/"), "Results will be shown shortly")

    def test_cannot_vote_for_someone_without_their_proxy(self):
        alan = user("Alan")
        self.q.state = Question.VOTING
        self.q.save()
        self.room.current_question = self.q
        self.room.save()
        self.join(self.ada)
        response = self.client.post(
            f"/polls/{self.room.slug}/vote/", {"question": self.q.pk, "member": alan.pk, "choice": "Yes"}
        )
        self.assertEqual(response.status_code, 403)

    def test_members_cannot_control(self):
        self.client.force_login(self.ada)
        self.assertEqual(self.client.get(f"/polls/{self.room.slug}/control/").status_code, 403)
        self.assertEqual(self.client.get(f"/polls/{self.room.slug}/screen/").status_code, 403)

    def test_screen_and_control_render(self):
        self.assertContains(self.board.get(f"/polls/{self.room.slug}/control/"), "Approve the budget?")
        self.assertContains(self.board.get(f"/polls/{self.room.slug}/screen/"), "Scan to join the vote")


class EditorAndExportTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin@cosmostue.nl", password="pw")
        self.client.force_login(self.admin)
        self.client.post("/polls/new/", {"name": "December GMM", "require_code": "on", "max_proxies_per_member": 2})
        self.room = Room.objects.get(name="December GMM")

    def test_create_grid_question_and_template(self):
        response = self.client.post(
            f"/polls/{self.room.slug}/questions/new/",
            {
                "title": "Board election",
                "kind": "grid",
                "anonymous": "on",
                "options": "Chair\nSecretary\n",
                "rows": "Ada\nAlan",
                "grid_rows_required": "on",
                "grid_column_limit": "1",
                "save_as_template": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        q = self.room.questions.get()
        self.assertEqual(
            (q.kind, q.options, q.rows, q.grid_column_limit), ("grid", ["Chair", "Secretary"], ["Ada", "Alan"], 1)
        )
        template = Question.objects.get(is_template=True)
        self.assertIsNone(template.room)
        self.client.post(
            f"/polls/{self.room.slug}/control/action/", {"action": "from_template", "template": template.pk}
        )
        self.assertEqual(self.room.questions.count(), 2)

    def test_editor_rejects_single_option_and_locks_started_questions(self):
        response = self.client.post(
            f"/polls/{self.room.slug}/questions/new/",
            {"title": "Bad", "kind": "single", "anonymous": "on", "options": "Yes"},
        )
        self.assertContains(response, "at least two options")
        q = Question.objects.create(room=self.room, title="Q", options=["Yes", "No"], state=Question.VOTING)
        response = self.client.get(f"/polls/{self.room.slug}/questions/{q.pk}/edit/")
        self.assertEqual(response.status_code, 302)

    def test_reorder_and_delete(self):
        a = Question.objects.create(room=self.room, title="A", options=["Yes", "No"], order=1)
        b = Question.objects.create(room=self.room, title="B", options=["Yes", "No"], order=2)
        self.client.post(f"/polls/{self.room.slug}/control/action/", {"action": "up", "question": b.pk})
        self.assertEqual([q.title for q in self.room.questions.all()], ["B", "A"])
        self.client.post(f"/polls/{self.room.slug}/control/action/", {"action": "delete", "question": a.pk})
        self.assertEqual([q.title for q in self.room.questions.all()], ["B"])

    def test_csv_export(self):
        ada = user("Ada")
        q = Question.objects.create(room=self.room, title="Pizza", options=["Margherita", "Vegan"], anonymous=False)
        q.state = Question.VOTING
        q.save()
        logic.cast(q, ada, ada, "Vegan")
        response = self.client.get(f"/polls/{self.room.slug}/export.csv")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        body = response.content.decode("utf-8-sig")
        self.assertIn("Pizza", body)
        self.assertIn("Vegan,1,100,Ada", body)

    def test_members_cannot_edit(self):
        self.client.force_login(user("Ada"))
        self.assertEqual(self.client.get(f"/polls/{self.room.slug}/questions/new/").status_code, 403)
        self.assertEqual(self.client.get(f"/polls/{self.room.slug}/export.csv").status_code, 403)
        self.assertEqual(self.client.get("/polls/new/").status_code, 403)
