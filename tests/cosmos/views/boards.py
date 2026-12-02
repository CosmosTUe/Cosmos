import datetime

from django.contrib.auth.models import Group
from django.test import TestCase

from apps.users.models import Board


def make_board(number, year, members=()):
    return Board.objects.create(
        group=Group.objects.create(name=f"Board {number}"),
        display_name=f"{number}th Board ({year}-{year + 1})",
        slug=str(year),
        period_from=datetime.date(year, 8, 29),
        period_to=datetime.date(year + 1, 8, 29),
        description="From left to right: Ada, Alan",
        members=list(members),
    )


class BoardModelTest(TestCase):
    def test_title_years_and_member_roles(self):
        board = make_board(15, 2025, ["Ada Lovelace (Chairperson)", "Alan Turing"])
        self.assertEqual(board.title, "15th Board")
        self.assertEqual(board.years, "2025–2026")
        self.assertEqual(board.member_roles, [("Ada Lovelace", "Chairperson"), ("Alan Turing", "")])


class BoardOverviewTest(TestCase):
    def test_shows_current_board_first_and_previous_boards_below(self):
        make_board(14, 2024)
        make_board(15, 2025, ["Ada Lovelace (Chairperson)"])
        response = self.client.get("/boards/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current"].title, "15th Board")
        self.assertEqual([b.title for b in response.context["previous"]], ["14th Board"])
        self.assertContains(response, "Current board, 2025–2026")
        self.assertContains(response, '<span class="board-member-role">Chairperson</span>', html=True)
        self.assertContains(response, "Previous boards")

    def test_empty_state(self):
        response = self.client.get("/boards/")
        self.assertContains(response, "No boards to show yet.")
        self.assertNotContains(response, "Previous boards")

    def test_navbar_links_to_boards(self):
        response = self.client.get("/")
        self.assertContains(response, 'href="/boards/"')
