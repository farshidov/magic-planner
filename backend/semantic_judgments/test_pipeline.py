import uuid
from types import SimpleNamespace
from unittest.mock import Mock

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from graph.models import Workspace
from .models import DecisionAttempt, DecisionSignal
from .registry import DecisionSpec, build_decision_context, gate_answer, upsert_decision_signal


class GateSafetyTests(TestCase):
    def test_confident_false_does_not_accept_a_candidate(self):
        result = gate_answer(DecisionSpec("parent_valid", primitive="noul"), {"type": "noul", "noul": 0.01})
        self.assertFalse(result.accepted)

    def test_confident_low_score_does_not_accept_actionability(self):
        result = gate_answer(
            DecisionSpec("actionability", primitive="score", minimum_score=2),
            {"type": "score", "score": 0.1, "confidence": 0.98, "probabilities": {"0": 0.98, "1": 0.02, "2": 0.0, "3": 0.0}},
        )
        self.assertFalse(result.accepted)

    def test_none_is_an_abstention_even_at_high_confidence(self):
        result = gate_answer(
            DecisionSpec("parent", risk="persistent"),
            {"type": "choice", "choice": "none", "confidence": 0.99, "probabilities": {"a": 0.01, "none": 0.99}},
        )
        self.assertEqual(result.mode, "ask_user")
        self.assertFalse(result.accepted)

    def test_malformed_distribution_and_nan_fail_closed(self):
        spec = DecisionSpec("parent", risk="persistent")
        for answer in (
            {"type": "choice", "choice": "a", "confidence": 0.99},
            {"type": "choice", "choice": "a", "confidence": 0.99, "probabilities": {"a": 0.1, "none": 0.9}},
            {"type": "choice", "choice": "a", "confidence": float("nan"), "probabilities": {"a": 0.99, "none": 0.01}},
        ):
            self.assertFalse(gate_answer(spec, answer).accepted)


class DecisionPipelineTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pipeline-test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.context = build_decision_context(
            workspace=self.workspace, user=self.user, decision_key="task.parent",
            observed={"title": "تماس با مشتری"}, options={"a": "فروش", "none": "هیچ‌کدام"},
            subject_id=str(uuid.uuid4()),
        )

    def run_pipeline(self, **kwargs):
        from .pipeline import run_pipeline

        return run_pipeline(
            context=self.context, workspace=self.workspace, user=self.user,
            specs={"parent": DecisionSpec("task.parent", risk="persistent")},
            candidate_factory=kwargs.pop("candidate_factory", lambda **arguments: {"parent_id": "a"}),
            questions_factory=lambda candidate: {"parent": {"type": "choice", "instructions": "کدام مسیر؟", "criteria": self.context.options}},
            validator=lambda candidate: candidate,
            **kwargs,
        )

    def test_three_failed_attempts_end_in_hold_with_typed_feedback(self):
        factory = Mock(return_value={"parent_id": "a"})
        evaluate = Mock(return_value=SimpleNamespace(
            model="jev-1.14.0", usage=None,
            answers={"parent": {"type": "choice", "choice": "a", "confidence": 0.1, "probabilities": {"a": 0.55, "none": 0.45}}},
        ))
        result = self.run_pipeline(candidate_factory=factory, evaluator=evaluate)
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(evaluate.call_count, 3)
        self.assertEqual(result.mode, "hold")
        self.assertTrue(result.question)
        self.assertEqual(len(result.attempts), 3)
        feedback = factory.call_args_list[1].kwargs["feedback"]
        self.assertEqual(set(feedback[0]), {"decision_key", "top_choice", "probabilities", "validation_error"})
        self.assertEqual([row.attempt for row in result.attempts], [1, 2, 3])
        self.assertEqual(len({row.run_id for row in result.attempts}), 1)

    def test_provider_failure_does_not_reuse_previous_candidate_as_new_evidence(self):
        factory = Mock(side_effect=[{"parent_id": "a"}, OSError("transport failed")])
        evaluate = Mock(return_value=SimpleNamespace(model="jev-1.14.0", usage=None,
            answers={"parent": {"type": "choice", "choice": "a", "confidence": 0.1, "probabilities": {"a": 0.55, "none": 0.45}}}))
        result = self.run_pipeline(candidate_factory=factory, evaluator=evaluate)
        self.assertEqual(result.candidate, {"parent_id": "a"})
        self.assertEqual(result.attempts[1].candidate, {})
        self.assertEqual(result.public_summary()["selected_attempt"], 1)
        self.assertEqual(result.public_summary()["latest_attempt"], 2)

    def test_success_does_not_create_domain_items_or_activate_preferences(self):
        evaluate = Mock(return_value=SimpleNamespace(
            model="jev-1.14.0", usage=None,
            answers={"parent": {"type": "choice", "choice": "a", "confidence": 0.93, "probabilities": {"a": 0.97, "none": 0.03}}},
        ))
        result = self.run_pipeline(evaluator=evaluate)
        self.assertEqual(result.mode, "show_draft")
        self.assertEqual(len(result.attempts), 1)
        self.assertEqual(self.workspace.items.count(), 0)
        self.assertFalse(DecisionSignal.objects.filter(status="active").exists())

    def test_invented_ids_with_an_empty_option_set_are_rejected_before_jev(self):
        from .registry import validate_candidate_ids

        with self.assertRaises(ValueError):
            validate_candidate_ids({"parent_id": str(uuid.uuid4())}, options={})

    def test_inference_cannot_archive_an_explicit_preference(self):
        explicit = upsert_decision_signal(
            workspace=self.workspace, user=self.user, decision_key="schedule.window",
            value={"window": "morning"}, source="explicit", status="active", kind="preference",
        )
        inferred = upsert_decision_signal(
            workspace=self.workspace, user=self.user, decision_key="schedule.window",
            value={"window": "evening"}, source="inferred", status="active", kind="preference",
        )
        explicit.refresh_from_db()
        self.assertEqual(explicit.status, "active")
        self.assertEqual(inferred.status, "proposed")

    def test_user_corrections_are_subject_scoped_not_global_preferences(self):
        from .learning import record_draft_outcome
        from datetime import timedelta
        from django.utils import timezone
        from graph.models import Draft

        draft = Draft.objects.create(
            workspace=self.workspace, kind="coach", payload={"title": "کار"},
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        record_draft_outcome(draft, action="edit", accepted={"title": "کار اصلاح‌شده"})
        record_draft_outcome(draft, action="edit", accepted={"title": "کار اصلاح‌شده"})
        signal = DecisionSignal.objects.get()
        self.assertEqual(signal.kind, "outcome")
        self.assertEqual(signal.scope_key, str(draft.pk))
        self.assertEqual(signal.observations, 1)

    def test_explicit_none_blocks_an_inferred_parent(self):
        from .registry import resolve_context_value

        context = build_decision_context(
            workspace=self.workspace, user=self.user, decision_key="task.parent", explicit={"parent_id": None},
        )
        self.assertIsNone(resolve_context_value(context, "parent_id", model_value="a"))
