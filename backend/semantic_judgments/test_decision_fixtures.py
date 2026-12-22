import json
from pathlib import Path
from unittest.mock import Mock

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase

from graph.models import Workspace
from .pipeline import run_pipeline
from .registry import DecisionSpec, build_decision_context


class FixturePipelineTests(TestCase):
    def test_conflicts_and_invented_ids_never_reach_evaluator(self):
        user = get_user_model().objects.create_user(username='fixture-pipeline')
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        fixtures = json.loads(Path(__file__).with_name('fixtures_families.json').read_text())['boundaries']
        for fixture in fixtures:
            if fixture['family'] not in {'explicit_date_conflict', 'invented_id', 'incomplete_candidate'}:
                continue
            for language in ('fa', 'en'):
                with self.subTest(family=fixture['family'], language=language):
                    scenario = fixture['contexts'][language]
                    context = build_decision_context(
                        workspace=workspace, user=user, decision_key='task.parent',
                        observed={'request': scenario['request']}, explicit=scenario.get('explicit', {}),
                        options=scenario.get('options', {}),
                    )
                    evaluator = Mock()
                    def validate(candidate):
                        if fixture['family'] == 'incomplete_candidate' and not candidate.get('parent_id'):
                            raise ValueError('parent_required')
                        return candidate

                    result = run_pipeline(
                        context=context, workspace=workspace, user=user,
                        specs={'choice': DecisionSpec('task.parent')},
                        candidate_factory=lambda **kwargs: scenario['candidate'],
                        questions_factory=lambda candidate: {'choice': {}},
                        validator=validate, evaluator=evaluator,
                    )
                    self.assertEqual(result.mode, 'hold')
                    self.assertEqual(result.candidate, {})
                    self.assertEqual(len(result.attempts), 3)
                    evaluator.assert_not_called()
