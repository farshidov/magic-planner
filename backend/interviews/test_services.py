import json
from datetime import timedelta
from unittest.mock import patch
from types import SimpleNamespace

from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from graph.models import Memory, WorkItem, Workspace
from interviews.models import InterviewSession, InterviewTurn
from interviews.services import (
    InterviewError,
    confirm_summary,
    interview_context,
    select_sources,
    start_interview,
    submit_interview_answer,
)
from jobs.models import ProposalJob
from personal_context.models import ContextFact, PersonalContext, PersonalProfile, TaskPattern
from semantic_judgments.models import DecisionAttempt


@override_settings(PERSONAL_INTERVIEW_ENABLED=True)
class InterviewServiceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="interview-user")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)

    def test_start_begins_with_source_selection_before_opening_question(self):
        session, created = start_interview(self.user, "setup")

        self.assertTrue(created)
        self.assertEqual(session.state, InterviewSession.STATE_SOURCE_SELECTION)
        self.assertEqual(session.selected_source_ids, [])
        self.assertIsNone(session.current_question)
        self.assertEqual(session.question_count, 0)
        self.assertEqual(session.base_profile_revision, PersonalProfile.objects.get(workspace=self.workspace).revision)

    def test_source_filter_omits_unselected_context_memory_and_work_items(self):
        context = PersonalContext.objects.create(workspace=self.workspace, kind=PersonalContext.KIND_ROLE, label="شرکت الف")
        ContextFact.objects.create(workspace=self.workspace, subject_id=str(context.pk), field_key="goal", typed_value={"text": "محرمانه"}, source_kind=ContextFact.SOURCE_EXPLICIT, source_ref="manual-context-edit", status=ContextFact.STATUS_CONFIRMED)
        Memory.objects.create(workspace=self.workspace, memory_class=Memory.CLASS_STATED, status=Memory.STATUS_ACTIVE, content="ترجیح خصوصی")
        WorkItem.objects.create(workspace=self.workspace, title="کار خصوصی", okr_level=WorkItem.OKR_TASK)
        session, _ = start_interview(self.user)

        result = interview_context(session)

        self.assertEqual(result["contexts"], [])
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["memories"], [])
        self.assertEqual(result["work_items"], [])
        session = select_sources(session, source_ids=["confirmed_contexts"], expected_revision=session.revision)
        result = interview_context(session)
        self.assertEqual([row["id"] for row in result["contexts"]], [str(context.pk)])
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(result["memories"], [])
        self.assertEqual(result["work_items"], [])

    def test_answer_job_contains_only_identifiers_and_duplicate_event_is_idempotent(self):
        session, _ = start_interview(self.user)
        session = select_sources(session, source_ids=[], expected_revision=session.revision)
        answer = {"client_event_id": "evt-1", "question_id": "opening", "answer_text": "دو شغل دارم", "selected_options": []}

        result = submit_interview_answer(session, **answer)
        job = ProposalJob.objects.get(pk=result["job_id"])

        self.assertEqual(job.kind, ProposalJob.KIND_PERSONAL_INTERVIEW)
        self.assertEqual(job.input_data, {"session_id": str(session.pk), "turn_id": result["turn_id"]})
        self.assertNotIn("دو شغل", json.dumps(job.input_data))
        self.assertEqual(submit_interview_answer(session, **answer), result)
        self.assertEqual(InterviewTurn.objects.count(), 1)
        self.assertEqual(ProposalJob.objects.filter(kind=ProposalJob.KIND_PERSONAL_INTERVIEW).count(), 1)

    def test_reusing_event_key_with_changed_answer_is_rejected(self):
        session, _ = start_interview(self.user)
        session = select_sources(session, source_ids=[], expected_revision=session.revision)
        submit_interview_answer(session, client_event_id="evt-2", question_id="opening", answer_text="اول", selected_options=[])

        with self.assertRaises(InterviewError) as error:
            submit_interview_answer(session, client_event_id="evt-2", question_id="opening", answer_text="دوم", selected_options=[])
        self.assertEqual(error.exception.code, "idempotency_conflict")

    def test_confirm_creates_only_explicitly_accepted_context_cards(self):
        session, _ = start_interview(self.user)
        session.state = InterviewSession.STATE_SUMMARY_REVIEW
        session.checkpoint = {"facts": [
            {"card_id": "accepted", "kind": "context", "subject_id": None, "field_key": "context",
             "title": "پروژه شخصی", "source_refs": ["turn:1"], "source_kind": "explicit",
             "value": {"kind": "project", "label": "اپلیکیشن شخصی", "definition": "ساخت اپلیکیشن", "included_examples": [], "excluded_examples": [], "planning_mode": "daily", "scope_mode": "managed", "weekly_capacity_minutes": 300}},
            {"card_id": "rejected", "kind": "context", "subject_id": None, "field_key": "context",
             "title": "حدس", "source_refs": ["turn:1"], "source_kind": "inferred", "value": {"kind": "project", "label": "حدس", "definition": "", "included_examples": [], "excluded_examples": [], "planning_mode": "daily", "scope_mode": "managed", "weekly_capacity_minutes": None}},
        ]}
        session.revision += 1
        session.save()

        updated = confirm_summary(session, expected_revision=session.revision, edits={
            "accepted": {"accepted": True}, "rejected": {"accepted": False},
        })

        self.assertEqual(updated.state, InterviewSession.STATE_CONFIRMED)
        self.assertEqual(list(PersonalContext.objects.filter(workspace=self.workspace).values_list("label", flat=True)), ["اپلیکیشن شخصی"])
        self.assertEqual(PersonalProfile.objects.get(workspace=self.workspace).revision, 2)
        self.workspace.refresh_from_db()
        self.assertEqual(self.workspace.personal_automation_mode, Workspace.PERSONAL_AUTOMATION_SHADOW)
        self.assertEqual(self.workspace.personal_automation_policy_version, "personal_automation_v1")

    def test_context_retrieval_hides_busy_only_details_and_excludes_its_facts_and_patterns(self):
        managed = PersonalContext.objects.create(workspace=self.workspace, kind=PersonalContext.KIND_ROLE, label="مدیریت‌شده")
        busy = PersonalContext.objects.create(
            workspace=self.workspace, kind=PersonalContext.KIND_ROLE, label="کار بیرونی",
            aliases=["محرمانه"], definition="جزئیات محرمانه", included_examples=["مشتری"],
            excluded_examples=["رمز"], planning_mode=PersonalContext.PLANNING_DAILY,
            scope_mode=PersonalContext.SCOPE_BUSY_ONLY,
        )
        ContextFact.objects.create(workspace=self.workspace, subject_id=str(managed.pk), field_key="goal", typed_value={"text": "مجاز"}, source_kind=ContextFact.SOURCE_EXPLICIT, source_ref="manual-context-edit", status=ContextFact.STATUS_CONFIRMED)
        ContextFact.objects.create(workspace=self.workspace, subject_id=str(busy.pk), field_key="secret", typed_value={"text": "محرمانه"}, source_kind=ContextFact.SOURCE_EXPLICIT, source_ref="manual-context-edit", status=ContextFact.STATUS_CONFIRMED)
        TaskPattern.objects.create(workspace=self.workspace, context=managed, title="الگو", status=TaskPattern.STATUS_CONFIRMED)
        TaskPattern.objects.create(workspace=self.workspace, context=busy, title="الگوی محرمانه", status=TaskPattern.STATUS_CONFIRMED)
        session, _ = start_interview(self.user)
        session = select_sources(session, source_ids=["confirmed_contexts"], expected_revision=session.revision)

        result = interview_context(session)
        busy_payload = next(row for row in result["contexts"] if row["id"] == str(busy.pk))
        self.assertEqual(set(busy_payload), {"id", "kind", "label", "scope_mode", "revision", "evidence_ref"})
        self.assertNotIn(str(busy.pk), {row["subject_id"] for row in result["facts"]})
        self.assertEqual([row["title"] for row in result["patterns"]], ["الگو"])

    def test_busy_window_requires_iso_times_and_order(self):
        from interviews.services import _apply_card

        session, _ = start_interview(self.user)
        for start, end in (("9:00", "10:00"), ("10:00", "09:00"), ("bad", "10:00")):
            with self.assertRaises(InterviewError):
                _apply_card(self.workspace, session, {"kind": "busy_window", "value": {"weekday": 1, "start": start, "end": end}})

    def test_confirm_scrubs_busy_only_context_cards_and_drops_linked_records(self):
        from interviews.services import _apply_card

        session, _ = start_interview(self.user)
        session.state = InterviewSession.STATE_SUMMARY_REVIEW
        session.checkpoint = {"facts": []}
        session.revision += 1
        session.save()
        card = {"kind": "context", "value": {
            "kind": "role", "label": "کار خارج از برنامه", "aliases": ["محرمانه"],
            "definition": "شرح محرمانه", "included_examples": ["مشتری"], "excluded_examples": [],
            "planning_mode": "daily", "scope_mode": "busy_only", "weekly_capacity_minutes": None,
        }}
        context_id = _apply_card(self.workspace, session, card)
        context = PersonalContext.objects.get(pk=context_id)
        self.assertEqual(context.definition, "")
        self.assertEqual(context.aliases, [])
        ContextFact.objects.create(workspace=self.workspace, subject_id=context_id, field_key="secret", typed_value={"text": "x"}, source_kind=ContextFact.SOURCE_EXPLICIT, status=ContextFact.STATUS_CONFIRMED)
        TaskPattern.objects.create(workspace=self.workspace, context=context, title="secret", status=TaskPattern.STATUS_CONFIRMED)
        from interviews.services import _scrub_busy_only_records
        _scrub_busy_only_records(self.workspace)
        self.assertFalse(ContextFact.objects.filter(subject_id=context_id, status=ContextFact.STATUS_CONFIRMED).exists())
        self.assertEqual(TaskPattern.objects.get(context=context).status, TaskPattern.STATUS_ARCHIVED)

    def test_confirm_refuses_stale_profile_revision(self):
        session, _ = start_interview(self.user)
        session.state = InterviewSession.STATE_SUMMARY_REVIEW
        session.revision += 1
        session.save()
        PersonalProfile.objects.filter(workspace=self.workspace).update(revision=2)

        with self.assertRaises(InterviewError) as error:
            confirm_summary(session, expected_revision=session.revision, edits={})
        self.assertEqual(error.exception.code, "revision_conflict")

    @override_settings(DECISION_REGISTRY_ENABLED=True, DECISION_REGISTRY_JEV_ENABLED=True, TYPESAFE_API_KEY="test-key")
    def test_jev_verifies_candidate_facts_without_persisting_the_transcript(self):
        from interviews.services import judge_interview_facts

        session, _ = start_interview(self.user)
        answer = "دو شغل هم‌زمان دارم و فقط وقت آزاد را برنامه‌ریزی می‌کنم"
        candidate = {"facts": [{
            "card_id": "card-1", "kind": "fact", "subject_id": "profile", "field_key": "scope",
            "title": "دامنهٔ برنامه‌ریزی", "value": {"managed": "free_time"},
            "source_refs": ["turn:turn-1"], "source_kind": "explicit",
        }]}
        context = {"allowed_evidence": ["turn:turn-1"], "evidence": {"turn:turn-1": {"text": answer}}}
        response = SimpleNamespace(answers={
            "fact_0_supported": {"type": "noul", "noul": 0.99},
            "fact_0_gap": {"type": "score", "score": 1, "confidence": 0.99,
                            "probabilities": {"0": 0.99, "1": 0.01, "2": 0, "3": 0}},
        }, model="jev-1.14.0")
        with patch("semantic_judgments.client.evaluate_state", return_value=response) as evaluate:
            judged = judge_interview_facts(session, candidate, context, "turn-1")

        self.assertEqual(judged["facts"][0]["verification"], "supported")
        state = evaluate.call_args.kwargs["state"]
        self.assertIn(answer, json.dumps(state, ensure_ascii=False))
        attempt = DecisionAttempt.objects.get(decision_key="interview.fact_supported")
        self.assertNotIn(answer, json.dumps(attempt.state_snapshot, ensure_ascii=False))
        self.assertNotIn(answer, json.dumps(attempt.candidate, ensure_ascii=False))

    @override_settings(DECISION_REGISTRY_ENABLED=True, DECISION_REGISTRY_JEV_ENABLED=False)
    def test_jev_disabled_keeps_facts_unverified_for_user_review(self):
        from interviews.services import judge_interview_facts

        session, _ = start_interview(self.user)
        candidate = {"facts": [{"card_id": "card-1", "kind": "fact", "field_key": "scope", "value": {}}]}

        result = judge_interview_facts(session, candidate, {"allowed_evidence": [], "evidence": {}}, "turn-1")

        self.assertEqual(result["facts"][0]["verification"], "not_run")
        self.assertFalse(DecisionAttempt.objects.exists())

