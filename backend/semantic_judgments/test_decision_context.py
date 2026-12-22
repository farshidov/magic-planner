import uuid

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from accounts.models import Profile
from graph.models import Memory, Preference, Workspace

from .models import DecisionAttempt, DecisionSignal
from .registry import (
    DecisionSpec,
    build_decision_context,
    run_decision_attempt,
    upsert_decision_signal,
)


class DecisionContextTests(TestCase):
    def test_unqualified_inferred_memories_do_not_enter_context(self):
        for confidence in (None, 0.3, 0.99):
            Memory.objects.create(workspace=self.workspace, content=f"unsupported-{confidence}", status="active", memory_class="inferred", confidence=confidence)
        Memory.objects.create(workspace=self.workspace, content="user-confirmed", status="active", memory_class="inferred", source="confirmed_draft")
        context = build_decision_context(workspace=self.workspace, user=self.user, decision_key="task.parent")
        contents = [row["memory"]["content"] for row in context.inferences if "memory" in row]
        self.assertEqual(contents, ["user-confirmed"])

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="registry@example.test", email="registry@example.test"
        )
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)

    def test_context_retrieves_preferences_memories_and_active_signals(self):
        Preference.objects.create(workspace=self.workspace, key="realtime_thinking", value="high")
        Memory.objects.create(
            workspace=self.workspace,
            content="صبح‌ها تمرکز بیشتری دارم",
            status=Memory.STATUS_ACTIVE,
            memory_class=Memory.CLASS_INFERRED,
        )
        subject_id = uuid.uuid4()
        signal = upsert_decision_signal(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            value={"parent_id": "initiative-1"},
            source=DecisionSignal.SOURCE_INFERRED,
            status=DecisionSignal.STATUS_ACTIVE,
            confidence=0.88,
            scope_key=str(subject_id),
        )
        DecisionSignal.objects.filter(workspace=self.workspace).update(observations=3)
        for unused in range(3):
            DecisionAttempt.objects.create(
                workspace=self.workspace, requested_by=self.user, decision_key="task.parent",
                subject_id=subject_id, candidate=signal.value, user_action="accept", jev_model="jev-1.14.0",
                gate={"accepted": True, "inference_signal": {"id": str(signal.pk), "value_hash": signal.value_hash, "qualified": True, "confidence": 0.88}},
            )
        context = build_decision_context(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            observed={"title": "گزارش فروش"},
            explicit={"due_on": "2026-11-15"},
            options={"initiative-1": "فروش"},
            subject_id=str(subject_id),
        )
        self.assertEqual(context.preferences["realtime_thinking"], "high")
        self.assertEqual(context.explicit["due_on"], "2026-11-15")
        self.assertEqual(context.inferences[0]["value"], {"parent_id": "initiative-1"})
        self.assertEqual(len(context.context_hash), 64)

    def test_run_attempt_persists_gate_and_never_writes_graph(self):
        context = build_decision_context(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            options={"initiative-1": "فروش", "none": "هیچ‌کدام"},
        )
        result = run_decision_attempt(
            context=context,
            workspace=self.workspace,
            user=self.user,
            spec=DecisionSpec(key="task.parent", risk="persistent"),
            candidate={"parent_id": "initiative-1"},
            jev_answers={
                "choice": {
                    "type": "choice",
                    "choice": "initiative-1",
                    "confidence": 0.95,
                    "probabilities": {"initiative-1": 0.95, "none": 0.05},
                }
            },
            answer_key="choice",
            llm_model="gpt-6-luna",
        )
        self.assertEqual(result["gate"].mode, "show_draft")
        self.assertEqual(DecisionAttempt.objects.count(), 1)
        self.assertEqual(DecisionAttempt.objects.get().status, DecisionAttempt.STATUS_ACCEPTED)

    def test_candidate_cannot_invent_an_option_id(self):
        context = build_decision_context(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            options={"initiative-1": "فروش"},
        )
        with self.assertRaises(ValueError):
            run_decision_attempt(
                context=context,
                workspace=self.workspace,
                user=self.user,
                spec=DecisionSpec(key="task.parent"),
                candidate={"parent_id": "invented"},
                jev_answers={"choice": {"type": "choice", "confidence": 0.9}},
                answer_key="choice",
            )

    def test_signal_observation_calibrates_without_duplicate_rows(self):
        first = upsert_decision_signal(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            value={"parent_id": "initiative-1"},
            source=DecisionSignal.SOURCE_INFERRED,
            status=DecisionSignal.STATUS_ACTIVE,
            confidence=0.7,
        )
        second = upsert_decision_signal(
            workspace=self.workspace,
            user=self.user,
            decision_key="task.parent",
            value={"parent_id": "initiative-1"},
            source=DecisionSignal.SOURCE_INFERRED,
            status=DecisionSignal.STATUS_ACTIVE,
            confidence=0.9,
        )
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(second.observations, 2)
        self.assertEqual(second.confidence, 0.9)
