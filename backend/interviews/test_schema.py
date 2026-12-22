from django.test import SimpleTestCase


class InterviewSchemaTests(SimpleTestCase):
    def test_responses_schema_uses_supported_strict_json_schema_keywords(self):
        from interviews.schema import INTERVIEW_RESULT_SCHEMA

        def walk(value):
            if isinstance(value, dict):
                self.assertNotIn("uniqueItems", value)
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(INTERVIEW_RESULT_SCHEMA)

    def test_question_count_uses_three_question_cap_for_exception_interviews(self):
        from interviews.schema import question_limit

        self.assertEqual(question_limit("exception"), 3)
        self.assertEqual(question_limit("setup"), 10)

    def test_generated_question_rejects_module_not_selected_by_user(self):
        from interviews.schema import InterviewPayloadError, validate_generated_result

        candidate = {
            "facts": [], "module_candidates": [], "unresolved_questions": [],
            "next_question": {
                "module": "time_energy", "target_fields": ["busy_window"],
                "text": "چه زمانی در دسترس نیستی؟", "answer_mode": "single_choice_with_free_text",
                "options": [{"key": "skip", "label": "مشخص نیست"}], "allow_skip": True,
            },
        }
        with self.assertRaises(InterviewPayloadError) as error:
            validate_generated_result(candidate, selected_modules={"routines"}, allowed_evidence={"turn:1"})
        self.assertEqual(error.exception.code, "invalid_candidate")

    def test_generated_result_rejects_evidence_outside_selected_sources(self):
        from interviews.schema import InterviewPayloadError, validate_generated_result

        candidate = {
            "facts": [{"kind": "fact", "subject_id": "profile", "field_key": "goal",
                       "title": "هدف", "value_json": '{"text":"خواندن"}',
                       "source_refs": ["memory:secret"], "source_kind": "explicit"}],
            "module_candidates": [], "unresolved_questions": [], "next_question": None,
        }
        with self.assertRaises(InterviewPayloadError) as error:
            validate_generated_result(candidate, selected_modules={"roles_areas"}, allowed_evidence={"turn:1"})
        self.assertEqual(error.exception.code, "invalid_candidate")

    def test_generated_question_enforces_text_and_option_bounds(self):
        from interviews.schema import InterviewPayloadError, validate_generated_result

        candidate = {
            "facts": [], "module_candidates": [], "unresolved_questions": [],
            "next_question": {
                "module": "routines", "target_fields": ["context.definition"],
                "text": "x" * 241, "answer_mode": "single_choice_with_free_text",
                "options": [{"key": "a", "label": "اول"}], "allow_skip": True,
            },
        }
        with self.assertRaises(InterviewPayloadError):
            validate_generated_result(candidate, selected_modules={"routines"}, allowed_evidence={"turn:1"})
