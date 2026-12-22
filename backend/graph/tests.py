import json
import uuid
from datetime import date, datetime, time, timedelta, timezone as datetime_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Profile
from analytics.models import ProductEvent
from analytics.context import get_workspace_id
from billing.models import AiUsageEvent
from graph.dates import in_quiet_hours, jalali_iso, jalali_tuple, month_grid, parse_persian_dates, local_today
from graph.models import Draft, IdempotencyRecord, Memory, PackInstall, TranscriptSnippet, WorkItem, Workspace
from graph.packs import OKR_PLACEHOLDER_TITLE, install_pack, should_coach
from graph.ranker import rank_today, score_item
from graph.reminders import build_reminders
from graph.services import parse_metric_speech
from graph.tenant import resolve_request_workspace

User = get_user_model()


class ApiMixin:
    def auth(self, email="user@example.com"):
        cache.clear()
        user = User.objects.create_user(username=email, email=email)
        Profile.objects.get_or_create(
            user=user, defaults={"email_verified_at": timezone.now()}
        )
        Profile.objects.filter(user=user).update(email_verified_at=timezone.now())
        token = str(RefreshToken.for_user(user).access_token)
        client = TenantContextAPIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        if connection.vendor == "postgresql":
            _set_test_tenant(user.pk)
        return client, user


def _set_test_tenant(user_id=None):
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
        cursor.execute("SELECT set_config('app.is_staff', '0', false)")


class TenantContextAPIClient(APIClient):
    """Restore tenant context after middleware so direct test ORM checks stay RLS-scoped."""

    def request(self, **kwargs):
        response = super().request(**kwargs)
        request_user = getattr(getattr(response, "wsgi_request", None), "user", None)
        user_id = request_user.pk if request_user and request_user.is_authenticated else None
        _set_test_tenant(user_id)
        return response


class TimezoneBehaviorTests(TestCase, ApiMixin):
    def test_profile_timezone_is_validated_and_saved(self):
        client, user = self.auth()

        saved = client.patch(
            "/api/auth/me/", {"timezone": "America/Los_Angeles"}, format="json"
        )
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["timezone"], "America/Los_Angeles")

        rejected = client.patch(
            "/api/auth/me/", {"timezone": "Mars/Olympus"}, format="json"
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.data["code"], "timezone_invalid")
        self.assertEqual(Profile.objects.get(user=user).timezone, "America/Los_Angeles")


class RequestWorkspaceResolverTests(TestCase, ApiMixin):
    def test_resolver_binds_one_workspace_and_installs_one_default_okr_template(self):
        _, user = self.auth("workspace-resolver@example.test")
        workspace = resolve_request_workspace(user, ensure_default_pack=True)
        again = resolve_request_workspace(user, ensure_default_pack=True)
        self.assertEqual(workspace.pk, again.pk)
        self.assertEqual(get_workspace_id(), str(workspace.pk))
        self.assertEqual(PackInstall.objects.filter(workspace=workspace).count(), 1)
        self.assertEqual(
            WorkItem.objects.filter(workspace=workspace, okr_level=WorkItem.OKR_OBJECTIVE).count(),
            1,
        )
        untouched = User.objects.create_user(
            username="workspace-not-created@example.test", email="workspace-not-created@example.test"
        )
        self.assertIsNone(resolve_request_workspace(untouched, create=False))

    def test_today_uses_authenticated_profile_timezone(self):
        client, user = self.auth()
        Profile.objects.filter(user=user).update(timezone="America/Los_Angeles")
        utc_now = datetime(2026, 1, 1, 2, 0, tzinfo=datetime_timezone.utc)

        with patch("django.utils.timezone.now", return_value=utc_now):
            response = client.get("/api/today/")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["today"], "2025-12-31")


@override_settings(DEBUG=True, ECHO_MAGIC_CODES=True)
class MagicLinkTests(TestCase, ApiMixin):
    def test_magic_link_then_code(self):
        c = APIClient()
        r = c.post(
            "/api/auth/magic-link/",
            {"identifier": "a@b.co", "method": "email"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        code = r.data["dev_code"]
        r2 = c.post(
            "/api/auth/verify/",
            {"identifier": "a@b.co", "code": code},
            format="json",
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIn("access", r2.data)
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {r2.data['access']}")
        me = c.get("/api/auth/me/")
        self.assertEqual(me.status_code, 200)
        self.assertTrue(me.data["workspace_id"])

    def test_expired_auth_does_not_guest(self):
        c = APIClient()
        r = c.get("/api/today/")
        self.assertEqual(r.status_code, 401)


class PackInstallTests(TestCase, ApiMixin):
    def test_okr_scaffold_no_fake_metrics(self):
        c, user = self.auth()
        r = c.post("/api/packs/", {"packs": ["okr"]}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["installed"], ["okr"])
        items = c.get("/api/items/").data
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], OKR_PLACEHOLDER_TITLE)
        self.assertEqual(items[0]["okr_level"], "objective")
        self.assertIsNone(items[0]["metric_target"])
        self.assertIsNone(items[0]["metric_current"])
        self.assertFalse(WorkItem.objects.filter(okr_level="key_result").exists())

    def test_unknown_pack_rejected(self):
        c, _ = self.auth()
        r = c.post("/api/packs/", {"packs": ["gtd"]}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_okr_graph_accepts_initiative_under_kr(self):
        c, user = self.auth()
        c.post("/api/packs/", {"packs": ["okr"]}, format="json")
        ws = Workspace.objects.get(owner=user)
        obj = ws.items.get(okr_level="objective")
        r = c.post(
            "/api/items/",
            {
                "title": "نتیجه فروش",
                "okr_level": "key_result",
                "parent_id": str(obj.id),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        kr_id = r.data["id"]
        r = c.post(
            "/api/items/",
            {
                "title": "کار بعدی روی هدف",
                "okr_level": "initiative",
                "is_project": True,
                "parent_id": kr_id,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["okr_level"], "initiative")
        self.assertEqual(r.data["priority"], "medium")
        self.assertIsNone(r.data["urgency"])
        self.assertIsNone(r.data["importance"])
        self.assertTrue(r.data["is_project"])


class IsolateTests(TestCase, ApiMixin):
    def test_isolate_hides_siblings(self):
        c, user = self.auth()
        c.post("/api/packs/", {"packs": ["okr"]}, format="json")
        o1 = c.get("/api/items/").data[0]
        o2 = c.post(
            "/api/items/",
            {"title": "هدف دوم", "okr_level": "objective"},
            format="json",
        ).data
        kr = c.post(
            "/api/items/",
            {
                "title": "KR یک",
                "okr_level": "key_result",
                "parent_id": o1["id"],
                "metric_target": 10,
                "metric_current": 0,
            },
            format="json",
        ).data
        isolated = c.get(f"/api/items/?descendant_of={o1['id']}").data
        ids = {row["id"] for row in isolated}
        self.assertIn(o1["id"], ids)
        self.assertIn(kr["id"], ids)
        self.assertNotIn(o2["id"], ids)


class RankerTests(TestCase, ApiMixin):
    def test_overdue_next_beats_someday_stale_kr_on_today(self):
        today = local_today()
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        someday = WorkItem.objects.create(
            workspace=ws, title="someday", okr_level="task", status="in_progress", due_on=today + timedelta(days=14)
        )
        overdue = WorkItem.objects.create(
            workspace=ws,
            title="overdue next",
            okr_level="task",
            due_on=today - timedelta(days=2),
            status="in_progress",
        )
        stale = WorkItem.objects.create(
            workspace=ws,
            title="stale kr",
            okr_level="key_result",
            metric_target=100,
            metric_current=1,
            metric_current_changed_at=timezone.now() - timedelta(days=10),
            status="in_progress",
        )
        ranked = rank_today([someday, overdue, stale], today=today)
        titles = [i.title for i in ranked]
        self.assertNotIn("someday", titles)
        self.assertIn("overdue next", titles)
        self.assertIn("stale kr", titles)
        self.assertGreater(score_item(overdue, today), score_item(stale, today))
        self.assertEqual(titles[0], "overdue next")

        r = c.get("/api/today/")
        today_titles = [i["title"] for i in r.data["items"]]
        self.assertNotIn("someday", today_titles)
        self.assertIn("overdue next", today_titles)
        self.assertIn("stale kr", today_titles)

    def test_inactive_ancestor_makes_descendant_non_actionable_without_rewriting_status(self):
        today = local_today()
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        objective = WorkItem.objects.create(
            workspace=ws, title="objective", okr_level=WorkItem.OKR_OBJECTIVE
        )
        key_result = WorkItem.objects.create(
            workspace=ws,
            title="key result",
            okr_level=WorkItem.OKR_KEY_RESULT,
            parent=objective,
        )
        initiative = WorkItem.objects.create(
            workspace=ws,
            title="initiative",
            okr_level=WorkItem.OKR_INITIATIVE,
            parent=key_result,
            status=WorkItem.STATUS_DROPPED,
        )
        task = WorkItem.objects.create(
            workspace=ws,
            title="open child",
            okr_level=WorkItem.OKR_TASK,
            parent=initiative,
            due_on=today,
            status=WorkItem.STATUS_IN_PROGRESS,
        )

        self.assertNotIn(task, rank_today([task], today))
        task.refresh_from_db()
        self.assertEqual(task.status, WorkItem.STATUS_IN_PROGRESS)


class CoachGateTests(TestCase, ApiMixin):
    def test_coach_only_for_high_level(self):
        self.assertTrue(should_coach(okr_level="objective", is_project=False))
        self.assertTrue(should_coach(okr_level="key_result", is_project=False))
        self.assertTrue(should_coach(okr_level=None, is_project=True))
        self.assertFalse(should_coach(okr_level="task", is_project=False))
        self.assertFalse(should_coach(okr_level=None, is_project=False))
        c, _ = self.auth()
        bad = c.post(
            "/api/coach/",
            {"title": "خرید نان", "okr_level": "task"},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        ok = c.post(
            "/api/coach/",
            {"title": "رشد درآمد", "okr_level": "objective"},
            format="json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertIn("draft_id", ok.data)
        self.assertTrue(ok.data["proposal"]["needs_confirm"])


class CaptureConfirmTests(TestCase, ApiMixin):
    def test_capture_replay_with_same_key_returns_the_same_expiring_draft(self):
        client, user = self.auth()
        payload = {"title": "بعداً پیگیری کن", "due_on": "2026-09-28", "idempotency_key": "offline-capture-1"}
        first = client.post("/api/capture/", payload, format="json")
        replay = client.post("/api/capture/", payload, format="json")
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data, first.data)
        self.assertEqual(Draft.objects.filter(workspace__owner=user, kind=Draft.KIND_CAPTURE).count(), 1)
        self.assertEqual(TranscriptSnippet.objects.filter(workspace__owner=user).count(), 1)

        changed = client.post("/api/capture/", {**payload, "title": "متن دیگری"}, format="json")
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.data["code"], "idempotency_key_reused")

    def test_proposal_created_accepted_and_rejected_events_store_counts_not_content(self):
        client, user = self.auth()
        with self.captureOnCommitCallbacks(execute=True):
            created = client.post("/api/capture/", {"title": "محتوای خصوصی"}, format="json")
            self.assertEqual(created.status_code, 200, created.data)
        draft_id = created.data["draft_id"]
        with self.captureOnCommitCallbacks(execute=True):
            applied = client.post(
                f"/api/drafts/{draft_id}/apply/",
                {
                    "idempotency_key": "proposal-metrics-apply",
                    "accepted": {**created.data["proposal"], "title": "عنوان ویرایش‌شده"},
                },
                format="json",
            )
            self.assertEqual(applied.status_code, 201, applied.data)

        self.assertEqual(
            ProductEvent.objects.filter(workspace__owner=user, event_name="proposal_created").count(), 1
        )
        accepted = ProductEvent.objects.get(workspace__owner=user, event_name="proposal_accepted")
        self.assertEqual(accepted.properties, {"source": "capture", "accepted": True, "edit_count": 1})
        self.assertNotIn("محتوای خصوصی", str(accepted.properties))

        with self.captureOnCommitCallbacks(execute=True):
            rejected_draft = client.post("/api/capture/", {"title": "پیشنهاد ردشدنی"}, format="json")
            self.assertEqual(rejected_draft.status_code, 200, rejected_draft.data)
            rejected = client.post(f"/api/drafts/{rejected_draft.data['draft_id']}/reject/", {}, format="json")
            self.assertEqual(rejected.status_code, 200, rejected.data)
        rejection = ProductEvent.objects.get(workspace__owner=user, event_name="proposal_rejected")
        self.assertEqual(rejection.properties, {"source": "capture"})

    def test_capture_never_persists_without_apply(self):
        c, user = self.auth()
        r = c.post("/api/capture/", {"title": "زنگ به دندانپزشک فردا"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            WorkItem.objects.filter(workspace__owner=user).exclude(title=OKR_PLACEHOLDER_TITLE).count(),
            0,
        )
        self.assertTrue(Draft.objects.filter(kind="capture").exists())
        self.assertTrue(r.data["proposal"]["needs_confirm"])
        self.assertEqual(r.data["proposal"]["okr_level"], "task")
        self.assertEqual(r.data["proposal"]["status"], "in_progress")
        self.assertEqual(
            r.data["proposal"]["due_on"],
            (local_today() + timedelta(days=1)).isoformat(),
        )
        apply = c.post(
            f"/api/drafts/{r.data['draft_id']}/apply/",
            {"idempotency_key": "cap-1"},
            format="json",
        )
        self.assertEqual(apply.status_code, 201)
        created_qs = WorkItem.objects.filter(workspace__owner=user).exclude(title=OKR_PLACEHOLDER_TITLE)
        self.assertEqual(created_qs.count(), 1)
        again = c.post(
            f"/api/drafts/{r.data['draft_id']}/apply/",
            {"idempotency_key": "cap-1"},
            format="json",
        )
        self.assertEqual(created_qs.count(), 1)
        self.assertEqual(again.data["id"], apply.data["id"])
        created = created_qs.get()
        self.assertEqual(created.status, WorkItem.STATUS_IN_PROGRESS)
        self.assertEqual(created.due_on, local_today() + timedelta(days=1))
        self.assertEqual(created.okr_level, WorkItem.OKR_TASK)

    def test_expired_draft_does_not_apply(self):
        c, _ = self.auth()
        r = c.post("/api/capture/", {"title": "x"}, format="json")
        d = Draft.objects.get(pk=r.data["draft_id"])
        d.expires_at = timezone.now() - timedelta(minutes=1)
        d.save()
        apply = c.post(f"/api/drafts/{d.id}/apply/", {}, format="json")
        self.assertEqual(apply.status_code, 409)
        self.assertTrue(apply.data["expired"])
        self.assertEqual(WorkItem.objects.exclude(title=OKR_PLACEHOLDER_TITLE).count(), 0)


class KrCurrentTests(TestCase, ApiMixin):
    def test_current_endpoint_only_updates_metric(self):
        c, user = self.auth()
        kr = c.post(
            "/api/items/",
            {
                "title": "نفر",
                "okr_level": "key_result",
                "metric_target": 10,
                "metric_current": 1,
                "title": "کاربران فعال",
            },
            format="json",
        ).data
        old_title = kr["title"]
        r = c.post(
            f"/api/items/{kr['id']}/current/",
            {"metric_current": 7},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["metric_current"], 7)
        self.assertEqual(r.data["title"], old_title)
        item = WorkItem.objects.get(pk=kr["id"])
        self.assertEqual(item.title, old_title)
        self.assertIsNotNone(item.metric_current_changed_at)

        voice = c.post(
            f"/api/items/{kr['id']}/current/",
            {"transcript": "فعلی ۹"},
            format="json",
        )
        self.assertEqual(voice.status_code, 200)
        self.assertEqual(voice.data["metric_current"], 9)

    def test_ambiguous_voice_without_number(self):
        self.assertIsNone(parse_metric_speech("سلام"))
        c, _ = self.auth()
        kr = c.post(
            "/api/items/",
            {"title": "KR", "okr_level": "key_result", "metric_target": 5},
            format="json",
        ).data
        r = c.post(
            f"/api/items/{kr['id']}/current/",
            {"transcript": "هفت"},
            format="json",
        )
        self.assertEqual(r.status_code, 400)

    def test_task_optional_kpi_patch(self):
        c, _ = self.auth()
        task = c.post("/api/items/", {"title": "گزارش", "okr_level": "task"}, format="json").data
        self.assertIsNone(task["metric_current"])
        r = c.patch(
            f"/api/items/{task['id']}/",
            {"metric_target": 5, "metric_current": 1, "metric_unit": "صفحه"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["metric_target"], 5)
        off = c.patch(
            f"/api/items/{task['id']}/",
            {"metric_target": None, "metric_current": None, "metric_unit": ""},
            format="json",
        )
        self.assertEqual(off.status_code, 200)
        self.assertIsNone(off.data["metric_current"])


class JalaliTests(TestCase):
    def test_known_tehran_date(self):
        # 2026-08-31 is a stable Gregorian date; Jalali conversion must be exact.
        d = date(2026, 8, 31)
        self.assertEqual(jalali_iso(d), "1405-06-09")

    def test_nlp_persian_dates(self):
        today = date(2026, 8, 31)
        title, due = parse_persian_dates("زنگ به علی فردا", today)
        self.assertEqual(due, date(2026, 9, 1))
        self.assertIn("علی", title)
        self.assertNotIn("فردا", title)


class QuietHoursTests(TestCase, ApiMixin):
    def test_quiet_suppresses_push_flag_not_today(self):
        self.assertTrue(in_quiet_hours(time(22, 0), time(8, 0), time(23, 0)))
        self.assertTrue(in_quiet_hours(time(22, 0), time(8, 0), time(7, 0)))
        self.assertFalse(in_quiet_hours(time(22, 0), time(8, 0), time(9, 0)))
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        WorkItem.objects.create(
            workspace=ws,
            title="due",
            okr_level="task",
            due_on=local_today(),
            status="in_progress",
        )
        today = c.get("/api/today/")
        self.assertTrue(any(i["title"] == "due" for i in today.data["items"]))
        profile = user.profile
        with patch("graph.reminders.in_quiet_hours", return_value=True):
            rows = build_reminders(ws, profile)
        self.assertTrue(any(r["quiet_suppressed"] for r in rows))
        self.assertTrue(any(r["kind"] == "due_today" for r in rows))


class RemindTimeTests(TestCase, ApiMixin):
    def test_future_remind_time_not_ready(self):
        _, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        WorkItem.objects.create(
            workspace=ws,
            title="later",
            okr_level="task",
            due_on=local_today(),
            remind_time=time(23, 59),
            status="in_progress",
        )
        with patch("graph.reminders.local_time", return_value=time(8, 0)):
            rows = build_reminders(ws)
        due = next(r for r in rows if r["kind"] == "due_today" and r["title"] == "later")
        self.assertFalse(due["ready"])

    def test_past_remind_time_is_ready(self):
        _, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        WorkItem.objects.create(
            workspace=ws,
            title="now",
            okr_level="task",
            due_on=local_today(),
            remind_time=time(7, 0),
            status="in_progress",
        )
        with patch("graph.reminders.local_time", return_value=time(8, 0)):
            rows = build_reminders(ws)
        due = next(r for r in rows if r["kind"] == "due_today" and r["title"] == "now")
        self.assertTrue(due["ready"])

    def test_patch_remind_time(self):
        c, _ = self.auth()
        r = c.post("/api/items/", {"title": "t", "okr_level": "task"}, format="json")
        p = c.patch(f"/api/items/{r.data['id']}/", {"remind_time": "14:30"}, format="json")
        self.assertEqual(p.status_code, 200)
        self.assertTrue(str(p.data["remind_time"]).startswith("14:30"))

    def test_reminder_has_persian_kind_label(self):
        _, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        WorkItem.objects.create(
            workspace=ws,
            title="due",
            due_on=local_today(),
            status="in_progress",
        )
        rows = build_reminders(ws)
        due = next(r for r in rows if r["kind"] == "due_today")
        self.assertEqual(due["kind_label"], "سررسید امروز")


class CalendarDotTests(TestCase, ApiMixin):
    def test_open_and_all_done_counts(self):
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        today = local_today()
        jy, jm, _ = jalali_tuple(today)
        grid_meta = month_grid(jy, jm)
        other_iso = next(
            c["gregorian"]
            for c in grid_meta["cells"]
            if c and c["gregorian"] != today.isoformat()
        )
        WorkItem.objects.create(
            workspace=ws, title="open", okr_level="task", due_on=today, status="not_started"
        )
        WorkItem.objects.create(
            workspace=ws, title="done", okr_level="task", due_on=today, status="done"
        )
        other_day = date.fromisoformat(other_iso)
        WorkItem.objects.create(
            workspace=ws, title="finished", okr_level="task", due_on=other_day, status="done"
        )
        r = c.get("/api/calendar/")
        self.assertEqual(r.status_code, 200)
        today_iso = today.isoformat()
        today_cell = next(x for x in r.data["cells"] if x and x["gregorian"] == today_iso)
        later_cell = next(x for x in r.data["cells"] if x and x["gregorian"] == other_iso)
        self.assertEqual(today_cell["count"], 2)
        self.assertEqual(today_cell["open_count"], 1)
        self.assertEqual(today_cell["done_count"], 1)
        self.assertEqual(later_cell["count"], 1)
        self.assertEqual(later_cell["open_count"], 0)
        self.assertEqual(later_cell["done_count"], 1)
        titles = [i["title"] for i in today_cell["items"]]
        self.assertIn("open", titles)
        self.assertIn("done", titles)


class DeleteCycleTests(TestCase, ApiMixin):
    def _tree(self, c):
        obj = c.post("/api/items/", {"title": "O", "okr_level": "objective"}, format="json").data
        kr = c.post("/api/items/", {"title": "KR", "okr_level": "key_result", "parent_id": obj["id"]}, format="json").data
        ini = c.post("/api/items/", {"title": "INI", "okr_level": "initiative", "parent_id": kr["id"]}, format="json").data
        task = c.post("/api/items/", {"title": "T", "okr_level": "task", "parent_id": ini["id"], "status": "done"}, format="json").data
        return obj, kr, ini, task

    def test_preview_lists_the_whole_subtree_in_order(self):
        c, _ = self.auth()
        obj, kr, ini, task = self._tree(c)
        r = c.get(f"/api/items/{obj['id']}/delete-preview/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([(row["title"], row["depth"]) for row in r.data["items"]], [("O", 0), ("KR", 1), ("INI", 2), ("T", 3)])
        self.assertEqual((r.data["children_total"], r.data["counts"]), (3, {"key_result": 1, "initiative": 1, "task": 1}))

    def test_subtree_delete_goes_to_trash_and_restores(self):
        c, _ = self.auth()
        obj, kr, ini, task = self._tree(c)
        r = c.delete(f"/api/items/{obj['id']}/")
        self.assertEqual((r.status_code, r.data["deleted"]), (200, 4))
        self.assertFalse(WorkItem.objects.filter(pk__in=[obj["id"], task["id"]]).exists())
        self.assertEqual(WorkItem.all_objects.filter(pk__in=[obj["id"], task["id"]]).count(), 2)
        self.assertEqual(c.get(f"/api/items/{task['id']}/").status_code, 404)
        self.assertNotIn(task["id"], [row["id"] for row in c.get("/api/items/").data])
        trash_rows = c.get("/api/trash/").data["batches"]
        self.assertEqual((len(trash_rows), trash_rows[0]["title"], trash_rows[0]["count"]), (1, "O", 4))
        restored = c.post(f"/api/trash/{r.data['batch_id']}/restore/")
        self.assertEqual(restored.data["restored"], 4)
        self.assertEqual(WorkItem.objects.get(pk=task["id"]).parent_id, uuid.UUID(ini["id"]))
        self.assertEqual(c.get("/api/trash/").data["batches"], [])

    def test_keep_children_orphans_direct_children(self):
        c, _ = self.auth()
        obj, kr, ini, task = self._tree(c)
        r = c.delete(f"/api/items/{ini['id']}/?mode=keep_children")
        self.assertEqual((r.data["deleted"], r.data["kept_children"]), (1, 1))
        self.assertIsNone(WorkItem.objects.get(pk=task["id"]).parent_id)
        self.assertEqual(c.delete(f"/api/items/{kr['id']}/?mode=nope").status_code, 400)

    def test_task_with_execution_history_can_be_deleted_and_purge_keeps_history(self):
        from execution.models import ExecutionRecord
        from graph.trash import TRASH_DAYS, purge_expired

        c, user = self.auth()
        obj, kr, ini, task = self._tree(c)
        ws = Workspace.objects.get(owner=user)
        now = timezone.now()
        ExecutionRecord.objects.create(
            workspace=ws, task_id=task["id"], kind=ExecutionRecord.KIND_CHECKIN, result=ExecutionRecord.RESULT_DONE,
            reported_at=now, expected_revision=now, resulting_revision=now,
            previous_status=WorkItem.STATUS_NOT_STARTED, idempotency_key="hist-1",
        )
        self.assertEqual(c.delete(f"/api/items/{obj['id']}/").status_code, 200)
        WorkItem.all_objects.filter(workspace=ws).update(deleted_at=now)  # placeholder goal too: not in a batch
        WorkItem.all_objects.filter(workspace=ws, deleted_batch__isnull=False).update(deleted_at=now - timedelta(days=TRASH_DAYS + 1))
        purged = purge_expired(now=now)
        self.assertEqual(purged, 0)  # task is protected by history, so its ancestors stay too
        self.assertTrue(WorkItem.all_objects.filter(pk=task["id"]).exists())
        ExecutionRecord.objects.filter(task_id=task["id"]).delete()
        self.assertEqual(purge_expired(now=now), 4)
        self.assertFalse(WorkItem.all_objects.filter(workspace=ws, deleted_batch__isnull=False).exists())
        self.assertTrue(WorkItem.all_objects.filter(workspace=ws, deleted_batch__isnull=True).exists())

    def test_expired_trash_is_unavailable_to_restore_even_before_cleanup(self):
        from graph.trash import TRASH_DAYS

        c, _ = self.auth()
        _, _, _, task = self._tree(c)
        deleted = c.delete(f"/api/items/{task['id']}/").data
        WorkItem.all_objects.filter(pk=task["id"]).update(
            deleted_at=timezone.now() - timedelta(days=TRASH_DAYS)
        )
        self.assertEqual(c.get("/api/trash/").data["batches"], [])
        self.assertEqual(c.post(f"/api/trash/{deleted['batch_id']}/restore/").status_code, 404)
        self.assertFalse(WorkItem.objects.filter(pk=task["id"]).exists())

    def test_purge_rechecks_batch_after_waiting_for_the_restore_lock(self):
        from unittest.mock import patch

        from graph.trash import TRASH_DAYS, purge_expired, restore_batch

        client, user = self.auth()
        _, _, _, task = self._tree(client)
        deleted = client.delete(f"/api/items/{task['id']}/").data
        workspace = Workspace.objects.get(owner=user)
        restore_time = timezone.now()
        purge_time = restore_time + timedelta(days=2)
        original_lock = Workspace.objects.select_for_update
        WorkItem.all_objects.filter(pk=task["id"]).update(
            deleted_at=restore_time - timedelta(days=TRASH_DAYS - 1)
        )

        def lock_after_restore(*args, **kwargs):
            # The batch was listed already. Simulate the restore committing
            # while purge waits to acquire the workspace lock.
            lock.side_effect = original_lock
            self.assertEqual(restore_batch(workspace, deleted["batch_id"])["restored"], 1)
            return original_lock(*args, **kwargs)

        with patch.object(Workspace.objects, "select_for_update", side_effect=lock_after_restore) as lock:
            self.assertEqual(purge_expired(now=purge_time), 0)
        self.assertTrue(WorkItem.objects.filter(pk=task["id"]).exists())

    def test_restore_comes_back_without_parent_when_parent_is_still_in_trash(self):
        c, _ = self.auth()
        obj, kr, ini, task = self._tree(c)
        first = c.delete(f"/api/items/{task['id']}/").data
        c.delete(f"/api/items/{ini['id']}/")
        result = c.post(f"/api/trash/{first['batch_id']}/restore/").data
        self.assertEqual(result["detached"], 1)
        self.assertIsNone(WorkItem.objects.get(pk=task["id"]).parent_id)

    def test_deleted_items_leave_today_and_calendar(self):
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        item = WorkItem.objects.create(workspace=ws, title="gone", okr_level="task", due_on=local_today(), status="not_started")
        c.delete(f"/api/items/{item.pk}/")
        today = c.get("/api/today/").data
        self.assertNotIn("gone", json.dumps(today, ensure_ascii=False))
        cal = c.get("/api/calendar/").data
        self.assertNotIn("gone", json.dumps(cal, ensure_ascii=False))
        self.assertFalse(any(r["item_id"] == str(item.pk) for r in build_reminders(ws) if "item_id" in r))

    def test_cycle_parent_rejected(self):
        c, _ = self.auth()
        a = c.post("/api/items/", {"title": "A", "okr_level": "objective"}, format="json").data
        b = c.post(
            "/api/items/",
            {"title": "B", "okr_level": "key_result", "parent_id": a["id"]},
            format="json",
        ).data
        r = c.patch(
            f"/api/items/{a['id']}/",
            {"parent_id": b["id"]},
            format="json",
        )
        self.assertEqual(r.status_code, 400)


class BoardTodaySyncTests(TestCase, ApiMixin):
    def test_moving_inbox_to_next_appears_on_today(self):
        c, user = self.auth()
        ws = Workspace.objects.get_or_create(owner=user, defaults={"name": "x"})[0]
        item = WorkItem.objects.create(
            workspace=ws, title="call", okr_level="task", status="not_started"
        )
        self.assertEqual(c.get("/api/today/").data["items"], [])
        c.patch(f"/api/items/{item.id}/", {"urgency": 3}, format="json")
        titles = [i["title"] for i in c.get("/api/today/").data["items"]]
        self.assertIn("call", titles)


class CreateDefaultsTests(TestCase, ApiMixin):
    def test_new_task_defaults_due_today_and_in_progress(self):
        c, _ = self.auth()
        r = c.post("/api/items/", {"title": "وظیفه تازه", "okr_level": "task"}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["status"], "in_progress")
        self.assertEqual(r.data["due_on"], local_today().isoformat())
        self.assertEqual(r.data["okr_level"], "task")
        self.assertEqual(r.data["importance"], 1)
        self.assertEqual(r.data["urgency"], 1)
        self.assertEqual(r.data["theme"], "")

    def test_legacy_open_status_maps_to_in_progress(self):
        c, _ = self.auth()
        r = c.post(
            "/api/items/",
            {"title": "قدیمی", "okr_level": "task", "status": "open"},
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["status"], "in_progress")

    def test_capture_without_date_defaults_today(self):
        c, _ = self.auth()
        r = c.post("/api/capture/", {"title": "خرید نان"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["proposal"]["due_on"], local_today().isoformat())
        self.assertEqual(r.data["proposal"]["okr_level"], "task")
        self.assertEqual(r.data["proposal"]["importance"], 1)
        self.assertEqual(r.data["proposal"]["urgency"], 1)

    def test_capture_calendar_due_on_beats_default_today(self):
        c, user = self.auth()
        future = local_today() + timedelta(days=5)
        r = c.post(
            "/api/capture/",
            {"title": "بازدید مشتری", "due_on": future.isoformat()},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["proposal"]["due_on"], future.isoformat())
        apply = c.post(
            f"/api/drafts/{r.data['draft_id']}/apply/",
            {"idempotency_key": "cal-due-1", "accepted": r.data["proposal"]},
            format="json",
        )
        self.assertEqual(apply.status_code, 201)
        created = WorkItem.objects.get(workspace__owner=user, title="بازدید مشتری")
        self.assertEqual(created.due_on, future)

    def test_capture_nlp_date_overrides_calendar_due_on(self):
        c, _ = self.auth()
        future = local_today() + timedelta(days=5)
        r = c.post(
            "/api/capture/",
            {"title": "زنگ فردا", "due_on": future.isoformat()},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            r.data["proposal"]["due_on"],
            (local_today() + timedelta(days=1)).isoformat(),
        )

    def test_objective_create_with_null_parent_id(self):
        c, _ = self.auth()
        r = c.post(
            "/api/items/",
            {"title": "هدف تازه", "okr_level": "objective", "parent_id": None},
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["okr_level"], "objective")
        self.assertIsNone(r.data["parent_id"])


class UninstallPackKeepsCards(TestCase, ApiMixin):
    def test_uninstall_hides_pack_not_cards(self):
        c, _ = self.auth()
        c.post("/api/packs/", {"packs": ["okr"]}, format="json")
        count = len(c.get("/api/items/").data)
        c.delete("/api/packs/", {"pack": "okr"}, format="json")
        self.assertEqual(len(c.get("/api/items/").data), count)
        # OKR is the only pack and is restored on the next workspace touch.
        self.assertIn("okr", c.get("/api/packs/").data["installed"])


class IsolationTests(TestCase, ApiMixin):
    def test_user_cannot_read_or_patch_foreign_item(self):
        a, ua = self.auth("a@x.co")
        b, _ = self.auth("b@x.co")
        a.post("/api/packs/", {"packs": ["okr"]}, format="json")
        item_id = a.get("/api/items/").data[0]["id"]
        self.assertEqual(b.get(f"/api/items/{item_id}/").status_code, 404)
        self.assertEqual(
            b.patch(f"/api/items/{item_id}/", {"title": "hack"}, format="json").status_code,
            404,
        )
        title = a.get(f"/api/items/{item_id}/").data["title"]
        self.assertNotEqual(title, "hack")
        today_b = [i["id"] for i in b.get("/api/today/").data["items"]]
        self.assertNotIn(item_id, today_b)


class EisenhowerDefaultsTests(TestCase, ApiMixin):
    def test_objective_strips_importance_and_sets_dates(self):
        c, _ = self.auth()
        r = c.post(
            "/api/items/",
            {
                "title": "هدف فصل",
                "okr_level": "objective",
                "importance": 3,
                "urgency": 3,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertIsNone(r.data["importance"])
        self.assertIsNone(r.data["urgency"])
        self.assertEqual(r.data["priority"], "")
        self.assertEqual(r.data["start_on"], local_today().isoformat())
        self.assertIsNotNone(r.data["end_on"])
        today_titles = [i["title"] for i in c.get("/api/today/").data["items"]]
        self.assertNotIn("هدف فصل", today_titles)

    def test_kr_has_theme_not_urgency(self):
        c, _ = self.auth()
        r = c.post(
            "/api/items/",
            {
                "title": "درآمد",
                "okr_level": "key_result",
                "theme": "ثروت آفرینی",
                "urgency": 3,
                "importance": 3,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["theme"], "ثروت آفرینی")
        self.assertIsNone(r.data["urgency"])
        self.assertIsNone(r.data["importance"])
        self.assertEqual(r.data["okr_status"], "active")

    def test_low_low_future_due_not_on_today(self):
        c, user = self.auth()
        future = (local_today() + timedelta(days=10)).isoformat()
        r = c.post(
            "/api/items/",
            {
                "title": "بعداً",
                "okr_level": "task",
                "due_on": future,
                "importance": 1,
                "urgency": 1,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        titles = [i["title"] for i in c.get("/api/today/").data["items"]]
        self.assertNotIn("بعداً", titles)

    def test_high_urgency_no_due_on_today(self):
        c, _ = self.auth()
        r = c.post(
            "/api/items/",
            {
                "title": "فوری",
                "okr_level": "task",
                "due_on": None,
                "urgency": 3,
                "importance": 1,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201)
        # explicit null due_on still defaults today on create for tasks — ranker uses due
        titles = [i["title"] for i in c.get("/api/today/").data["items"]]
        self.assertIn("فوری", titles)


class LiveCoachTests(TestCase, ApiMixin):
    def test_prefs_roundtrip(self):
        c, _ = self.auth()
        got = c.get("/api/coach/prefs/")
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.data["realtime_voice"], "marin")
        self.assertEqual(got.data["realtime_thinking"], "low")  # the assistant's delegate effort
        self.assertEqual([row["tier"] for row in got.data["models"]], ["easy", "medium", "hard"])
        self.assertEqual(got.data["assistant_model"], got.data["models"][0]["model"])
        self.assertEqual([row["enabled"] for row in got.data["models"]], [True, False, False])
        easy = got.data["models"][0]["model"]
        disabled = c.put("/api/coach/prefs/", {"assistant_model": got.data["models"][2]["model"]}, format="json")
        self.assertEqual(disabled.status_code, 400)  # terra/sol are switched off for now
        put = c.put(
            "/api/coach/prefs/",
            {"realtime_voice": "sage", "realtime_thinking": "xhigh", "assistant_model": easy},
            format="json",
        )
        self.assertEqual(put.status_code, 200)
        again = c.get("/api/coach/prefs/")
        self.assertEqual(again.data["realtime_voice"], "sage")
        self.assertEqual(again.data["realtime_thinking"], "xhigh")
        self.assertEqual(again.data["assistant_model"], easy)
        bad = c.put("/api/coach/prefs/", {"assistant_model": "gpt-unknown"}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_model_preference_tool_requires_confirmation_and_is_idempotent(self):
        from graph.models import Preference

        client, user = self.auth()
        proposed = client.post("/api/coach/tool/", {"name": "save_preference", "arguments": {"key": "realtime_voice", "value": "sage"}}, format="json")
        self.assertEqual(proposed.status_code, 200)
        self.assertFalse(Preference.objects.filter(workspace__owner=user, key="realtime_voice").exists())
        self.assertEqual(proposed.data["draft"]["proposal"]["action"], "set_preference")
        draft_id = proposed.data["draft"]["draft_id"]
        applied = client.post(f"/api/drafts/{draft_id}/apply/", {"idempotency_key": "confirmed-voice"}, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(Preference.objects.get(workspace__owner=user, key="realtime_voice").value, "sage")
        replay = client.post(f"/api/drafts/{draft_id}/apply/", {"idempotency_key": "confirmed-voice"}, format="json")
        self.assertEqual(replay.data, applied.data)

    def test_preference_tool_cannot_replace_a_waiting_draft(self):
        client, _user = self.auth()
        first = client.post("/api/coach/say/", {"text": "کار خرید نان", "chip": "create"}, format="json")
        second = client.post("/api/coach/tool/", {"name": "save_preference", "arguments": {"key": "realtime_voice", "value": "sage"}}, format="json")
        self.assertEqual(second.data["error"], "hold")
        self.assertEqual(second.data["draft"]["draft_id"], first.data["draft"]["draft_id"])

    def test_invalid_model_preference_creates_no_draft(self):
        client, user = self.auth()
        response = client.post("/api/coach/tool/", {"name": "save_preference", "arguments": {"key": "realtime_voice", "value": "not-a-voice"}}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Draft.objects.filter(workspace__owner=user).exists())

    def test_say_chore_is_draft_not_write(self):
        c, user = self.auth()
        r = c.post(
            "/api/coach/say/",
            {"chip": "chore", "text": "خرید نان"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data["draft"])
        self.assertEqual(r.data["draft"]["proposal"]["okr_level"], "task")
        self.assertEqual(r.data["draft"]["proposal"]["importance"], 1)
        self.assertEqual(r.data["draft"]["proposal"]["urgency"], 1)
        self.assertEqual(r.data["draft"]["proposal"]["status"], "in_progress")
        tasks = WorkItem.objects.filter(workspace__owner=user).exclude(title=OKR_PLACEHOLDER_TITLE)
        self.assertEqual(tasks.count(), 0)
        apply = c.post(
            f"/api/drafts/{r.data['draft']['draft_id']}/apply/",
            {"idempotency_key": "chore-1"},
            format="json",
        )
        self.assertEqual(apply.status_code, 201)
        self.assertEqual(tasks.count(), 1)

    def test_say_memory_cream_then_apply(self):
        c, user = self.auth()
        r = c.post(
            "/api/coach/say/",
            {"chip": "create", "text": "یاد بگیر که صبح‌ها برنامه‌ریزی می‌کنم"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["draft"]["kind"], "memory")
        self.assertEqual(Memory.objects.filter(workspace__owner=user).count(), 0)
        apply = c.post(
            f"/api/drafts/{r.data['draft']['draft_id']}/apply/",
            {},
            format="json",
        )
        self.assertEqual(apply.status_code, 201)
        mems = Memory.objects.filter(workspace__owner=user, status="active")
        self.assertEqual(mems.count(), 1)
        self.assertIn("صبح", mems.get().content)

    def test_say_does_not_write_until_apply(self):
        c, user = self.auth()
        r = c.post(
            "/api/coach/say/",
            {"chip": "create", "text": "وظیفه زنگ به علی"},
            format="json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data["draft"]["proposal"]["needs_confirm"])
        self.assertEqual(
            WorkItem.objects.filter(workspace__owner=user).exclude(title=OKR_PLACEHOLDER_TITLE).count(),
            0,
        )

    def test_session_pending_hold(self):
        c, _ = self.auth()
        r = c.post("/api/coach/say/", {"chip": "create", "text": "کار تست پیش‌نویس"}, format="json")
        sess = c.get("/api/coach/session/")
        self.assertEqual(sess.status_code, 200)
        self.assertEqual(sess.data["pending_draft"]["draft_id"], r.data["draft"]["draft_id"])
        c.post(f"/api/drafts/{r.data['draft']['draft_id']}/reject/", {}, format="json")
        sess2 = c.get("/api/coach/session/")
        self.assertIsNone(sess2.data["pending_draft"])

    def test_say_greeting_does_not_create_draft(self):
        c, user = self.auth()
        for text in ("hi how are you", "hello", "سلام", "سلام خوبی", "چطوری"):
            r = c.post("/api/coach/say/", {"chip": "create", "text": text}, format="json")
            self.assertEqual(r.status_code, 200, text)
            self.assertIsNone(r.data["draft"], text)
            self.assertEqual(
                WorkItem.objects.filter(workspace__owner=user).exclude(title=OKR_PLACEHOLDER_TITLE).count(),
                0,
            )
            self.assertTrue(r.data["bubbles"])

    def test_say_real_task_still_drafts(self):
        c, _ = self.auth()
        r = c.post("/api/coach/say/", {"chip": "create", "text": "بخر نان"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data["draft"])
        self.assertEqual(r.data["draft"]["proposal"]["title"], "بخر نان")

    def test_realtime_without_key_is_503(self):
        c, _ = self.auth()
        with override_settings(OPENAI_API_KEY=""):
            r = c.post(
                "/api/coach/realtime/",
                {"sdp": "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n", "chip": "create"},
                format="json",
            )
        self.assertEqual(r.status_code, 503)
        self.assertIn("زنده", r.data["detail"])

    def test_realtime_mocked_sdp_roundtrip(self):
        c, _ = self.auth()
        answer = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        with override_settings(OPENAI_API_KEY="sk-test-not-real"):
            with patch("graph.views.exchange_sdp", return_value=answer) as mocked:
                r = c.post(
                    "/api/coach/realtime/",
                    {"sdp": "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n", "chip": "create"},
                    format="json",
                )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["sdp"], answer)
        mocked.assert_called_once()
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["chip"], "create")
        self.assertIn("prefs", kwargs["session"])
        self.assertTrue(kwargs["return_result"])

    def test_session_config_omits_openai_metadata(self):
        from graph.realtime import build_session_config

        cfg = build_session_config(
            voice="marin",
            thinking="high",
            chip="create",
            session={"prefs": {}, "ledger": {}, "memories": []},
        )
        self.assertNotIn("metadata", cfg)
        self.assertEqual(cfg["model"], "gpt-live-1.1")
        self.assertNotIn("type", cfg)
        self.assertEqual(cfg["audio"]["output"]["voice"], "marin")
        self.assertEqual(cfg["delegation"], {"type": "client"})
        self.assertNotIn("tools", cfg)

    def test_live_context_does_not_promote_unconfirmed_inferred_memories(self):
        from graph.coach import session_payload
        from graph.views import _workspace

        _client, user = self.auth()
        workspace = _workspace(user)
        Memory.objects.create(workspace=workspace, content="unconfirmed", status="active", memory_class="inferred", confidence=0.99)
        Memory.objects.create(workspace=workspace, content="confirmed", status="active", memory_class="stated")
        self.assertEqual([row["content"] for row in session_payload(workspace)["memories"]], ["confirmed"])

    @override_settings(OPENAI_API_KEY="fixture-only", OPENAI_REALTIME_MODEL="gpt-realtime-legacy")
    @patch("graph.realtime._post_calls", return_value=(404, '{"error":{"message":"model unknown"}}'))
    def test_live_model_failure_never_silently_falls_back(self, post):
        client, user = self.auth()
        response = client.post("/api/coach/realtime/", {"sdp": "v=0\r\ns=-\r\nt=0 0\r\n"}, format="json")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(AiUsageEvent.objects.get(user=user, service="realtime").model, "gpt-realtime-legacy")

    def test_realtime_sdp_keeps_trailing_newline(self):
        from graph.serializers import RealtimeOfferSerializer
        from graph.realtime import _normalize_sdp

        sdp = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        ser = RealtimeOfferSerializer(data={"sdp": sdp, "chip": "create"})
        self.assertTrue(ser.is_valid(), ser.errors)
        self.assertEqual(ser.validated_data["sdp"], sdp)
        trimmed = sdp.rstrip()
        self.assertTrue(_normalize_sdp(trimmed).endswith("\r\n"))

    @override_settings(OPENAI_API_KEY="sk-test-not-real", OPENAI_REALTIME_MODEL="gpt-live-1")
    def test_live_session_receipt_is_started_and_server_finalized(self):
        c, user = self.auth()
        answer = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        with patch(
            "graph.realtime._post_live_session",
            return_value=(200, {"session": {"id": "live-test-1"}, "transport": {"sdp": answer}}),
        ):
            started = c.post(
                "/api/coach/realtime/",
                {"sdp": "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n", "chip": "create"},
                format="json",
            )
        self.assertEqual(started.status_code, 200, started.data)
        self.assertEqual(started.data["session_id"], "live-test-1")
        event = AiUsageEvent.objects.get(request_id="live-test-1")
        self.assertEqual(event.status, "usage_unconfirmed")
        self.assertIsNotNone(event.call_duration_ms)
        ended = c.post("/api/coach/realtime/end/", {"session_id": "live-test-1"}, format="json")
        self.assertEqual(ended.status_code, 200, ended.data)
        event.refresh_from_db()
        self.assertEqual(event.status, "usage_unconfirmed")
        self.assertEqual(ended.data["usage_source"], "server_timed")

    @override_settings(OPENAI_API_KEY="fixture-only", OPENAI_REALTIME_MODEL="gpt-live-1")
    def test_failed_live_start_is_receipted_without_invented_usage(self):
        from graph.realtime import RealtimeError

        client, user = self.auth()
        with patch("graph.views.exchange_sdp", side_effect=RealtimeError("خطای اتصال", status=503)):
            response = client.post("/api/coach/realtime/", {"sdp": "v=0\r\ns=-\r\nt=0 0\r\n"}, format="json")
        self.assertEqual(response.status_code, 503)
        receipt = AiUsageEvent.objects.get(user=user, service="realtime")
        self.assertEqual(receipt.status, "failed")
        self.assertIsNone(receipt.duration_seconds)
        self.assertIsNone(receipt.cost_microusd)
        self.assertIsNotNone(receipt.call_duration_ms)

    def test_live_delegation_requires_owned_session_and_deduplicates(self):
        from billing.ai_usage import start_realtime_usage
        from graph.attach_llm import ProviderResult
        from graph.views import _workspace

        c, user = self.auth()
        ws = _workspace(user)
        start_realtime_usage(user=user, workspace=ws, model="gpt-live-1", session_id="live-owned")
        body = {"session_id": "live-owned", "delegation_id": "delegation-1", "text": "کار نان را اضافه کن", "chip": "create", "history": []}
        result = ProviderResult(text='{"route":"create","reply":""}', model="gpt-6-luna", request_id="resp-test", usage={"input_tokens": 2})
        with patch("graph.live_delegation.complete_json_result", return_value=result) as call:
            first = c.post("/api/coach/realtime/delegate/", body, format="json")
            second = c.post("/api/coach/realtime/delegate/", body, format="json")
        self.assertEqual(first.status_code, 200, first.data)
        self.assertIsNone(first.data["draft"])
        self.assertEqual(first.data["route_selection"]["selected"], "create")
        self.assertEqual(first.data["route_selection"]["delegation_id"], "delegation-1")
        self.assertEqual({row["key"] for row in first.data["route_selection"]["routes"]}, {"talk", "mine", "create", "edit", "chore", "memory"})
        self.assertFalse(Draft.objects.filter(workspace=ws).exists())
        self.assertEqual(first.data, second.data)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(c.post("/api/coach/realtime/delegate/", {**body, "session_id": "other"}, format="json").status_code, 404)

        confirm = {"session_id": "live-owned", "delegation_id": "delegation-1", "route": "create", "text": body["text"]}
        mismatch = c.post("/api/coach/realtime/delegate/confirm/", {**confirm, "text": "چیز دیگری"}, format="json")
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.data["code"], "route_mismatch")
        self.assertEqual(c.post("/api/coach/realtime/delegate/confirm/", {**confirm, "delegation_id": "never-proposed"}, format="json").status_code, 409)
        applied = c.post("/api/coach/realtime/delegate/confirm/", confirm, format="json")
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertIn("نان", applied.data["draft"]["proposal"]["title"])
        replay = c.post("/api/coach/realtime/delegate/confirm/", confirm, format="json")
        self.assertEqual(replay.data, applied.data)
        self.assertEqual(Draft.objects.filter(workspace=ws).count(), 1)

    def test_live_route_selection_can_be_switched_or_declined_before_any_write(self):
        from billing.ai_usage import start_realtime_usage
        from graph.attach_llm import ProviderResult
        from graph.views import _workspace

        c, user = self.auth()
        ws = _workspace(user)
        start_realtime_usage(user=user, workspace=ws, model="gpt-live-1", session_id="live-switch")
        result = ProviderResult(text='{"route":"create","reply":"یک کار تازه پیشنهاد بدهم؟"}', model="gpt-6-luna", request_id="resp-switch", usage={})
        text = "کارهای امروزم را بگو"
        with patch("graph.live_delegation.complete_json_result", return_value=result):
            for delegation in ("turn-a", "turn-b"):
                proposed = c.post("/api/coach/realtime/delegate/", {"session_id": "live-switch", "delegation_id": delegation, "text": text, "history": []}, format="json")
                self.assertEqual(proposed.data["route_selection"]["selected"], "create")
        switched = c.post("/api/coach/realtime/delegate/confirm/", {"session_id": "live-switch", "delegation_id": "turn-a", "route": "mine", "text": text}, format="json")
        self.assertEqual(switched.status_code, 200, switched.data)
        self.assertIsNone(switched.data["draft"])
        declined = c.post("/api/coach/realtime/delegate/confirm/", {"session_id": "live-switch", "delegation_id": "turn-b", "route": "talk", "text": text}, format="json")
        self.assertEqual(declined.status_code, 200)
        self.assertIsNone(declined.data["draft"])
        self.assertFalse(Draft.objects.filter(workspace=ws).exists())
        c.post("/api/coach/realtime/end/", {"session_id": "live-switch"}, format="json")
        ended = c.post("/api/coach/realtime/delegate/confirm/", {"session_id": "live-switch", "delegation_id": "turn-b", "route": "create", "text": text}, format="json")
        self.assertIn(ended.status_code, [404, 409])
        self.assertFalse(Draft.objects.filter(workspace=ws).exists())

    def test_live_talk_route_replies_without_route_selection(self):
        from billing.ai_usage import start_realtime_usage
        from graph.attach_llm import ProviderResult
        from graph.views import _workspace

        c, user = self.auth()
        ws = _workspace(user)
        start_realtime_usage(user=user, workspace=ws, model="gpt-live-1", session_id="live-talk")
        result = ProviderResult(text='{"route":"talk","reply":"سلام! در خدمتم."}', model="gpt-6-luna", request_id="resp-talk", usage={})
        with patch("graph.live_delegation.complete_json_result", return_value=result):
            response = c.post("/api/coach/realtime/delegate/", {"session_id": "live-talk", "delegation_id": "hi", "text": "سلام", "history": []}, format="json")
        self.assertNotIn("route_selection", response.data)
        self.assertEqual(response.data["bubbles"][0]["text"], "سلام! در خدمتم.")

    @override_settings(OPENAI_API_KEY="fixture-only")
    @patch("graph.views.exchange_sdp")
    def test_reloaded_coach_cannot_start_over_an_unknown_delivery(self, exchange):
        from graph.views import _workspace
        from graph.realtime import RealtimeExchange

        client, user = self.auth()
        exchange.return_value = RealtimeExchange(sdp="v=0\r\ns=-\r\nt=0 0\r\n", session_id="must-not-start", model="gpt-live-1")
        workspace = _workspace(user)
        IdempotencyRecord.objects.create(workspace=workspace, operation="live.delegate", key="pending-turn", request_hash="a" * 64)
        response = client.post("/api/coach/realtime/", {"sdp": "v=0\r\ns=-\r\nt=0 0\r\n"}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "live_delivery_unconfirmed")
        exchange.assert_not_called()

    def test_server_session_end_durably_closes_unfinished_delegations(self):
        from billing.ai_usage import start_realtime_usage
        from graph.views import _workspace

        client, user = self.auth()
        workspace = _workspace(user)
        start_realtime_usage(user=user, workspace=workspace, model="gpt-live-1", session_id="recover-owned-session")
        pending = IdempotencyRecord.objects.create(workspace=workspace, operation="live.delegate", key="recover-pending", request_hash="b" * 64, response_payload={"session_id": "recover-owned-session"})
        response = client.post("/api/coach/realtime/end/", {"session_id": "recover-owned-session"}, format="json")
        self.assertEqual(response.status_code, 200)
        pending.refresh_from_db()
        self.assertIsNotNone(pending.completed_at)
        self.assertEqual(pending.response_status, 409)
        self.assertEqual(pending.response_payload["code"], "live_session_ended")

    def test_realtime_invalid_sdp(self):
        c, _ = self.auth()
        with override_settings(OPENAI_API_KEY="sk-test-not-real"):
            r = c.post("/api/coach/realtime/", {"sdp": "not-an-offer", "chip": "create"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_read_mine_and_read_kr_tools(self):
        c, _ = self.auth()
        c.post("/api/items/", {"title": "رشد فروش", "okr_level": "key_result", "metric_target": 10}, format="json")
        mine = c.post("/api/coach/tool/", {"name": "read_mine", "arguments": {"filter": "open"}}, format="json")
        self.assertEqual(mine.status_code, 200)
        self.assertTrue(mine.data["ok"])
        self.assertGreaterEqual(mine.data["count"], 1)
        kr = c.post("/api/coach/tool/", {"name": "read_kr", "arguments": {"name": "رشد فروش"}}, format="json")
        self.assertEqual(kr.status_code, 200)
        self.assertTrue(kr.data["ok"])
        self.assertEqual(kr.data["metric_target"], 10)

    def test_vague_progress_does_not_draft(self):
        c, _ = self.auth()
        r = c.post("/api/coach/say/", {"chip": "edit", "text": "پیشرفت چطوره"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.data["draft"])
        self.assertIn("فعلی", r.data["bubbles"][-1]["text"])

    def test_memory_crud_from_settings(self):
        c, user = self.auth()
        r = c.post("/api/coach/memory/", {"content": "صبح زود کار می‌کنم"}, format="json")
        self.assertEqual(r.status_code, 201)
        pk = r.data["id"]
        listed = c.get("/api/coach/memory/")
        self.assertEqual(len(listed.data["memories"]), 1)
        gone = c.delete(f"/api/coach/memory/{pk}/")
        self.assertEqual(gone.status_code, 200)
        listed2 = c.get("/api/coach/memory/")
        self.assertEqual(listed2.data["memories"], [])
        self.assertEqual(Memory.objects.filter(workspace__owner=user, status="archived").count(), 1)


class IdempotencyAndRecurrenceTests(TestCase, ApiMixin):
    def test_offline_patch_replay_returns_original_result_and_rejects_key_reuse(self):
        client, user = self.auth()
        item = client.post("/api/items/", {"title": "نسخهٔ اولیه", "okr_level": "task"}, format="json").data
        body = {"title": "نسخهٔ آفلاین", "updated_at": item["updated_at"], "idempotency_key": "offline-patch-1"}
        first = client.patch(f"/api/items/{item['id']}/", body, format="json")
        self.assertEqual(first.status_code, 200, first.data)
        replay = client.patch(f"/api/items/{item['id']}/", body, format="json")
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data["updated_at"], first.data["updated_at"])
        changed = client.patch(f"/api/items/{item['id']}/", {**body, "title": "عنوان متفاوت"}, format="json")
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.data["code"], "idempotency_key_reused")
        self.assertEqual(
            IdempotencyRecord.objects.filter(workspace__owner=user, operation="workitem.patch", key="offline-patch-1").count(),
            1,
        )

    def test_same_idempotency_key_does_not_duplicate(self):
        c, user = self.auth()
        first = c.post("/api/capture/", {"title": "یک کار"}, format="json")
        self.assertEqual(first.status_code, 200)
        body = {"idempotency_key": "same-key", "accepted": first.data["proposal"]}
        applied = c.post(f"/api/drafts/{first.data['draft_id']}/apply/", body, format="json")
        self.assertEqual(applied.status_code, 201)
        second = c.post("/api/capture/", {"title": "یک کار"}, format="json")
        again = c.post(f"/api/drafts/{second.data['draft_id']}/apply/", body, format="json")
        self.assertEqual(again.status_code, 201)
        self.assertEqual(again.data["id"], applied.data["id"])
        self.assertEqual(
            WorkItem.objects.filter(workspace__owner=user, okr_level="task").count(),
            1,
        )

    def test_reusing_idempotency_key_with_changed_payload_conflicts(self):
        c, user = self.auth()
        first = c.post("/api/capture/", {"title": "یک کار"}, format="json")
        accepted = dict(first.data["proposal"])
        key = "payload-bound-key"
        applied = c.post(
            f"/api/drafts/{first.data['draft_id']}/apply/",
            {"idempotency_key": key, "accepted": accepted},
            format="json",
        )
        self.assertEqual(applied.status_code, 201, applied.data)

        second = c.post("/api/capture/", {"title": "یک کار دیگر"}, format="json")
        changed = {**accepted, "title": "درخواست تغییرکرده"}
        conflict = c.post(
            f"/api/drafts/{second.data['draft_id']}/apply/",
            {"idempotency_key": key, "accepted": changed},
            format="json",
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.data["code"], "idempotency_key_reused")
        self.assertEqual(WorkItem.objects.filter(workspace__owner=user, okr_level="task").count(), 1)


    def test_daily_done_spawns_next_occurrence(self):
        c, _ = self.auth()
        created = c.post(
            "/api/items/",
            {"title": "آب", "okr_level": "task", "recurrence": "daily"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        done = c.patch(f"/api/items/{created.data['id']}/", {"status": "done"}, format="json")
        self.assertEqual(done.status_code, 200)
        self.assertIsNotNone(done.data["spawned_id"])
        nxt = WorkItem.objects.get(pk=done.data["spawned_id"])
        self.assertEqual(nxt.status, "not_started")
        self.assertEqual(nxt.due_on, date.fromisoformat(created.data["due_on"]) + timedelta(days=1))
        self.assertEqual(nxt.recurrence, "daily")

    def test_rapid_patch_dones_on_a_daily_item_keep_one_copy_due_tomorrow(self):
        c, user = self.auth()
        created = c.post(
            "/api/items/",
            {"title": "فروش لپتاپ", "okr_level": "initiative", "recurrence": "daily", "due_on": local_today().isoformat()},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        first = c.patch(f"/api/items/{created.data['id']}/", {"status": "done"}, format="json")
        self.assertEqual(first.status_code, 200, first.data)
        tomorrow = local_today() + timedelta(days=1)
        self.assertEqual(first.data["spawned_due_on"], tomorrow.isoformat())
        self.assertTrue(first.data["recurrence_undo_token"])
        for _ in range(2):
            again = c.patch(f"/api/items/{first.data['spawned_id']}/", {"status": "done"}, format="json")
            self.assertEqual(again.status_code, 400, again.data)
            self.assertIn("status", again.data)
        open_copies = WorkItem.objects.filter(
            workspace__owner=user, title="فروش لپتاپ", status__in=WorkItem.STATUS_ACTIVE
        )
        self.assertEqual([i.due_on for i in open_copies], [tomorrow])

    def test_explicit_early_initiative_completion_keeps_weekly_anchor(self):
        client, user = self.auth()
        scheduled = local_today() + timedelta(days=11)
        item = client.post("/api/items/", {
            "title": "Weekly report", "okr_level": "initiative", "recurrence": "weekly",
            "due_on": scheduled.isoformat(),
        }, format="json").data
        url = f"/api/items/{item['id']}/"
        self.assertEqual(client.patch(url, {"status": "done"}, format="json").status_code, 400)
        payload = {"status": "done", "routine_action": "early", "updated_at": item["updated_at"]}
        self.assertEqual(client.patch(url, {**payload, "recurrence": "none"}, format="json").status_code, 400)
        done = client.patch(url, payload, format="json")
        self.assertEqual(done.status_code, 200, done.data)
        self.assertEqual(done.data["due_on"], scheduled.isoformat())
        self.assertEqual(done.data["spawned_due_on"], (scheduled + timedelta(days=7)).isoformat())

    def test_future_daily_copy_stays_out_of_today_even_when_urgent(self):
        _, user = self.auth()
        ws = resolve_request_workspace(user)
        today = local_today()
        current = WorkItem.objects.create(
            workspace=ws, title="هر روز", okr_level="task", urgency=3, recurrence="daily", due_on=today
        )
        future = WorkItem.objects.create(
            workspace=ws, title="هر روز", okr_level="task", urgency=3, recurrence="daily",
            due_on=today + timedelta(days=1),
        )
        ids = [i.pk for i in rank_today([current, future], today)]
        self.assertIn(current.pk, ids)
        self.assertNotIn(future.pk, ids)

    def test_recurrence_cap_uses_the_profile_local_day(self):
        c, user = self.auth()
        Profile.objects.filter(user=user).update(timezone="America/Los_Angeles")
        utc_now = datetime(2026, 1, 1, 2, 0, tzinfo=datetime_timezone.utc)  # 2025-12-31 in LA
        with patch("django.utils.timezone.now", return_value=utc_now):
            created = c.post(
                "/api/items/",
                {"title": "آب", "okr_level": "initiative", "recurrence": "daily", "due_on": "2025-12-31"},
                format="json",
            )
            self.assertEqual(created.status_code, 201, created.data)
            done = c.patch(f"/api/items/{created.data['id']}/", {"status": "done"}, format="json")
            self.assertEqual(done.status_code, 200, done.data)
            self.assertEqual(done.data["spawned_due_on"], "2026-01-01")
            ahead = c.patch(f"/api/items/{done.data['spawned_id']}/", {"status": "done"}, format="json")
            self.assertEqual(ahead.status_code, 400, ahead.data)

    def test_negative_current_rejected(self):
        c, _ = self.auth()
        kr = c.post(
            "/api/items/",
            {"title": "KR", "okr_level": "key_result", "metric_target": 10},
            format="json",
        ).data
        r = c.post(f"/api/items/{kr['id']}/current/", {"metric_current": -1}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_stale_updated_at_conflicts(self):
        c, _ = self.auth()
        item = c.post("/api/items/", {"title": "t", "okr_level": "task"}, format="json").data
        WorkItem.objects.filter(pk=item["id"]).update(updated_at=timezone.now() - timedelta(days=1))
        stale = c.patch(
            f"/api/items/{item['id']}/",
            {"title": "کهنه", "updated_at": item["updated_at"]},
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_revision")

        invalid = c.patch(
            f"/api/items/{item['id']}/",
            {"title": "ورودی نامعتبر", "updated_at": "not-a-date"},
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.data["code"], "revision_invalid")

    def test_prioritize_route_removed(self):
        c, _ = self.auth()
        r = c.post("/api/prioritize/", {}, format="json")
        self.assertEqual(r.status_code, 404)

    def test_defer_hides_from_today(self):
        c, _ = self.auth()
        item = c.post("/api/items/", {"title": "بعدا", "okr_level": "task"}, format="json").data
        tomorrow = (local_today() + timedelta(days=1)).isoformat()
        c.patch(f"/api/items/{item['id']}/", {"defer_on": tomorrow}, format="json")
        titles = [i["title"] for i in c.get("/api/today/").data["items"]]
        self.assertNotIn("بعدا", titles)


class IdempotencyRlsTests(TestCase, ApiMixin):
    def test_response_records_require_the_workspace_rls_context(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cur:
            cur.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            if cur.fetchone()[0]:
                self.skipTest("RLS must be tested with a non-bypass application role")

        client, user = self.auth()
        capture = client.post("/api/capture/", {"title": "RLS row"}, format="json")
        applied = client.post(
            f"/api/drafts/{capture.data['draft_id']}/apply/",
            {"idempotency_key": "rls-test-key", "accepted": capture.data["proposal"]},
            format="json",
        )
        self.assertEqual(applied.status_code, 201, applied.data)

        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.user_id', %s, true)", [str(user.pk)])
            cur.execute("SELECT set_config('app.is_staff', '0', true)")
        record = IdempotencyRecord.objects.filter(
            workspace__owner=user, operation="draft.apply", key="rls-test-key"
        ).first()
        self.assertIsNotNone(record)
        workspace_id = record.workspace_id

        with connection.cursor() as cur:
            cur.execute("SELECT set_config('app.user_id', '', true)")
            cur.execute("SELECT set_config('app.is_staff', '0', true)")
        self.assertFalse(IdempotencyRecord.objects.filter(pk=record.pk).exists())
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                IdempotencyRecord.objects.create(
                    workspace_id=workspace_id,
                    operation="draft.apply",
                    key="forbidden-test-key",
                    request_hash="0" * 64,
                )
