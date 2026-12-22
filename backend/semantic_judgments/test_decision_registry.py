from types import SimpleNamespace

from django.test import SimpleTestCase


class DecisionRegistryTests(SimpleTestCase):
    def test_choice_gate_accepts_high_confidence_candidate_without_authorizing_write(self):
        from semantic_judgments.registry import DecisionSpec, gate_answer

        result = gate_answer(
            DecisionSpec(key="parent", risk="persistent", primitive="choice"),
            {"type": "choice", "choice": "initiative_1", "confidence": 0.93, "probabilities": {"initiative_1": 0.93, "none": 0.07}},
        )
        self.assertEqual(result.mode, "show_draft")
        self.assertTrue(result.accepted)
        self.assertTrue(result.requires_confirm)

    def test_low_confidence_retries_then_holds_after_three_attempts(self):
        from semantic_judgments.registry import DecisionSpec, gate_answer

        spec = DecisionSpec(key="parent", risk="persistent", primitive="choice")
        answer = {"type": "choice", "choice": "none", "confidence": 0.31, "probabilities": {"initiative_1": 0.35, "none": 0.65}}
        self.assertEqual(gate_answer(spec, answer, attempt=1).mode, "rewrite")
        self.assertEqual(gate_answer(spec, answer, attempt=2).mode, "rewrite")
        final = gate_answer(spec, answer, attempt=3)
        self.assertEqual(final.mode, "hold")
        self.assertTrue(final.requires_user_question)

    def test_explicit_user_fact_blocks_model_override(self):
        from semantic_judgments.registry import DecisionSpec, resolve_precedence

        resolved = resolve_precedence(
            explicit_value="2026-11-15",
            preference_value="2026-11-16",
            model_value="2026-11-17",
            code_default="2026-11-14",
        )
        self.assertEqual(resolved, "2026-11-15")


class DecisionTraceModelTests(SimpleTestCase):
    def test_signal_sources_are_bounded(self):
        from semantic_judgments.models import DecisionSignal

        self.assertEqual(
            {value for value, _label in DecisionSignal.SOURCE_CHOICES},
            {"explicit", "observed", "inferred"},
        )
        self.assertEqual(
            {value for value, _label in DecisionSignal.STATUS_CHOICES},
            {"proposed", "active", "archived"},
        )
