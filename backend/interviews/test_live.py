import json

from workgraph.testing import bind_fixture_owner
from rest_framework_simplejwt.tokens import AccessToken
from workgraph.testing import FixtureAPIClient
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Profile
from graph.models import WorkItem, Workspace
from interviews.live import execute_tool, interview_live_context, set_consent, start_live_interview
from interviews.models import InterviewSession
from interviews.playbook import CATEGORIES, delegation_tools
from interviews.services import InterviewError, confirm_summary
from personal_context.models import ContextFact, PersonalContext


def fact(**overrides):
    row = {
        "category": "roles_areas", "kind": "context", "field_key": "context", "title": "درس",
        "value_json": json.dumps({"kind": "area", "label": "درس", "definition": "ارشد کامپیوتر", "scope_mode": "managed"}, ensure_ascii=False),
        "source_kind": "explicit", "evidence": "ارشد کامپیوتر می‌خوانم",
    }
    row.update(overrides)
    return row


@override_settings(PERSONAL_INTERVIEW_ENABLED=True)
class LiveInterviewToolTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="voice-first", email="voice-first@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        self.session, _ = start_live_interview(self.user)

    def call(self, name, arguments, call_id):
        return execute_tool(self.session, name=name, arguments=arguments, call_id=call_id)

    def test_live_start_skips_source_and_module_screens_with_data_consent_on(self):
        self.assertEqual(self.session.state, InterviewSession.STATE_INTERVIEWING)
        self.assertEqual(self.session.checkpoint["mode"], "live")
        self.assertTrue(self.session.selected_source_ids)
        self.assertEqual(self.session.selected_modules, list(CATEGORIES))

    def test_live_context_uses_responses_delegation_with_tools(self):
        context = interview_live_context(self.workspace, self.session.pk)
        delegation = context["delegation"]
        self.assertEqual(delegation["type"], "responses")
        names = {tool["name"] for tool in delegation["responses"]["tools"]}
        self.assertEqual(names, {"resolve_datetime", "read_context", "show_choices", "note_facts", "forget_fact", "propose_setup", "finish"})
        self.assertFalse(delegation["responses"]["parallel_tool_calls"])
        self.assertIn("read_context once", delegation["responses"]["instructions"])
        self.assertEqual(context["input"][0]["role"], "developer")

    def test_tool_schemas_are_strict_and_complete(self):
        def check(schema):
            if schema.get("type") == "object":
                self.assertFalse(schema.get("additionalProperties", True))
                self.assertEqual(set(schema["required"]), set(schema["properties"]))
                for child in schema["properties"].values():
                    check(child)
            if schema.get("type") == "array":
                check(schema["items"])
        for tool in delegation_tools() + delegation_tools("assistant"):
            self.assertTrue(tool["strict"])
            check(tool["parameters"])

    def test_read_context_honours_consent(self):
        WorkItem.objects.create(workspace=self.workspace, title="گزارش هفتگی", okr_level=WorkItem.OKR_TASK)
        allowed = self.call("read_context", {"scope": "work"}, "c1")
        self.assertIn("گزارش هفتگی", [row["title"] for row in allowed["open_work"]])
        self.session = set_consent(self.session, use_existing_data=False)
        denied = self.call("read_context", {"scope": "all"}, "c2")
        self.assertFalse(denied["allowed"])
        self.assertNotIn("open_work", denied)
        self.assertIn("did NOT allow", interview_live_context(self.workspace, self.session.pk)["delegation"]["responses"]["instructions"])

    def test_show_choices_sets_carousel_question_and_counts_budget(self):
        result = self.call("show_choices", {"category": "time_energy", "prompt": "بهترین ساعت تمرکزت؟", "mode": "single", "options": ["صبح زود", "شب", "شب"]}, "c3")
        self.assertTrue(result["shown"])
        self.session.refresh_from_db()
        question = self.session.current_question
        self.assertEqual([o["label"] for o in question["options"]], ["صبح زود", "شب"])
        self.assertEqual(question["answer_mode"], "single_choice_with_free_text")
        self.assertEqual(self.session.question_count, 1)

    def test_note_facts_merges_normalizes_and_is_idempotent_per_call(self):
        first = self.call("note_facts", {"facts": [fact()], "covered_categories": ["roles_areas"]}, "c4")
        again = self.call("note_facts", {"facts": [fact(title="ignored")]}, "c4")
        self.assertEqual(first, again)
        self.session.refresh_from_db()
        cards = self.session.checkpoint["facts"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["value"]["scope_mode"], "managed")
        self.assertEqual(cards[0]["value"]["included_examples"], [])
        self.assertEqual(self.session.checkpoint["covered"], ["roles_areas"])
        self.call("note_facts", {"facts": [fact(value_json=json.dumps({"label": "درس", "definition": "تغییر کرد"}, ensure_ascii=False))]}, "c5")
        self.session.refresh_from_db()
        self.assertEqual(len(self.session.checkpoint["facts"]), 1)
        self.assertEqual(self.session.checkpoint["facts"][0]["value"]["definition"], "تغییر کرد")

    def test_invalid_arguments_are_rejected(self):
        for name, args in [
            ("note_facts", {"facts": [fact(category="invented")]}),
            ("note_facts", {"facts": [fact(kind="busy_window", value_json='{"weekday": 9, "start": "09:00", "end": "08:00"}')]}),
            ("show_choices", {"category": "routines", "prompt": "x", "mode": "single", "options": ["فقط یکی"]}),
            ("propose_setup", {"goals": [{"title": "هدف", "start_on": "1405-13-40", "end_on": None, "key_results": [], "initiatives": []}], "routines": []}),
        ]:
            with self.subTest(name=name), self.assertRaises(InterviewError):
                self.call(name, args, f"bad-{name}-{len(str(args))}")

    def test_initiatives_without_a_key_result_are_not_drafted(self):
        result = self.call("propose_setup", {"goals": [{"title": "سلامت", "start_on": None, "end_on": None, "key_results": [],
                                                        "initiatives": [{"title": "باشگاه", "priority": "high", "due_on": None}]}], "routines": []}, "c6")
        self.assertEqual(result["error"], "initiatives_need_key_result")

    def test_finish_then_confirm_applies_profile_goal_tree_routine_and_preferences(self):
        self.call("note_facts", {"facts": [
            fact(),
            fact(category="time_energy", kind="busy_window", field_key="busy", title="کلاس شنبه", value_json='{"weekday": 1, "start": "08:00", "end": "12:00"}'),
            fact(category="time_energy", kind="preference", field_key="quiet_hours", title="ساعت سکوت", value_json='{"start": "23:00", "end": "07:00"}'),
            fact(category="planning_style", kind="preference", field_key="planning_mode", title="هدف‌محور", value_json='"goal_driven"'),
        ]}, "c7")
        self.call("propose_setup", {
            "goals": [{"title": "تمام کردن پایان‌نامه", "start_on": "2026-12-01", "end_on": "2027-02-28",
                       "key_results": [{"title": "فصل‌های نوشته‌شده", "target": 5, "unit": "فصل"}],
                       "initiatives": [{"title": "نوشتن فصل دوم", "priority": "high", "due_on": "2027-01-10"}]}],
            "routines": [{"title": "مرور هفتگی", "recurrence": "weekly", "remind_time": "20:00"}],
        }, "c8")
        finished = self.call("finish", {"reason": "covered"}, "c9")
        self.assertTrue(finished["finished"])
        self.session.refresh_from_db()
        self.assertEqual(self.session.state, InterviewSession.STATE_SUMMARY_REVIEW)
        self.assertEqual(WorkItem.objects.filter(workspace=self.workspace).count(), 0)  # nothing written before confirm

        cards = self.session.checkpoint["summary"]["cards"]
        edits = {card["card_id"]: {"accepted": True} for card in cards}
        confirm_summary(self.session, expected_revision=self.session.revision, edits=edits)

        goal = WorkItem.objects.get(workspace=self.workspace, okr_level="objective")
        kr = WorkItem.objects.get(workspace=self.workspace, okr_level="key_result")
        initiative = WorkItem.objects.get(workspace=self.workspace, okr_level="initiative")
        routine = WorkItem.objects.get(workspace=self.workspace, okr_level="task")
        self.assertEqual((kr.parent_id, initiative.parent_id), (goal.pk, kr.pk))
        self.assertEqual(kr.metric_target, 5)
        self.assertIn(kr.metric_current, (None, 0))  # never taken from the model; KR create defaults فعلی=0
        self.assertEqual((routine.recurrence, routine.remind_time.strftime("%H:%M")), ("weekly", "20:00"))
        self.assertTrue(PersonalContext.objects.filter(workspace=self.workspace, label="درس").exists())
        profile = Profile.objects.get(user=self.user)
        self.assertEqual(profile.quiet_start.strftime("%H:%M"), "23:00")
        self.assertTrue(ContextFact.objects.filter(workspace=self.workspace, field_key="planning_mode").exists())

    def test_multiple_results_require_an_explicit_parent_and_apply_the_selected_one(self):
        initiative = {"title": "معرفی به دوستان", "priority": "high"}
        goal = {"title": "رونق فروشگاه", "initiatives": [initiative], "key_results": [
            {"title": "فروش", "target": 500, "unit": "نسخه"},
            {"title": "مشتری جدید", "target": 80, "unit": "مشتری"},
        ]}
        for index, invalid in enumerate([None, 0, 3, True]):
            initiative["key_result_index"] = invalid
            result = self.call("propose_setup", {"goals": [goal]}, f"bad-{index}")
            self.assertEqual(result["error"], "ambiguous_key_result")
        initiative["key_result_index"] = 2
        goal["key_results"][1]["unit"] = ""
        self.assertEqual(self.call("propose_setup", {"goals": [goal]}, "unit")["error"], "key_result_needs_unit")
        goal["key_results"][1]["unit"] = "مشتری"
        self.call("propose_setup", {"goals": [goal]}, "ok")
        self.call("finish", {"reason": "covered"}, "end")
        self.session.refresh_from_db()
        cards = self.session.checkpoint["summary"]["cards"]
        self.assertEqual(len(cards), 1)
        confirm_summary(self.session, expected_revision=self.session.revision, edits={cards[0]["card_id"]: {"accepted": True}})
        child = WorkItem.objects.get(workspace=self.workspace, okr_level="initiative")
        self.assertEqual(child.parent.title, "مشتری جدید")

    def test_standalone_project_applies_without_goal_or_key_result(self):
        result = self.call("propose_setup", {"goals": [], "routines": [], "projects": [
            {"title": "اسباب‌کشی", "priority": "high", "due_on": "2027-01-15", "done_when": "همه‌چیز در خانهٔ جدید چیده شده",
             "first_steps": ["گرفتن کارتن", "رزرو وانت"]},
            {"title": "سایت شخصی", "priority": "medium", "due_on": None, "done_when": None, "first_steps": []},
        ]}, "c12")
        self.assertEqual([row["kind"] for row in result["drafted"]], ["project", "project"])
        self.call("finish", {"reason": "covered"}, "c13")
        self.session.refresh_from_db()
        cards = self.session.checkpoint["summary"]["cards"]
        confirm_summary(self.session, expected_revision=self.session.revision, edits={card["card_id"]: {"accepted": True} for card in cards})

        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace, okr_level__in=["objective", "key_result"]).exists())
        moving = WorkItem.objects.get(workspace=self.workspace, title="اسباب‌کشی")
        self.assertEqual((moving.okr_level, moving.parent_id, moving.is_project, moving.priority), ("initiative", None, True, "high"))
        self.assertEqual((moving.due_on.isoformat(), moving.body), ("2027-01-15", "همه‌چیز در خانهٔ جدید چیده شده"))
        steps = WorkItem.objects.filter(workspace=self.workspace, parent_id=moving.pk).order_by("title")
        self.assertEqual([(step.okr_level, step.title) for step in steps], [("task", "رزرو وانت"), ("task", "گرفتن کارتن")])
        self.assertTrue(WorkItem.objects.filter(workspace=self.workspace, title="سایت شخصی", parent_id=None, okr_level="initiative").exists())

    def test_bad_project_priority_is_rejected(self):
        with self.assertRaises(InterviewError):
            self.call("propose_setup", {"goals": [], "routines": [], "projects": [
                {"title": "پروژه", "priority": "urgent", "due_on": None, "done_when": None, "first_steps": []}]}, "c14")

    def test_backend_prompt_defines_personal_okr_levels(self):
        from interviews.playbook import backend_instructions

        prompt = backend_instructions(use_existing_data=False)
        for phrase in ("Personal OKR", "not company OKR", "measures results, not activity", "bigger than a single task, smaller than a goal",
                       "Never invent a goal or key result just to hold a project"):
            self.assertIn(phrase, prompt)

    def test_rejected_cards_are_not_applied(self):
        self.call("propose_setup", {"goals": [], "routines": [{"title": "پیاده‌روی", "recurrence": "daily", "remind_time": None}]}, "c10")
        self.call("finish", {"reason": "user_stopped"}, "c11")
        self.session.refresh_from_db()
        card = self.session.checkpoint["summary"]["cards"][0]
        confirm_summary(self.session, expected_revision=self.session.revision, edits={card["card_id"]: {"accepted": False}})
        self.assertFalse(WorkItem.objects.filter(workspace=self.workspace).exists())

    def test_tools_stop_after_finish(self):
        self.call("finish", {"reason": "covered"}, "c12")
        with self.assertRaises(InterviewError) as raised:
            self.call("note_facts", {"facts": [fact()]}, "c13")
        self.assertEqual(raised.exception.code, "invalid_interview_state")


@override_settings(PERSONAL_INTERVIEW_ENABLED=True)
class LiveInterviewApiTests(TestCase):
    def setUp(self):
        from billing.ai_usage import start_realtime_usage
        from billing.models import AiUsageEvent

        self.user = get_user_model().objects.create_user(username="voice-api", email="voice-api@example.test")
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        self.client = FixtureAPIClient()
        bind_fixture_owner(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        started = self.client.post("/api/interviews/live/", {"trigger": "user_requested"}, format="json")
        self.assertEqual(started.status_code, 201, started.data)
        self.session_id = started.data["session"]["id"]
        self.assertEqual(started.data["session"]["mode"], "live")
        workspace = Workspace.objects.get(owner=self.user)
        start_realtime_usage(user=self.user, workspace=workspace, model="gpt-live-1", session_id="live-voice-1")
        event = AiUsageEvent.objects.get(request_id="live-voice-1")
        event.metadata = {**event.metadata, "interview_session_id": self.session_id}
        event.save(update_fields=["metadata"])

    def tool(self, **body):
        payload = {"live_session_id": "live-voice-1", "call_id": "call-1", "name": "show_choices",
                   "arguments": {"category": "routines", "prompt": "هر چند وقت؟", "mode": "single", "options": ["هر روز", "هر هفته"]}}
        payload.update(body)
        return self.client.post(f"/api/interviews/{self.session_id}/tool/", payload, format="json")

    def test_tool_call_returns_output_and_updated_session(self):
        response = self.tool()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["output"]["shown"])
        self.assertEqual(response.data["session"]["current_question"]["options"][1]["label"], "هر هفته")

    def test_tool_call_requires_the_bound_live_session(self):
        self.assertEqual(self.tool(live_session_id="someone-else").status_code, 409)

    def test_bad_arguments_return_a_model_readable_error(self):
        response = self.tool(arguments={"category": "nope"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["output"], {"ok": False, "error": "invalid_tool_arguments"})

    def test_consent_forget_and_continue(self):
        consent = self.client.post(f"/api/interviews/{self.session_id}/consent/", {"use_existing_data": False}, format="json")
        self.assertFalse(consent.data["session"]["use_existing_data"])
        noted = self.tool(call_id="call-2", name="note_facts", arguments={"facts": [fact()]})
        card_id = noted.data["output"]["noted"][0]["card_id"]
        forgotten = self.client.post(f"/api/interviews/{self.session_id}/forget/", {"card_id": card_id}, format="json")
        self.assertEqual(forgotten.data["session"]["noted"], [])
        self.tool(call_id="call-3", name="finish", arguments={"reason": "covered"})
        resumed = self.client.post(f"/api/interviews/{self.session_id}/continue/", {}, format="json")
        self.assertEqual(resumed.data["session"]["state"], "interviewing")

    def test_regular_coach_delegate_refuses_interview_live_sessions(self):
        response = self.client.post("/api/coach/realtime/delegate/", {"session_id": "live-voice-1", "delegation_id": "d", "text": "سلام", "history": []}, format="json")
        self.assertEqual(response.status_code, 409)


class OffTopicPromptTests(TestCase):
    def test_both_prompts_tell_the_models_to_ignore_background_speech(self):
        from interviews.playbook import backend_instructions, voice_instructions

        voice = voice_instructions()
        self.assertIn("other people", voice)
        self.assertNotIn("answer in one sentence", voice)
        backend = backend_instructions(use_existing_data=True)
        self.assertIn("Off-topic turns", backend)
        self.assertIn("do not call note_facts", backend)


@override_settings(PERSONAL_INTERVIEW_ENABLED=True)
class AssistantModeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="assistant-user", email="assistant@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})

    def finish_onboarding(self):
        session, _ = start_live_interview(self.user)
        self.assertEqual(session.checkpoint["purpose"], "onboarding")
        execute_tool(session, name="note_facts", call_id="o1", arguments={"facts": [
            fact(),
            fact(category="planning_style", kind="preference", field_key="planning_mode", title="هدف‌محور", value_json='"goal_driven"'),
        ], "covered_categories": ["roles_areas", "planning_style"]})
        execute_tool(session, name="finish", call_id="o2", arguments={"reason": "covered"})
        session.refresh_from_db()
        confirm_summary(session, expected_revision=session.revision, edits={card["card_id"]: {"accepted": True} for card in session.checkpoint["summary"]["cards"]})

    def test_interview_runs_once_then_the_assistant_remembers(self):
        self.finish_onboarding()
        session, created = start_live_interview(self.user)
        self.assertTrue(created)
        self.assertEqual(session.checkpoint["purpose"], "assistant")
        context = interview_live_context(self.workspace, session.pk)
        self.assertEqual(context["purpose"], "assistant")
        names = {tool["name"] for tool in context["delegation"]["responses"]["tools"]}
        self.assertTrue({"propose_work", "remember"} <= names)
        self.assertNotIn("این روزها زندگی و کارت حول چه چیزهایی می‌چرخد", context["instructions"])
        self.assertIn("درس", context["instructions"])  # known area is in the voice persona
        instructions = context["delegation"]["responses"]["instructions"]
        self.assertIn("planning_mode", instructions)  # profile-level fact reaches the delegate
        self.assertIn("goal_driven", instructions)

    def test_partial_interview_skips_covered_categories(self):
        session, _ = start_live_interview(self.user)
        execute_tool(session, name="note_facts", call_id="p1", arguments={"facts": [fact()], "covered_categories": ["roles_areas"]})
        context = interview_live_context(self.workspace, session.pk)
        self.assertIn(CATEGORIES["quarter_goals"]["questions"][0], context["instructions"])

    def test_assistant_uses_the_chosen_model_and_effort(self):
        from graph.coach import set_pref
        from graph.catalog import assistant_models

        easy = assistant_models()[0]["model"]
        set_pref(self.workspace, "assistant_model", easy)
        set_pref(self.workspace, "realtime_thinking", "high")
        session, _ = start_live_interview(self.user, mode="assistant")
        responses = interview_live_context(self.workspace, session.pk)["delegation"]["responses"]
        self.assertEqual((responses["model"], responses["reasoning"]["effort"]), (easy, "high"))
        with self.assertRaises(ValueError):
            set_pref(self.workspace, "assistant_model", assistant_models()[2]["model"])

    def test_propose_work_drafts_one_change_at_a_time_and_never_invents_ids(self):
        from graph.models import Draft

        goal = WorkItem.objects.create(workspace=self.workspace, title="سلامت", okr_level="objective")
        kr = WorkItem.objects.create(workspace=self.workspace, title="وزن", okr_level="key_result", parent=goal, metric_target=75, metric_current=0)
        session, _ = start_live_interview(self.user, mode="assistant")
        bad = execute_tool(session, name="propose_work", call_id="w0", arguments={"action": "update", "item_id": "11111111-1111-1111-1111-111111111111", "title": "x", "reason": ""})
        self.assertEqual(bad["error"], "unknown_item")
        illegal = execute_tool(session, name="propose_work", call_id="w1", arguments={"action": "create", "title": "پیاده‌روی", "okr_level": "task", "parent_id": str(goal.pk), "reason": ""})
        self.assertEqual(illegal["error"], "illegal_parent")
        ok = execute_tool(session, name="propose_work", call_id="w2", arguments={"action": "set_current", "item_id": str(kr.pk), "metric_current": 80, "reason": "وزن امروز"})
        self.assertTrue(ok["ok"])
        draft = Draft.objects.get(pk=ok["draft"]["draft_id"])
        self.assertEqual((draft.payload["action"], draft.payload["metric_current"]), ("set_current", 80.0))
        kr.refresh_from_db()
        self.assertEqual(kr.metric_current, 0)  # nothing written before the user confirms
        waiting = execute_tool(session, name="remember", call_id="w3", arguments={"content": "صبح‌ها تمرکز بیشتری دارم"})
        self.assertEqual(waiting["error"], "draft_waiting")

    def test_assistant_tools_are_refused_during_the_interview(self):
        session, _ = start_live_interview(self.user)
        with self.assertRaises(InterviewError):
            execute_tool(session, name="remember", call_id="x1", arguments={"content": "هر چیزی"})


@override_settings(PERSONAL_INTERVIEW_ENABLED=True)
class AssistantUsageApiTests(TestCase):
    def setUp(self):
        from billing.models import AiUsageEvent
        from rest_framework_simplejwt.tokens import AccessToken

        self.user = get_user_model().objects.create_user(username="usage-user", email="usage@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        self.session, _ = start_live_interview(self.user, mode="assistant")
        AiUsageEvent.objects.create(user=self.user, workspace=self.workspace, provider="openai", service="realtime", model="gpt-live-1",
                                    request_id="live-1", status="active", metadata={"interview_session_id": str(self.session.pk)})
        self.client = FixtureAPIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + str(AccessToken.for_user(self.user)))

    def test_usage_relay_prices_tokens_and_is_idempotent(self):
        from billing.models import AiUsageEvent

        body = {"live_session_id": "live-1", "response_id": "resp_1", "model": "",
                "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 50}}}
        first = self.client.post(f"/api/interviews/{self.session.pk}/usage/", body, format="json")
        self.assertEqual(first.status_code, 200, first.content)
        again = self.client.post(f"/api/interviews/{self.session.pk}/usage/", body, format="json")
        self.assertEqual(again.data["totals"], first.data["totals"])
        event = AiUsageEvent.objects.get(request_id="delegate:resp_1")
        self.assertEqual((event.usage_source, event.input_tokens, event.output_tokens), ("client_reported", 1_000_000, 100_000))
        self.assertGreater(first.data["totals"]["cost_microusd"], 0)
        mismatch = self.client.post(f"/api/interviews/{self.session.pk}/usage/", {**body, "live_session_id": "other"}, format="json")
        self.assertEqual(mismatch.status_code, 409)

    def test_review_opens_the_summary(self):
        execute_tool(self.session, name="note_facts", call_id="n1", arguments={"facts": [fact()]})
        response = self.client.post(f"/api/interviews/{self.session.pk}/review/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["session"]["state"], "summary_review")


@override_settings(PERSONAL_INTERVIEW_ENABLED=True, OPENAI_API_KEY="test-key")
class AssistantChatAndReminderTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="chat-user", email="chat@example.test")
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        Profile.objects.update_or_create(user=self.user, defaults={"email_verified_at": timezone.now()})
        self.session, _ = start_live_interview(self.user, mode="assistant")

    def tool(self, call_id, name="propose_work", **args):
        return execute_tool(self.session, name=name, call_id=call_id, arguments=args)

    def apply(self, result):
        client = FixtureAPIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        return client.post(f"/api/drafts/{result['draft']['draft_id']}/apply/", {}, format="json")

    def test_find_future_work_and_read_one_note_only_with_consent(self):
        from datetime import timedelta
        from graph.dates import local_today

        row = WorkItem.objects.create(workspace=self.workspace, title="تماس با ناشر", body="نسخه چاپی",
                                      okr_level="task", due_on=local_today() + timedelta(days=7))
        WorkItem.objects.create(workspace=self.workspace, title="ناشر دیگر", okr_level="task", status="done")
        found = self.tool("list", "read_context", scope="work", query="ناشر")["open_work"]
        self.assertEqual([entry["id"] for entry in found], [str(row.pk)])
        self.assertNotIn("body", found[0])
        details = dict(scope="work", item_id=str(row.pk))
        self.assertEqual(self.tool("detail", "read_context", **details)["open_work"][0]["body"], row.body)
        self.session.refresh_from_db()
        self.assertNotIn("detail", self.session.checkpoint["calls"])
        self.session = set_consent(self.session, use_existing_data=False)
        self.assertFalse(self.tool("detail", "read_context", **details)["allowed"])
        denied = self.tool("edit", action="update", item_id=str(row.pk), body="متن", note_mode="append")
        self.assertEqual(denied["error"], "work_access_disabled")

    def test_long_context_keeps_complete_items_and_today(self):
        from interviews.live import _pack_text

        pack = {"goals": [{"title": "کتاب" * 50, "id": str(i)} for i in range(60)], "today": [{"title": "تماس"}]}
        encoded = _pack_text(pack)
        self.assertLessEqual(len(encoded), 9000)
        parsed = json.loads(encoded)
        self.assertTrue(parsed["partial"])
        self.assertEqual(parsed["today"], pack["today"])
        self.assertEqual(parsed["goals"], pack["goals"][:len(parsed["goals"])])
        self.assertEqual(len(pack["goals"]), 60)

    def test_note_append_and_explicit_clear_need_confirmation(self):
        item = WorkItem.objects.create(workspace=self.workspace, title="ناشر", body="اول", okr_level="task")
        args = dict(action="update", item_id=str(item.pk))
        self.assertEqual(self.tool("a", **args, body="دوم")["error"], "note_mode_required")
        draft = self.tool("b", **args, body="دوم", note_mode="append")
        item.refresh_from_db()
        self.assertEqual(item.body, "اول")
        self.assertEqual(draft["draft"]["proposal"]["fields"], {"body": "اول\nدوم"})
        self.assertEqual(self.apply(draft).status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.body, "اول\nدوم")
        clear = self.tool("c", **args, note_mode="clear")
        self.assertEqual(self.apply(clear).status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.body, "")

    def test_stale_note_proposal_does_not_replace_a_later_manual_edit(self):
        item = WorkItem.objects.create(workspace=self.workspace, title="ناشر", body="اول", okr_level="task")
        draft = self.tool("a", action="update", item_id=str(item.pk), body="دوم", note_mode="replace")
        item.body = "تغییر دستی"
        item.save()
        self.assertEqual(self.apply(draft).status_code, 409)
        item.refresh_from_db()
        self.assertEqual(item.body, "تغییر دستی")

    def test_single_project_and_linked_initiative_are_distinct(self):
        args = dict(action="create", title="غرفه", okr_level="initiative", body="اولین سفارش")
        draft = self.tool("p", **args)
        self.assertTrue(draft["draft"]["proposal"]["is_project"])
        self.assertEqual(self.apply(draft).status_code, 201)
        self.assertTrue(WorkItem.objects.filter(workspace=self.workspace, body=args["body"], is_project=True).exists())
        kr = WorkItem.objects.create(workspace=self.workspace, title="فروش", okr_level="key_result", metric_target=5, metric_unit="نسخه")
        linked = self.tool("i", **args, parent_id=str(kr.pk))["draft"]["proposal"]
        self.assertFalse(linked["is_project"])
        self.assertEqual(linked["parent_id"], str(kr.pk))

    def test_measurement_requires_level_number_and_unit_and_separate_current(self):
        args = dict(action="create", title="فروش")
        self.assertEqual(self.tool("level", **args)["error"], "missing_level")
        args["okr_level"] = "key_result"
        for index, value in enumerate([None, True, float("inf"), -1]):
            self.assertEqual(self.tool(str(index), **args, metric_target=value)["error"], "key_result_needs_target")
        self.assertEqual(self.tool("unit", **args, metric_target=300)["error"], "key_result_needs_unit")
        args.update(metric_target=300, metric_unit="نسخه")
        self.assertEqual(self.tool("current", **args, metric_current=42)["error"], "separate_current")
        draft = self.tool("ok", **args, theme="ثروت آفرینی")
        self.assertEqual(self.apply(draft).status_code, 201)
        item = WorkItem.objects.get(workspace=self.workspace, title="فروش")
        self.assertEqual((item.metric_target, item.metric_unit, item.metric_current), (300, "نسخه", 0))
        changed = self.tool("edit", action="update", item_id=str(item.pk), metric_unit="کتاب", metric_target=400)
        self.assertEqual(self.apply(changed).status_code, 200)
        item.refresh_from_db()
        self.assertEqual((item.metric_target, item.metric_unit, item.metric_current), (400, "کتاب", 0))

    def test_objective_period_and_notes_are_visible_before_apply(self):
        draft = self.tool("period", action="create", okr_level="objective", title="رونق فروشگاه", body="فروش حضوری",
                          start_on="2027-01-01", end_on="2027-03-31")
        self.assertEqual(draft["draft"]["proposal"]["body"], "فروش حضوری")
        self.assertEqual(self.apply(draft).status_code, 201)
        item = WorkItem.objects.get(workspace=self.workspace, title="رونق فروشگاه")
        self.assertEqual((str(item.start_on), str(item.end_on), item.body), ("2027-01-01", "2027-03-31", "فروش حضوری"))

    def test_old_choices_disappear_after_a_free_text_answer(self):
        from interviews.chat import chat_turn

        self.tool("q", "show_choices", category="general", mode="single", prompt="چه چیزی؟", options=["درآمد", "فروش"])
        self.session.refresh_from_db()
        chat_turn(self.session, "چیز دیگری", post=lambda *_: {"id": "r", "output_text": "چی در نظر داری؟"})
        self.session.refresh_from_db()
        self.assertIsNone(self.session.current_question)

    def test_reminder_on_a_new_task_defaults_the_due_date_to_today(self):
        from graph.dates import local_today
        from graph.models import Draft

        result = execute_tool(self.session, name="propose_work", call_id="r1", arguments={
            "action": "create", "title": "تماس با بیمه", "okr_level": "task", "remind_time": "17:00", "urgent": True, "reason": "فوری"})
        draft = Draft.objects.get(pk=result["draft"]["draft_id"])
        self.assertEqual((draft.payload["remind_time"], draft.payload["due_on"], draft.payload["urgency"]), ("17:00", local_today().isoformat(), 3))
        with self.assertRaises(InterviewError):  # the tool view / chat loop turn this into ok: false for the model
            execute_tool(self.session, name="propose_work", call_id="r2", arguments={"action": "create", "title": "x", "okr_level": "task", "remind_time": "25:99", "reason": ""})

    def test_force_majeure_rule_is_in_the_assistant_prompt(self):
        instructions = interview_live_context(self.workspace, self.session.pk)["delegation"]["responses"]["instructions"]
        self.assertIn("فورس ماژور", instructions)
        self.assertIn("ALWAYS ask when they want to be reminded", instructions)
        self.assertIn("a project IS an initiative", instructions)

    def test_text_chat_runs_the_tool_loop_and_returns_the_reply_and_draft(self):
        from interviews.chat import chat_turn

        calls = []

        def fake_post(payload, api_key, timeout):
            calls.append(payload)
            if len(calls) == 1:
                return {"id": "resp_1", "usage": {"input_tokens": 1000, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 0}},
                        "output": [{"type": "function_call", "call_id": "fc_1", "name": "propose_work",
                                    "arguments": json.dumps({"action": "create", "title": "خرید کارتن", "okr_level": "task", "reason": ""}, ensure_ascii=False)}]}
            return {"id": "resp_2", "usage": {"input_tokens": 1200, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 0}},
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "پیش‌نویس روی صفحه است."}]}]}

        result = chat_turn(self.session, "یک کار خرید کارتن بساز", post=fake_post)
        self.assertEqual(result["reply"], "پیش‌نویس روی صفحه است.")
        self.assertEqual(len(result["drafts"]), 1)
        self.assertEqual(result["usage"]["input_tokens"], 2200)
        self.assertEqual(calls[1]["previous_response_id"], "resp_1")
        self.assertEqual(calls[1]["input"][0]["type"], "function_call_output")
        self.assertIn("TEXT chat", calls[0]["instructions"])
        self.session.refresh_from_db()
        self.assertEqual(self.session.checkpoint["chat_previous_response_id"], "resp_2")
        follow = chat_turn(self.session, "ممنون", post=lambda payload, key, timeout: calls.append(payload) or {"id": "resp_3", "output": [{"type": "message", "content": [{"type": "output_text", "text": "خواهش."}]}]})
        self.assertEqual((follow["reply"], calls[-1]["previous_response_id"]), ("خواهش.", "resp_2"))

    def test_text_chat_out_of_credit_is_ai_unavailable(self):
        from ai.personal_provider import PersonalProviderError
        from interviews.chat import chat_turn

        def refuse(payload, api_key, timeout):
            raise PersonalProviderError("ai_unavailable", status=503)

        with self.assertRaises(InterviewError) as raised:
            chat_turn(self.session, "سلام", post=refuse)
        self.assertEqual((raised.exception.code, raised.exception.status), ("ai_unavailable", 503))

    @override_settings(OPENAI_API_KEY="")
    def test_text_chat_without_a_key_is_unavailable(self):
        from interviews.chat import chat_turn

        with self.assertRaises(InterviewError) as raised:
            chat_turn(self.session, "سلام")
        self.assertEqual(raised.exception.status, 503)
