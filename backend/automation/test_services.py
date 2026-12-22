from __future__ import annotations

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from graph.models import WorkItem, Workspace
from personal_context.models import PersonalContext, PersonalProfile, TaskPattern

from .models import AutomationBatch
from .policy import POLICY_VERSION
from .services import (
    DECISION_KEY,
    _context_state,
    _personal_autofill_idempotency_key,
    _normalize_candidate,
    _payload_schema,
    _validate_operation,
    apply_batch,
    create_autofill_job,
)


class PersonalAutomationPolicyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="automation-policy-user", email="automation-policy@example.com"
        )
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(
            owner=self.user,
            personal_automation_mode=Workspace.PERSONAL_AUTOMATION_ACTIVE,
            personal_automation_policy_version=POLICY_VERSION,
        )
        self.profile = PersonalProfile.objects.create(
            workspace=self.workspace, policy_version=POLICY_VERSION
        )
        self.item = WorkItem.objects.create(
            workspace=self.workspace, title="گزارش", okr_level=WorkItem.OKR_TASK
        )

    def _batch(self, *, policy_version=POLICY_VERSION, field="body", value="جزئیات"):
        return AutomationBatch.objects.create(
            workspace=self.workspace,
            policy_version=policy_version,
            operations=[{
                "operation_id": "operation-1",
                "target_id": str(self.item.pk),
                "target_revision": self.item.revision,
                "changes": {field: value},
                "before": {field: None},
                "evidence_refs": {field: ["متن کار"]},
                "risk_class": "low",
            }],
            source_revisions={
                "item": str(self.item.revision),
                "profile": str(self.profile.revision),
            },
            before_snapshot={"item": {"id": str(self.item.pk)}},
            idempotency_key=f"batch-{field}-{value}",
            status=AutomationBatch.STATUS_READY,
        )

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_global_off_wins_over_active_workspace(self):
        batch = self._batch()
        with override_settings(PERSONAL_AUTOMATION_MODE="off"):
            result = apply_batch(batch)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["reason"], "automation_disabled")
        batch.refresh_from_db()
        self.assertEqual(batch.status, AutomationBatch.STATUS_STALE)

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_shadow_mode_never_applies_and_keeps_proposal(self):
        self.workspace.personal_automation_mode = Workspace.PERSONAL_AUTOMATION_SHADOW
        self.workspace.save(update_fields=["personal_automation_mode"])
        batch = self._batch()

        result = apply_batch(batch)

        self.assertEqual(result["status"], "shadow_blocked")
        self.assertEqual(self.item.refresh_from_db(), None)
        self.assertEqual(self.item.body, "")
        batch.refresh_from_db()
        self.assertEqual(batch.status, AutomationBatch.STATUS_PROPOSED)

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_active_requires_matching_policy_versions(self):
        self.workspace.personal_automation_policy_version = "old_policy"
        self.workspace.save(update_fields=["personal_automation_policy_version"])
        batch = self._batch()

        result = apply_batch(batch)

        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["reason"], "policy_version_conflict")

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_active_applies_only_when_policy_and_calibration_match(self):
        batch = self._batch()

        result = apply_batch(batch)

        self.assertEqual(result["status"], "applied")
        self.item.refresh_from_db()
        self.assertEqual(self.item.body, "جزئیات")

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_active_batch_can_assign_context_and_undo_it(self):
        context = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_PROJECT,
            label="پروژهٔ شخصی",
            scope_mode=PersonalContext.SCOPE_MANAGED,
        )
        batch = self._batch(field="primary_context_id", value=str(context.pk))
        result = apply_batch(batch)
        self.assertEqual(result["status"], "applied")
        self.item.refresh_from_db()
        self.assertEqual(self.item.primary_context_id, context.pk)

        from .services import undo_batch
        undo = undo_batch(batch, expected_revision=batch.revision + 1)
        self.assertEqual(undo["status"], "undone")
        self.item.refresh_from_db()
        self.assertIsNone(self.item.primary_context_id)

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_undo_refuses_a_later_edit_to_the_same_field(self):
        batch = self._batch()
        self.assertEqual(apply_batch(batch)["status"], "applied")
        self.item.body = "ویرایش کاربر"
        self.item.save(update_fields=["body", "updated_at"])
        from .services import undo_batch
        result = undo_batch(batch, expected_revision=batch.revision + 1)
        self.assertEqual(result["status"], "undo_conflict")
        self.item.refresh_from_db()
        self.assertEqual(self.item.body, "ویرایش کاربر")

    @override_settings(
        PERSONAL_CONTEXT_AUTOFILL_ENABLED=True,
        PERSONAL_AUTOMATION_MODE="active",
        PERSONAL_AUTOMATION_CALIBRATED_KEYS=(DECISION_KEY,),
    )
    def test_partial_undo_preserves_existing_parent(self):
        from .services import undo_batch

        parent = WorkItem.objects.create(workspace=self.workspace, title="ابتکار", okr_level="initiative")
        self.item.parent = parent
        self.item.save(update_fields=["parent"])
        batch = self._batch()
        self.assertEqual(apply_batch(batch)["status"], "applied")
        self.assertEqual(undo_batch(batch)["status"], "undone")
        self.item.refresh_from_db()
        self.assertEqual(self.item.parent_id, parent.pk)
        self.assertEqual(self.item.body, "")

    def test_context_state_exposes_only_confirmed_patterns_on_managed_contexts(self):
        managed = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_ROLE,
            label="اصلی",
            scope_mode=PersonalContext.SCOPE_MANAGED,
        )
        busy = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_ROLE,
            label="اشغال",
            scope_mode=PersonalContext.SCOPE_BUSY_ONLY,
        )
        archived = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_ROLE,
            label="قدیمی",
            status=PersonalContext.STATUS_ARCHIVED,
        )
        valid = TaskPattern.objects.create(
            workspace=self.workspace, context=managed, title="معتبر", status=TaskPattern.STATUS_CONFIRMED
        )
        TaskPattern.objects.create(
            workspace=self.workspace, context=busy, title="فقط زمان", status=TaskPattern.STATUS_CONFIRMED
        )
        TaskPattern.objects.create(
            workspace=self.workspace, context=archived, title="قدیمی", status=TaskPattern.STATUS_CONFIRMED
        )
        TaskPattern.objects.create(
            workspace=self.workspace, context=managed, title="پیشنهادی", status=TaskPattern.STATUS_PROPOSED
        )

        contexts, patterns = _context_state(self.workspace, self.item)

        self.assertEqual({row["id"] for row in patterns}, {str(valid.pk)})

    def test_operation_rejects_confirmed_pattern_on_busy_only_context(self):
        context = PersonalContext.objects.create(
            workspace=self.workspace,
            kind=PersonalContext.KIND_ROLE,
            label="فقط زمان",
            scope_mode=PersonalContext.SCOPE_BUSY_ONLY,
        )
        pattern = TaskPattern.objects.create(
            workspace=self.workspace,
            context=context,
            title="الگو",
            status=TaskPattern.STATUS_CONFIRMED,
        )
        operation = {
            "target_id": str(self.item.pk),
            "target_revision": self.item.revision,
            "changes": {"task_pattern_id": str(pattern.pk)},
            "evidence_refs": {"task_pattern_id": ["متن کار"]},
        }

        with self.assertRaisesMessage(ValueError, "task_pattern_invalid"):
            _validate_operation(self.item, operation, self.workspace)

    @override_settings(PERSONAL_CONTEXT_AUTOFILL_ENABLED=True, PERSONAL_AUTOMATION_MODE="active")
    def test_personal_autofill_job_key_is_bounded_for_long_event_ids(self):
        event_id = "event-" + ("x" * 5000)
        key = _personal_autofill_idempotency_key(self.item, event_id)
        self.assertEqual(len(key), 64)

        job = create_autofill_job(
            workspace=self.workspace, user=self.user, item=self.item, event_id=event_id
        )
        self.assertEqual(job.idempotency_key, key)
        self.assertLessEqual(len(job.idempotency_key), 64)

    @override_settings(PERSONAL_CONTEXT_AUTOFILL_ENABLED=True, PERSONAL_AUTOMATION_MODE="shadow")
    def test_job_scores_jev_answers_against_the_candidate_evidence(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from .services import process_autofill_job

        source = f"item:{self.item.pk}:r{self.item.revision}"
        proposed = {
            "changes": {"body": "جزئیات گزارش"},
            "evidence_by_field": {"body": [source]},
            "reason_codes": [],
            "question": None,
        }

        def evaluate(state, questions, *, long_context):
            self.assertEqual(state["candidate"]["changes"], proposed["changes"])
            self.assertEqual(state["evidence_by_field"], proposed["evidence_by_field"])
            answers = {
                name: SimpleNamespace(type="noul", noul=1 if name.endswith("_supported") else 0)
                for name in questions
            }
            return SimpleNamespace(answers=answers, model="jev-test")

        job = create_autofill_job(workspace=self.workspace, user=self.user, item=self.item)
        with (
            patch("ai.runtime.check_provider_guard"),
            patch("ai.personal_provider.complete_personal_json", return_value=SimpleNamespace(json=proposed)),
            patch("automation.jev.evaluate_state", side_effect=evaluate),
        ):
            result = process_autofill_job(job)
        self.assertEqual(result["status"], "shadow_recorded", result)
        batch = AutomationBatch.objects.get(pk=result["batch_id"])
        self.assertEqual(batch.operations[0]["changes"], proposed["changes"])
        self.item.refresh_from_db()
        self.assertEqual(self.item.body, "")

    def test_strict_provider_schema_uses_bounded_arrays_for_dynamic_fields(self):
        schema = _payload_schema()
        self.assertEqual(schema["properties"]["changes"]["items"]["additionalProperties"], False)
        self.assertEqual(schema["properties"]["evidence_by_field"]["items"]["additionalProperties"], False)
        self.assertNotIn("additionalProperties", schema["properties"]["changes"])
        self.assertNotIn("additionalProperties", schema["properties"]["evidence_by_field"])

        def walk(value):
            if isinstance(value, dict):
                self.assertNotEqual(value.get("additionalProperties"), True)
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(schema)

    def test_normalize_candidate_converts_strict_array_contract(self):
        candidate = _normalize_candidate(
            {
                "changes": [{"field": "estimated_minutes", "value_json": "30"}],
                "evidence_by_field": [{"field": "estimated_minutes", "refs": [f"item:{self.item.pk}:r{self.item.revision}"]}],
                "reason_codes": [],
                "question": {
                    "field": "estimated_minutes",
                    "text": "چند دقیقه زمان می‌برد؟",
                    "options": [
                        {"key": "short", "label": "کوتاه", "value_json": "15"},
                        {"key": "long", "label": "طولانی", "value_json": "60"},
                    ],
                },
            },
            self.item,
            [],
            [],
            self.profile,
        )
        self.assertEqual(candidate["changes"], {"estimated_minutes": 30})
        self.assertEqual(candidate["evidence_by_field"], {"estimated_minutes": [f"item:{self.item.pk}:r{self.item.revision}"]})
        self.assertEqual(candidate["question"]["options"][0]["value"], 15)

