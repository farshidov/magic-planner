from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings

from graph.realtime import build_session_config


class InterviewLiveConfigTests(SimpleTestCase):
    @override_settings(OPENAI_REALTIME_MODEL='gpt-live-1')
    def test_voice_only_sees_server_approved_question_and_no_general_context(self):
        with patch('graph.realtime.build_instructions') as generic:
            result = build_session_config(voice='marin', thinking='high', chip='create',
                session={'interview': {'instructions': 'Only ask: برنامه‌ات چیست؟'}, 'memories': ['not permitted'], 'peek': ['not permitted']})
        generic.assert_not_called()
        self.assertEqual(result['instructions'], 'Only ask: برنامه‌ات چیست؟')
        self.assertEqual(result['delegation'], {'type': 'client'})
        self.assertNotIn('reasoning', result)
        self.assertNotIn('tools', result)

