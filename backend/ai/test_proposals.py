import json
from unittest.mock import patch

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from datetime import timedelta

from graph.models import Draft, Preference, WorkItem, Workspace
from semantic_judgments.models import DecisionAttempt


@override_settings(DECISION_REGISTRY_ENABLED=True, DECISION_REGISTRY_JEV_ENABLED=False)
class ProposalRuntimeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="proposal-runtime")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)

    def test_preferences_reach_llm_and_trace_links_to_draft(self):
        from ai.proposals import link_draft_decisions, propose_json

        Preference.objects.create(workspace=self.workspace, key="task_size", value="small")
        calls = []

        def llm(**kwargs):
            calls.append(kwargs)
            return json.dumps({"title": "گزارش فروش"})

        result = propose_json(
            workspace=self.workspace, decision_key="coach_high_level", observed={"title": "گزارش"},
            messages=[{"role": "user", "content": "Return JSON"}], validator=lambda row: row, llm=llm,
        )
        self.assertIn("task_size", calls[0]["messages"][-1]["content"])
        self.assertIn("small", calls[0]["messages"][-1]["content"])
        draft = Draft.objects.create(workspace=self.workspace, kind=Draft.KIND_COACH, payload=result, expires_at=timezone.now() + timedelta(minutes=30))
        link_draft_decisions(draft)
        draft.refresh_from_db()
        self.assertNotIn("_decision_run_id", draft.payload)
        self.assertEqual(draft.validation["decision"]["attempt_count"], 1)
        self.assertEqual(DecisionAttempt.objects.get().draft_id, draft.pk)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace).count(), 0)

    @override_settings(DECISION_REGISTRY_JEV_ENABLED=True, DECISION_REGISTRY_SHADOW=False)
    def test_low_judgment_stops_after_three_and_preserves_hold(self):
        from ai.proposals import propose_json

        answers = {"supported": {"type": "noul", "noul": 0.1}}
        with patch("semantic_judgments.pipeline.evaluate_candidate", return_value=(answers, "jev-1.14.0")), patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            result = propose_json(
                workspace=self.workspace, decision_key="coach_high_level", observed={},
                messages=[{"role": "user", "content": "Return JSON"}], validator=lambda row: row,
                llm=lambda **kwargs: '{"title": "کار"}',
            )
        self.assertEqual(result["_decision_summary"]["mode"], "hold")
        self.assertEqual(result["_decision_summary"]["attempt_count"], 3)
        self.assertTrue(result["_decision_summary"]["clarification_question"])
        self.assertEqual(DecisionAttempt.objects.count(), 3)

    def test_domain_invalid_response_is_retained_as_hold_not_authorized(self):
        from ai.proposals import propose_json

        def validator(row):
            raise ValueError("invalid_domain")

        with patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            result = propose_json(
                workspace=self.workspace, decision_key="coach_high_level", observed={},
                messages=[], validator=validator, llm=lambda **kwargs: '{"title": "کار"}',
            )
        self.assertEqual(result["_decision_summary"]["mode"], "hold")
        self.assertEqual(result["_decision_summary"]["attempt_count"], 3)

    @override_settings(DECISION_REGISTRY_ENABLED=False, DECISION_REGISTRY_JEV_ENABLED=True)
    def test_disabled_registry_makes_no_decision_records_or_jev_calls(self):
        from ai.proposals import propose_json
        from semantic_judgments.models import DecisionSignal

        with patch("semantic_judgments.pipeline.evaluate_candidate") as evaluate:
            result = propose_json(workspace=self.workspace, decision_key="coach_high_level", observed={}, messages=[], validator=lambda row: row, llm=lambda **kwargs: '{"title":"کار"}')
        evaluate.assert_not_called()
        self.assertEqual(result["title"], "کار")
        self.assertFalse(DecisionAttempt.objects.exists())
        self.assertFalse(DecisionSignal.objects.exists())

    @override_settings(DECISION_REGISTRY_JEV_ENABLED=True, DECISION_REGISTRY_SHADOW=True)
    def test_shadow_evidence_identifies_the_initial_candidate_attempt(self):
        from ai.proposals import propose_json

        with patch("semantic_judgments.pipeline.evaluate_candidate", side_effect=[({"supported": {"type": "noul", "noul": 0.1}}, "jev-1.14.0"), ({"supported": {"type": "noul", "noul": 0.99}}, "jev-1.14.0")]), patch("jobs.services.reserve_ai_attempt", return_value=(True, "")):
            values = iter(['{"title":"اول"}', '{"title":"دوم"}'])
            result = propose_json(workspace=self.workspace, decision_key="coach_high_level", observed={}, messages=[], validator=lambda row: row, llm=lambda **kwargs: next(values))
        summary = result["_decision_summary"]
        self.assertEqual(result["title"], "اول")
        self.assertEqual(summary["selected_attempt"], 1)
        self.assertEqual(summary["latest_attempt"], 2)
        self.assertEqual(summary["judgments"]["supported"]["noul"], 0.1)
        self.assertEqual(summary["attempts"][1]["judgments"]["supported"]["noul"], 0.99)
