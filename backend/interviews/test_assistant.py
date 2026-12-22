from datetime import date, datetime, time, timedelta
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile
from billing.models import AiUsageEvent
from graph.models import WorkItem, Workspace
from planning.models import TaskSchedule
from push_notifications.services import _reminder_day
from workgraph.testing import FixtureAPIClient, bind_fixture_owner

from . import history
from .chat import chat_turn
from .live import execute_tool, set_consent, start_live_interview
from .models import InterviewSession
from .services import InterviewError


@override_settings(PERSONAL_INTERVIEW_ENABLED=True, OPENAI_API_KEY="test-key")
class AssistantTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="planner", email="planner@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now(), "timezone": "America/New_York"})
        self.session, _ = start_live_interview(self.user, mode="assistant")
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.url = f"/api/interviews/{self.session.pk}/"

    def tool(self, name="resolve_datetime", **args):
        return execute_tool(self.session, name=name, call_id=str(uuid.uuid4()), arguments=args)

    def test_nowruz_across_midnight_and_inverse_conversion(self):
        with patch("django.utils.timezone.now", return_value=datetime.fromisoformat("2026-03-21T03:40:00+00:00")):
            result = self.tool(anchor="today", minutes=30)
            self.assertEqual(result["clock"]["timezone"], "America/New_York")
            self.assertEqual(result["clock"]["today"], "2026-03-20")
            self.assertEqual(result["clock"]["local_time"], "23:40")
            self.assertEqual(result["clock"]["jalali_today"], "1404-12-29")
            self.assertEqual(result["fields"], {"due_on": "2026-03-21", "remind_time": "00:10"})
            self.assertEqual(result["jalali"], "1405-01-01")
            self.assertEqual(self.tool(anchor="jalali", date="۱۴۰۵/۰۱/۰۱")["gregorian"], "2026-03-21")
            self.assertFalse(self.tool(anchor="jalali", date="1404-12-30")["ok"])
            self.assertEqual(self.tool(anchor="today", at="12:00")["error"], "past_reminder")

    def test_elapsed_vs_wall_clock_dst(self):
        with patch("django.utils.timezone.now", return_value=datetime.fromisoformat("2026-03-08T06:45:00+00:00")):
            self.assertEqual(self.tool(anchor="today", minutes=30)["fields"]["remind_time"], "03:15")
            self.assertEqual(self.tool(anchor="today", at="02:15")["error"], "missing_local_time")
            self.assertEqual(self.tool(anchor="gregorian", date="2026-11-01", at="01:30")["error"], "ambiguous_local_time")
            self.assertEqual(self.tool(anchor="today", days=1, at="01:45")["fields"]["remind_time"], "01:45")

    def test_server_calculation_is_bound_to_item_and_preserves_day_basis_on_apply(self):
        today = timezone.localdate(timezone=ZoneInfo("America/New_York"))
        deadline = today + timedelta(days=10)
        row = WorkItem.objects.create(workspace=self.workspace, title="ناشر", okr_level="task", due_on=deadline, remind_time=time(16, 30))
        TaskSchedule.objects.create(workspace=self.workspace, work_item=row, planned_on=today, remind_basis="planned")
        key = str(row.pk)
        moved = self.tool(anchor="deadline", item_id=key, basis="deadline", days=2)
        self.assertEqual(moved["fields"], {"due_on": (deadline + timedelta(days=2)).isoformat(),
                                           "remind_basis": "deadline", "remind_time": "16:30"})
        result = self.tool(anchor="today", days=3, item_id=key)
        ref = result["schedule_ref"]
        self.assertEqual(self.tool("propose_work", action="create", title="تازه", okr_level="task",
                                   schedule_ref=ref)["error"], "stale_schedule")
        draft = self.tool("propose_work", action="update", item_id=key, schedule_ref=ref, due_on="1999-01-01")
        self.assertEqual(_reminder_day(WorkItem.objects.get(pk=row.pk)), today)
        applied = self.client.post(f"/api/drafts/{draft['draft']['draft_id']}/apply/", {}, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        saved = WorkItem.objects.get(pk=row.pk)
        self.assertEqual(saved.due_on, deadline)
        self.assertEqual(saved.remind_time, time(16, 30))
        self.assertEqual(_reminder_day(saved), today + timedelta(days=3))

    def test_unknown_item_and_revoked_access(self):
        self.assertEqual(self.tool(anchor="deadline", item_id=str(uuid.uuid4()))["error"], "unknown_item")
        self.session = set_consent(self.session, use_existing_data=False)
        self.assertEqual(self.tool(anchor="deadline", item_id=str(uuid.uuid4()))["error"], "work_access_disabled")
        self.assertTrue(self.tool(anchor="today", days=3)["ok"])

    def test_history_switch_expiry_and_consent(self):
        chat_turn(self.session, "برای غرفه نیم ساعت وقت دارم", post=lambda *_: {"id": "reply", "output_text": "اولویتت چیه؟"})
        first = history.thread_id(self.session)
        second = history.switch_thread(self.session, expected=first, target=None)
        self.assertNotIn("chat_previous_response_id", second.checkpoint)
        self.assertEqual(history.messages(second), [])
        self.assertEqual(history.recall(second, {"query": "غرفه"})["conversations"][0]["id"], first)
        with self.assertRaises(InterviewError):
            history.switch_thread(second, expected=first, target=None)
        self.session = history.switch_thread(second, expected=history.thread_id(second), target=first)
        self.assertEqual([m["role"] for m in history.messages(self.session)], ["user", "assistant"])
        self.session = set_consent(self.session, use_existing_data=False)
        self.assertEqual(history.recall(self.session, {"thread_id": first}), {"allowed": False})
        self.assertEqual(self.client.get(self.url + "conversations/").status_code, 404)
        self.session = set_consent(self.session, use_existing_data=True)
        self.session.turns.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(history.recent_threads(self.session))
        self.assertEqual(history.recall(self.session, {"thread_id": first})["dialogue"], [])

    def test_other_workspace_cannot_resume_or_recall_a_thread(self):
        history.record(self.session, "user", "گفتگوی خصوصی")
        other = get_user_model().objects.create_user(username="other", email="other@example.test")
        bind_fixture_owner(other)
        Workspace.objects.create(owner=other)
        second, _ = start_live_interview(other, mode="assistant")
        first = history.thread_id(self.session)
        self.assertEqual(history.recall(second, {"thread_id": first})["dialogue"], [])
        with self.assertRaises(InterviewError):
            history.switch_thread(second, expected=history.thread_id(second), target=first)

    def test_cannot_switch_under_a_pending_draft(self):
        self.tool("propose_work", action="create", title="ناشر", okr_level="task")
        response = self.client.post(self.url + "conversations/", {"expected": history.thread_id(self.session), "target": None}, format="json")
        self.assertEqual(response.status_code, 409)

    def test_voice_turn_is_bound_and_deduplicated(self):
        body = {"thread_id": history.thread_id(self.session), "live_session_id": "voice",
                "messages": [{"event_id": str(uuid.uuid4()), "role": "user", "text": "مهم‌ترین کارم چیه؟"}]}
        url = self.url + "transcript/"
        self.assertEqual(self.client.post(url, body, format="json").status_code, 409)
        AiUsageEvent.objects.create(user=self.user, workspace=self.workspace, provider="openai", service="realtime", model="gpt-live-1",
                                    request_id="voice", status="active", metadata={"interview_session_id": str(self.session.pk)})
        for _ in range(2):
            self.assertEqual(self.client.post(url, body, format="json").status_code, 200)
        self.assertEqual(len(history.messages(self.session)), 1)

    def test_expired_checkpoint_replaced(self):
        InterviewSession.objects.filter(pk=self.session.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        active, created = start_live_interview(self.user, mode="assistant")
        self.assertTrue(created)
        self.assertNotEqual(active.pk, self.session.pk)

    def test_diversion_is_local_but_a_task_about_a_movie_is_valid(self):
        result = chat_turn(self.session, "یه جوک بگو", post=lambda *_: self.fail("unnecessary AI call"))
        self.assertFalse(result["drafts"])
        result = chat_turn(self.session, "فردا فیلم ببینم یادم بنداز", post=lambda *_: {"output_text": "چه ساعتی؟"})
        self.assertEqual(result["reply"], "چه ساعتی؟")

    def test_reminder_finds_existing_persian_title_across_keyboard_variants(self):
        row = WorkItem.objects.create(workspace=self.workspace, title="بررسی نمونهٔ چاپی", okr_level="task")
        matches = self.tool("read_context", scope="work", query="نمونه چاپي")["open_work"]
        self.assertEqual(matches[0]["id"], str(row.pk))
        ref = self.tool(anchor="today", days=2, at="11:00")["schedule_ref"]
        duplicate = self.tool("propose_work", action="create", title="بررسی نمونه چاپی", okr_level="task", schedule_ref=ref)
        self.assertEqual(duplicate["error"], "existing_work")
        self.assertEqual(duplicate["matches"][0]["id"], str(row.pk))

    def test_schedule_expires_and_cannot_be_applied_after_a_timezone_change(self):
        ref = self.tool(anchor="today", days=3, at="14:30")["schedule_ref"]
        args = dict(action="create", title="خرید", okr_level="task", schedule_ref=ref)
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(minutes=11)):
            self.assertEqual(self.tool("propose_work", **args)["error"], "stale_schedule")
        draft = self.tool("propose_work", **args)
        Profile.objects.filter(user=self.user).update(timezone="Europe/Berlin")
        applied = self.client.post(f"/api/drafts/{draft['draft']['draft_id']}/apply/", {}, format="json")
        self.assertEqual(applied.status_code, 409)
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, title="خرید").exists())
