import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from ai.proposals import link_draft_decisions
from graph.models import Draft, Workspace
from graph.tests import _set_test_tenant

from .learning import record_draft_outcome
from .models import DecisionAttempt, DecisionSignal
from .pipeline import run_pipeline
from .registry import DecisionSpec, build_decision_context, upsert_decision_signal


class LearningLifecycleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="learning-lifecycle")
        _set_test_tenant(self.user.pk)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.subject_id = str(uuid.uuid4())

    def context(self, subject_id=None):
        return build_decision_context(
            workspace=self.workspace, user=self.user, decision_key="task.parent",
            subject_id=self.subject_id if subject_id is None else subject_id,
            options={"a": "فروش", "b": "آموزش", "none": "هیچ‌کدام"},
        )

    def propose(self, *, jev_enabled=True, subject_id=None, shadow=False, factory=None, evaluator=None):
        result = run_pipeline(
            context=self.context(subject_id), workspace=self.workspace, user=self.user,
            specs={"parent": DecisionSpec("task.parent", risk="persistent")},
            candidate_factory=factory or (lambda **arguments: {"parent_id": "a"}),
            questions_factory=lambda candidate: {"parent": {"type": "choice"}},
            validator=lambda candidate: candidate, jev_enabled=jev_enabled, shadow=shadow,
            evaluator=evaluator or Mock(return_value=SimpleNamespace(
                model="jev-1.14.0", usage=None, answers={"parent": {
                    "type": "choice", "choice": "a", "confidence": 0.93,
                    "probabilities": {"a": 0.97, "none": 0.03},
                }},
            )),
        )
        candidate = result.initial_candidate if shadow else result.candidate
        draft = Draft.objects.create(
            workspace=self.workspace, kind="coach",
            payload={**candidate, "_decision_run_id": str(result.attempts[0].run_id),
                     "_decision_summary": result.public_summary(select_initial=shadow)},
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        return link_draft_decisions(draft)

    def test_three_distinct_confirmed_runs_activate_a_substantive_scoped_inference(self):
        first = self.propose()
        signal = DecisionSignal.objects.get(kind="inference")
        self.assertEqual(signal.value, {"parent_id": "a"})
        self.assertEqual(signal.confidence, 0.93)
        record_draft_outcome(first, action="accept", accepted=first.payload)
        record_draft_outcome(first, action="accept", accepted=first.payload)
        signal.refresh_from_db()
        self.assertEqual(signal.observations, 1)
        self.assertEqual(signal.status, "proposed")
        for expected in (2, 3):
            draft = self.propose()
            record_draft_outcome(draft, action="accept", accepted=draft.payload)
            signal.refresh_from_db()
            self.assertEqual(signal.observations, expected)
        self.assertEqual(signal.status, "active")
        self.assertEqual(self.context().inferences[0]["value"], {"parent_id": "a"})
        self.assertEqual(self.context(str(uuid.uuid4())).inferences, [])
        self.assertEqual(self.context("").inferences, [])
        self.assertFalse(DecisionSignal.objects.filter(kind="preference").exists())

    def test_reject_or_edit_archives_learned_value_and_resets_qualification(self):
        for unused in range(3):
            draft = self.propose()
            record_draft_outcome(draft, action="accept", accepted=draft.payload)
        corrected = self.propose()
        record_draft_outcome(corrected, action="edit", accepted={"parent_id": "b"})
        signal = DecisionSignal.objects.get(kind="inference")
        self.assertEqual(signal.status, "archived")
        self.assertEqual(self.context().inferences, [])
        draft = self.propose()
        record_draft_outcome(draft, action="accept", accepted=draft.payload)
        signal.refresh_from_db()
        self.assertEqual(signal.observations, 1)
        self.assertEqual(signal.status, "proposed")
        rejected = self.propose()
        record_draft_outcome(rejected, action="reject")
        signal.refresh_from_db()
        self.assertEqual(signal.status, "archived")

    def test_no_jev_and_unscoped_acceptances_never_mature_into_habits(self):
        for unused in range(3):
            draft = self.propose(jev_enabled=False)
            record_draft_outcome(draft, action="accept", accepted=draft.payload)
            unscoped = self.propose(subject_id="")
            record_draft_outcome(unscoped, action="accept", accepted=unscoped.payload)
        self.assertFalse(DecisionSignal.objects.filter(kind="inference", status="active").exists())
        self.assertEqual(self.context().inferences, [])

    def test_explicit_preference_signal_uses_its_preference_scope(self):
        upsert_decision_signal(
            workspace=self.workspace, user=self.user, decision_key="coach.preference",
            value={"realtime_voice": "marin"}, source="explicit", kind="preference",
            status="active", confidence=1, scope_key="realtime_voice",
        )
        self.assertEqual(self.context().preferences.get("realtime_voice"), "marin")

    def test_shadow_learning_uses_selected_first_candidate_not_latest_retry(self):
        evaluator = Mock(side_effect=[
            SimpleNamespace(model="jev-1.14.0", usage=None, answers={"parent": {
                "type": "choice", "choice": "a", "confidence": 0.1,
                "probabilities": {"a": 0.55, "none": 0.45},
            }}),
            SimpleNamespace(model="jev-1.14.0", usage=None, answers={"parent": {
                "type": "choice", "choice": "b", "confidence": 0.98,
                "probabilities": {"b": 0.99, "none": 0.01},
            }}),
        ])
        draft = self.propose(shadow=True, factory=Mock(side_effect=[{"parent_id": "a"}, {"parent_id": "b"}]), evaluator=evaluator)
        self.assertEqual(draft.payload, {"parent_id": "a"})
        self.assertEqual(DecisionSignal.objects.get(kind="inference").value, draft.payload)
        record_draft_outcome(draft, action="accept", accepted=draft.payload)
        self.assertFalse(DecisionSignal.objects.filter(kind="inference", status="active").exists())

    def test_validator_cannot_overwrite_an_explicit_date(self):
        context = build_decision_context(
            workspace=self.workspace, user=self.user, decision_key="capture.date",
            explicit={"due_on": "2026-11-15"},
        )
        result = run_pipeline(
            context=context, workspace=self.workspace, user=self.user,
            specs={"date": DecisionSpec("capture.date", primitive="noul")},
            candidate_factory=lambda **arguments: {"due_on": "2026-11-15"},
            questions_factory=lambda candidate: {}, jev_enabled=False,
            validator=lambda candidate: {"due_on": "2026-11-16"},
        )
        self.assertEqual(result.mode, "hold")
        self.assertEqual(result.candidate, {})

    def test_retrieval_requires_three_confirmations_still_inside_freshness_window(self):
        for unused in range(3):
            draft = self.propose()
            record_draft_outcome(draft, action="accept", accepted=draft.payload)
        oldest = DecisionAttempt.objects.order_by("created_at").first()
        DecisionAttempt.objects.filter(pk=oldest.pk).update(updated_at=timezone.now() - timedelta(days=91))
        self.assertEqual(self.context().inferences, [])

    def test_empty_and_metadata_only_candidates_are_not_learned_values(self):
        for value in ({}, {"reason": "supported", "confidence": 1, "needs_confirm": True}):
            for unused in range(3):
                draft = self.propose(factory=lambda **arguments: value)
                record_draft_outcome(draft, action="accept", accepted=draft.payload)
        self.assertFalse(DecisionSignal.objects.filter(kind="inference").exists())
