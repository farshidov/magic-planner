from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.query import QuerySet
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from graph.coach import execute_coach_tool, set_pref
from graph.models import Draft, Preference, Workspace
from graph.packs import install_pack
from graph.tests import _set_test_tenant
from graph.views import apply_draft_view, reject_draft_view


class WriteBoundaryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="decision-write-boundary", is_staff=True)
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        install_pack(self.workspace, "okr")
        self.factory = APIRequestFactory()

    def draft(self, kind=Draft.KIND_CAPTURE, payload=None, **fields):
        return Draft.objects.create(
            workspace=self.workspace, kind=kind, payload=payload or {"title": "یک کار", "okr_level": "task"},
            expires_at=timezone.now() + timedelta(minutes=30), **fields,
        )

    def call(self, draft, *, reject=False, resolve=False):
        action = "reject" if reject else "apply"
        request = self.factory.post(f"/api/drafts/{draft.pk}/{action}/", {"idempotency_key": str(draft.pk), "resolve_decision": resolve}, format="json")
        force_authenticate(request, user=self.user)
        return (reject_draft_view if reject else apply_draft_view)(request, draft.pk)

    def test_code_blocked_draft_cannot_be_authorized_by_acknowledgement(self):
        draft = self.draft(validation={"decision": {"code_blocked": True, "mode": "hold", "shadow": False}})
        response = self.call(draft, resolve=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "decision_code_blocked")
        self.assertFalse(self.workspace.items.filter(okr_level="task").exists())

    def test_explicitly_repaired_title_is_still_domain_validated_and_confirmable(self):
        draft = self.draft(validation={"decision": {"code_blocked": True, "mode": "hold", "shadow": False}})
        request = self.factory.post(f"/api/drafts/{draft.pk}/apply/", {
            "accepted": {"title": "عنوان اصلاح‌شده توسط کاربر"}, "resolve_decision": True,
        }, format="json")
        force_authenticate(request, user=self.user)
        response = apply_draft_view(request, draft.pk)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self.workspace.items.filter(title="عنوان اصلاح‌شده توسط کاربر").exists())

    def test_apply_and_reject_lock_workspace_before_draft(self):
        original = QuerySet.select_for_update
        for reject in (False, True):
            locks = []
            def observe(queryset, *arguments, **keywords):
                if queryset.model in {Workspace, Draft}:
                    locks.append(queryset.model.__name__)
                return original(queryset, *arguments, **keywords)
            with patch.object(QuerySet, "select_for_update", new=observe):
                response = self.call(self.draft(), reject=reject)
            self.assertLess(response.status_code, 300, response.data)
            self.assertEqual(locks[0], "Workspace")
            self.assertIn("Draft", locks)

    def test_direct_settings_lock_workspace_before_preference(self):
        original = QuerySet.select_for_update
        locks = []
        def observe(queryset, *arguments, **keywords):
            if queryset.model in {Workspace, Preference}:
                locks.append(queryset.model.__name__)
            return original(queryset, *arguments, **keywords)
        with patch.object(QuerySet, "select_for_update", new=observe):
            set_pref(self.workspace, "realtime_voice", "marin")
        self.assertEqual(locks[0], "Workspace")

    def test_model_tool_text_cannot_silently_write_preferences(self):
        for name, args in (("propose_work", {"text": "صدا marin", "chip": "create"}),
                           ("propose_memory", {"content": "تفکر زیاد", "source": "explicit"})):
            self.workspace.drafts.all().delete()
            result = execute_coach_tool(self.workspace, name, args, make_draft=lambda workspace, kind, payload: self.draft(kind, payload))
            self.assertTrue(result.get("draft"))
            self.assertFalse(Preference.objects.filter(workspace=self.workspace).exists())
