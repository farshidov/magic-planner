import json
import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from io import StringIO

from accounts.models import Profile
from analytics.models import WorkspaceFeatureFlag
from graph.models import WorkItem, Workspace

from .context import build_must_win_state
from .client import evaluate_state
from .models import SemanticJudgment, SemanticUsageDay
from .questions import CONTEXT_VERSION, POLICY_VERSION, questions_for_initiatives
from .services import (
    USE_CASE,
    _answer_json,
    enqueue_must_win_shadow,
    evaluate_must_win_shadow,
    record_deterministic_override,
)

User = get_user_model()


def encoded_answer(kind, **values):
    return SimpleNamespace(type=kind, **values)


class SemanticShadowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="semantic@example.test", email="semantic@example.test")
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.set_context(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.objective = WorkItem.objects.create(
            workspace=self.workspace, title="افزایش رضایت مشتری", okr_level=WorkItem.OKR_OBJECTIVE
        )
        self.result = WorkItem.objects.create(
            workspace=self.workspace,
            title="افزایش رضایت از ۷۰ به ۸۰ درصد",
            okr_level=WorkItem.OKR_KEY_RESULT,
            parent=self.objective,
            metric_current=70,
            metric_target=80,
            metric_unit="درصد",
        )
        self.initiative = WorkItem.objects.create(
            workspace=self.workspace, title="پیگیری بازخورد", okr_level=WorkItem.OKR_INITIATIVE, parent=self.result
        )
        self.task = WorkItem.objects.create(
            workspace=self.workspace, title="تماس با پنج مشتری", body="متن خصوصی که هرگز ارسال نمی‌شود",
            okr_level=WorkItem.OKR_TASK, parent=self.initiative,
        )

    @staticmethod
    def set_context(user_id=None, staff=False):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.user_id', %s, false)", [str(user_id or "")])
                cursor.execute("SELECT set_config('app.is_staff', %s, false)", ["1" if staff else "0"])

    def enable(self):
        self.set_context(self.user.pk)
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="jev_semantics", enabled=True)

    def make_judgment(self, *, context_hash="a" * 64, status=SemanticJudgment.STATUS_COMPLETE, task_id=None):
        return SemanticJudgment.objects.create(
            workspace=self.workspace,
            requested_by=self.user,
            use_case=USE_CASE,
            subject_id=task_id or self.task.pk,
            local_date=date(2026, 9, 27),
            context_hash=context_hash,
            context_version=CONTEXT_VERSION,
            policy_version=POLICY_VERSION,
            requested_model="jev-1.13.0",
            status=status,
        )

    def test_context_is_bounded_minimal_versioned_and_has_candidate_no_match(self):
        built = build_must_win_state(self.workspace, self.task, date(2026, 9, 27))
        self.assertIsNotNone(built)
        state, options, digest = built
        self.assertEqual(len(digest), 64)
        self.assertEqual(len(options), 1)
        self.assertEqual(state["task"]["title"], self.task.title)
        self.assertNotIn("body", json.dumps(state, ensure_ascii=False))
        self.assertNotIn("متن خصوصی", json.dumps(state, ensure_ascii=False))
        self.assertNotIn(str(self.task.pk), json.dumps(state))
        questions = questions_for_initiatives(options)
        self.assertEqual(set(questions), {"supports_key_result", "actionability", "best_existing_initiative"})
        self.assertIn("none", questions["best_existing_initiative"].criteria)

    @override_settings(TYPESAFE_API_KEY="", TYPESAFE_DAILY_SHADOW_CAP=5)
    def test_missing_key_and_default_off_feature_do_not_enqueue_or_write(self):
        self.assertIsNone(enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27)))
        self.enable()
        self.assertIsNone(enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27)))
        self.assertFalse(SemanticJudgment.objects.exists())

    @override_settings(TYPESAFE_API_KEY="test-key", TYPESAFE_DAILY_SHADOW_CAP=5)
    def test_enqueue_is_idempotent_and_records_versioned_shadow_metadata(self):
        self.enable()
        with patch("semantic_judgments.tasks.evaluate_must_win_shadow_task.apply_async") as send, self.captureOnCommitCallbacks(execute=True):
            row = enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27))
            repeated = enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27))
        self.assertIsNotNone(row)
        self.assertIsNone(repeated)
        self.assertEqual(row.status, SemanticJudgment.STATUS_PENDING)
        self.assertEqual(row.context_version, CONTEXT_VERSION)
        self.assertEqual(row.policy_version, POLICY_VERSION)
        self.assertEqual(row.requested_model, "jev-1.14.0")
        self.assertEqual(send.call_count, 1)
        usage = SemanticUsageDay.objects.get(workspace=self.workspace)
        self.assertEqual(usage.request_count, 1)
        self.assertEqual(row.answers, {})

    @override_settings(TYPESAFE_API_KEY="test-key", TYPESAFE_DAILY_SHADOW_CAP=5)
    def test_worker_marks_changed_context_stale_without_provider_call(self):
        self.enable()
        row = enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27))
        self.set_context(self.user.pk)
        self.task.title = "تغییر پس از نمایش Today"
        self.task.save(update_fields=["title", "updated_at"])
        with patch("semantic_judgments.client.evaluate_state") as call:
            self.assertFalse(evaluate_must_win_shadow(
                judgment_id=row.pk, workspace_id=self.workspace.pk, user_id=self.user.pk,
                task_id=self.task.pk, day="2026-09-27",
            ))
        call.assert_not_called()
        self.set_context(self.user.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, SemanticJudgment.STATUS_STALE)
        self.assertEqual(row.error_code, "context_changed")

    @override_settings(TYPESAFE_API_KEY="test-key", TYPESAFE_DAILY_SHADOW_CAP=5)
    def test_worker_persists_typed_answers_model_and_token_cost_without_raw_context(self):
        self.enable()
        row = enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27))
        reloaded_task = WorkItem.objects.filter(pk=self.task.pk).select_related("parent__parent__parent").first()
        reloaded_build = build_must_win_state(row.workspace, reloaded_task, date(2026, 9, 27))
        self.assertEqual(build_must_win_state(self.workspace, self.task, date(2026, 9, 27))[0], reloaded_build[0])
        response = SimpleNamespace(
            model="jev-1.13.0",
            answers={
                "supports_key_result": encoded_answer("noul", noul=0.83),
                "actionability": encoded_answer(
                    "score", score=2.7, confidence=0.8, probabilities={"0": 0.0, "1": 0.1, "2": 0.1, "3": 0.8}
                ),
                "best_existing_initiative": encoded_answer(
                    "choice", choice="candidate_1", confidence=0.9,
                    probabilities={"candidate_1": 0.9, "none": 0.1},
                ),
            },
            usage=SimpleNamespace(input_tokens=200, output_tokens=50),
        )
        with patch("semantic_judgments.client.evaluate_state", return_value=response) as call:
            result = evaluate_must_win_shadow(
                judgment_id=row.pk, workspace_id=self.workspace.pk, user_id=self.user.pk,
                task_id=self.task.pk, day="2026-09-27",
            )
        self.set_context(self.user.pk)
        row.refresh_from_db()
        self.assertTrue(result, (row.status, row.error_code))
        state = call.call_args.args[0]
        self.assertNotIn("body", state)
        usage = SemanticUsageDay.objects.get(workspace=self.workspace)
        self.assertEqual(row.status, SemanticJudgment.STATUS_COMPLETE)
        self.assertEqual(row.returned_model, "jev-1.13.0")
        self.assertEqual(row.input_tokens, 200)
        self.assertEqual(row.output_tokens, 50)
        self.assertEqual(row.answers["supports_key_result"]["probability"], 0.83)
        self.assertEqual(row.answers["actionability"]["score"], 2.7)
        self.assertEqual(row.answers["best_existing_initiative"]["choice"], "candidate_1")
        self.assertEqual(usage.input_tokens, 200)
        self.assertEqual(usage.output_tokens, 50)

    def test_typed_answer_serialization_preserves_distribution_and_noul_probability(self):
        response = SimpleNamespace(answers={
            "fit": encoded_answer("choice", choice="none", confidence=0.62, probabilities={"a": 0.3, "none": 0.7}),
            "alignment": encoded_answer("noul", noul=0.42),
        })
        result = _answer_json(response)
        self.assertEqual(result["fit"]["probabilities"]["none"], 0.7)
        self.assertIsNone(result["alignment"]["confidence"])

    @override_settings(TYPESAFE_API_KEY="server-only-test-key", TYPESAFE_MODEL="jev-1.13.0", TYPESAFE_TIMEOUT_SECONDS=4)
    @patch("typesafe_sdk.TypeSafeClient")
    def test_sdk_client_uses_server_key_pinned_model_and_bounded_no_retry_policy(self, client_class):
        client = client_class.return_value.__enter__.return_value
        expected = object()
        client.system_one.return_value = expected
        questions = questions_for_initiatives({"candidate_1": "مشتری"})
        response = evaluate_state({"task": {"title": "تماس"}}, questions)
        self.assertIs(response, expected)
        kwargs = client_class.call_args.kwargs
        self.assertEqual(kwargs["api_key"], "server-only-test-key")
        self.assertEqual(kwargs["model"], "jev-1.13.0")
        self.assertEqual(kwargs["timeout"], 4)
        self.assertEqual(kwargs["retry"].max_retries, 0)
        call = client.system_one.call_args.kwargs
        self.assertEqual(call["model"], "jev-1.13.0")
        self.assertEqual(call["timeout"], 4)
        self.assertEqual(call["retry"].max_retries, 0)
        self.assertEqual(set(call["questions"]), {"supports_key_result", "actionability", "best_existing_initiative"})

    def test_explicit_deterministic_pick_change_is_measured_separately_from_judgment(self):
        row = self.make_judgment()
        self.assertEqual(record_deterministic_override(self.workspace, row.local_date, uuid.uuid4()), 1)
        row.refresh_from_db()
        self.assertTrue(row.user_overrode_deterministic_pick)
        self.assertIsNotNone(row.override_recorded_at)

    @override_settings(TYPESAFE_API_KEY="test-key", TYPESAFE_DAILY_SHADOW_CAP=1)
    def test_daily_workspace_request_cap_prevents_additional_provider_work(self):
        self.enable()
        _other_objective = WorkItem.objects.create(
            workspace=self.workspace, title="هدف دوم", okr_level=WorkItem.OKR_OBJECTIVE
        )
        other_result = WorkItem.objects.create(
            workspace=self.workspace, title="نتیجهٔ دوم", okr_level=WorkItem.OKR_KEY_RESULT, parent=_other_objective
        )
        other_initiative = WorkItem.objects.create(
            workspace=self.workspace, title="ابتکار دوم", okr_level=WorkItem.OKR_INITIATIVE, parent=other_result
        )
        other_task = WorkItem.objects.create(
            workspace=self.workspace, title="کار دوم", okr_level=WorkItem.OKR_TASK, parent=other_initiative
        )
        with patch("semantic_judgments.tasks.evaluate_must_win_shadow_task.apply_async") as send, self.captureOnCommitCallbacks(execute=True):
            first = enqueue_must_win_shadow(self.workspace, self.user, self.task, date(2026, 9, 27))
            second = enqueue_must_win_shadow(self.workspace, self.user, other_task, date(2026, 9, 27))
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(send.call_count, 1)
        self.set_context(self.user.pk)
        self.assertEqual(SemanticUsageDay.objects.get(workspace=self.workspace).request_count, 1)

    @override_settings(TYPESAFE_API_KEY="test-key", TYPESAFE_DAILY_SHADOW_CAP=5)
    def test_today_returns_deterministic_pick_while_semantics_runs_only_as_shadow(self):
        self.enable()
        WorkspaceFeatureFlag.objects.create(workspace=self.workspace, key="weekly_planning", enabled=True)
        from rest_framework.test import APIClient
        from rest_framework_simplejwt.tokens import RefreshToken

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        with patch("semantic_judgments.tasks.evaluate_must_win_shadow_task.apply_async") as send, self.captureOnCommitCallbacks(execute=True):
            response = client.get("/api/planning/today/?date=2026-09-27")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["must_win"]["task"]["id"], str(self.task.pk))
        send.assert_called_once()
        self.set_context(self.user.pk)
        row = SemanticJudgment.objects.get(workspace=self.workspace, subject_id=self.task.pk)
        self.assertEqual(row.status, SemanticJudgment.STATUS_PENDING)
        self.assertFalse(row.answers)
        self.assertFalse(self.workspace.strategic_commitments.exists())
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, WorkItem.STATUS_NOT_STARTED)

    def test_evaluation_command_is_fixture_only_without_explicit_live_flag(self):
        output = StringIO()
        call_command("evaluate_jev_datasets", stdout=output)
        report = json.loads(output.getvalue())
        self.assertFalse(report["live"])
        self.assertEqual(report["metrics"]["status"], "fixture_review_required")
        with override_settings(TYPESAFE_API_KEY=""):
            with self.assertRaises(CommandError):
                call_command("evaluate_jev_datasets", live=True, stdout=StringIO())

    def test_aggregate_shadow_report_omits_task_and_account_identifiers(self):
        row = self.make_judgment()
        # The command's default window is rolling; keep this sample inside it
        # while the other semantic fixtures remain anchored to their test day.
        row.local_date = timezone.localdate()
        row.save(update_fields=["local_date"])
        row.answers = {"actionability": {"type": "score", "confidence": 0.42}}
        row.user_overrode_deterministic_pick = True
        row.save(update_fields=["answers", "user_overrode_deterministic_pick"])
        output = StringIO()
        call_command("report_jev_shadow", stdout=output)
        report = json.loads(output.getvalue())
        self.assertEqual(report["confidence_sample_count"], 1)
        self.assertEqual(report["explicit_deterministic_pick_overrides"], 1)
        self.assertNotIn("subject_id", report)
        self.assertNotIn("user_id", report)
        self.assertNotIn("task_id", report)

    def test_evaluation_fixtures_are_balanced_across_languages_and_have_complete_labels(self):
        from pathlib import Path

        path = Path(__file__).parent / "evaluation_sets" / "v1.json"
        fixtures = json.loads(path.read_text())
        self.assertEqual(fixtures["version"], "planner-semantic-v1")
        for name, dataset in fixtures["datasets"].items():
            languages = {sample["language"] for sample in dataset["samples"]}
            self.assertEqual(languages, {"fa", "en"}, name)
            self.assertGreaterEqual(len(dataset["samples"]), 6, name)
            self.assertTrue(all(
                (sample.get("expected") is not None)
                or (sample.get("expected_min") is not None and sample.get("expected_max") is not None)
                for sample in dataset["samples"]
            ), name)

    def test_judgments_and_usage_are_isolated_by_forced_postgres_rls(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL RLS integration test")
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
            if cursor.fetchone()[0]:
                self.skipTest("RLS must run with the NOBYPASSRLS application role")
        self.set_context(self.user.pk)
        row = self.make_judgment()
        SemanticUsageDay.objects.create(workspace=self.workspace, day=row.local_date, request_count=1)
        self.set_context(None)
        self.assertFalse(SemanticJudgment.objects.filter(pk=row.pk).exists())
        self.assertFalse(SemanticUsageDay.objects.filter(workspace_id=self.workspace.pk).exists())
