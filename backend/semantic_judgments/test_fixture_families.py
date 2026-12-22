import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from graph.services import classify_capture
from .catalog import CATALOG
from .pipeline import validate_explicit_fields
from .registry import DecisionSpec, gate_answer, resolve_precedence, validate_candidate_ids


def load(name):
    return json.loads(Path(__file__).with_name(name).read_text())


class FamilyFixtureTests(SimpleTestCase):
    def test_catalog_cases_reference_bilingual_domain_context_and_authority(self):
        cases = load('fixtures_decisions.json')['cases']
        families = load('fixtures_families.json')['families']
        catalog = {entry['key']: entry for entry in CATALOG}
        self.assertEqual({case['key'] for case in cases}, set(catalog))
        self.assertEqual(len(cases), len(catalog))
        for case in cases:
            with self.subTest(key=case['key']):
                family = families[case['family']]
                self.assertEqual(case['authority'], catalog[case['key']]['authority'])
                self.assertEqual(case['requires_confirmation'], catalog[case['key']]['requires_confirmation'])
                for language in ('fa', 'en'):
                    self.assertTrue(family['context'][language]['request'])
                    self.assertTrue(family['context'][language]['state'])
                    self.assertTrue(family['context'][language]['candidate'])
                    self.assertTrue(family['context'][language]['options'])
                self.assertTrue(case['expected'])

    def test_bilingual_boundary_fixtures_exercise_code(self):
        for case in load('fixtures_families.json')['boundaries']:
            for language in ('fa', 'en'):
                with self.subTest(family=case['family'], language=language):
                    context = case['contexts'][language]
                    self.assertTrue(context['request'])
                    if case['family'] == 'parent_no_match':
                        result = gate_answer(DecisionSpec(key='parent', primitive='choice'), context['answer']).mode
                    elif case['family'] == 'incomplete_candidate':
                        result = gate_answer(DecisionSpec(key='parent', primitive='choice'), context['answer'], attempt=3).mode
                    elif case['family'] == 'explicit_date_conflict':
                        from types import SimpleNamespace
                        with self.assertRaisesRegex(ValueError, 'explicit_value_conflict:due_on'):
                            validate_explicit_fields(SimpleNamespace(explicit=context['explicit']), context['candidate'])
                        result = 'reject_conflict'
                    elif case['family'] == 'contradictory_preference':
                        result = resolve_precedence(explicit_value=context['explicit'], preference_value=context['preference'], inference_value=context['inference'])
                    else:
                        with self.assertRaises(ValueError):
                            validate_candidate_ids(context['candidate'], options=context['options'])
                        result = 'reject_invented_id'
                    self.assertEqual(result, case['expected'])

    def test_persian_capture_text_date_wins_over_calendar_pin(self):
        with patch('graph.services.local_today', return_value=date(2026, 11, 14)):
            self.assertEqual(classify_capture('فردا به علی زنگ بزن', due_on='2026-11-20')['due_on'], '2026-11-15')
