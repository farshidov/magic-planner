"""Versioned, bounded schemas and validation for adaptive interviews."""

from __future__ import annotations

import json

# Shared with the voice-first playbook (interviews/playbook.py CATEGORIES).
MODULES = {
    "roles_areas": "نقش‌ها و حوزه‌ها",
    "quarter_goals": "هدف‌های این فصل",
    "active_projects": "پروژه‌ها و ابتکارهای جاری",
    "routines": "کارهای تکراری",
    "time_energy": "زمان و انرژی",
    "planning_style": "سبک برنامه‌ریزی و یادآوری",
}

SOURCES = {
    "current_session": "این گفت‌وگو",
    "work_items": "کارها و پروژه‌های موجود",
    "confirmed_contexts": "شناخت تأییدشده",
    "memories": "حافظهٔ تأییدشده",
    "outcomes": "نتیجه‌های ثبت‌شده",
}

QUESTION_LIMIT = 10
EXCEPTION_QUESTION_LIMIT = 3
TIME_LIMIT_SECONDS = 600
MAX_QUESTION_LENGTH = 240
MAX_OPTIONS = 5
MAX_OPTION_LABEL_LENGTH = 60
MAX_FACTS_PER_TURN = 30
MAX_EVIDENCE_REFS = 8
MAX_VALUE_JSON_BYTES = 4000


class InterviewPayloadError(ValueError):
    def __init__(self, code="invalid_candidate"):
        super().__init__(code)
        self.code = code


def question_limit(trigger: str) -> int:
    return EXCEPTION_QUESTION_LIMIT if trigger == "exception" else QUESTION_LIMIT


def _nullable_string():
    return {"type": ["string", "null"]}


def _strict_object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


INTERVIEW_RESULT_SCHEMA = _strict_object({
    "facts": {
        "type": "array", "maxItems": MAX_FACTS_PER_TURN,
        "items": _strict_object({
            "kind": {"type": "string", "enum": ["context", "fact", "pattern", "busy_window", "preference", "commitment"]},
            "subject_id": _nullable_string(),
            "field_key": {"type": "string", "maxLength": 120},
            "title": {"type": "string", "maxLength": 160},
            "value_json": {"type": "string", "maxLength": MAX_VALUE_JSON_BYTES},
            "source_refs": {"type": "array", "maxItems": MAX_EVIDENCE_REFS, "items": {"type": "string", "maxLength": 180}},
            "source_kind": {"type": "string", "enum": ["explicit", "observed", "inferred"]},
        }),
    },
    # Responses' strict JSON-schema subset rejects ``uniqueItems``.  The
    # backend validator below enforces uniqueness after decoding, while the
    # provider schema stays within the supported subset.
    "module_candidates": {"type": "array", "maxItems": len(MODULES), "items": {"type": "string", "enum": list(MODULES)}},
    "unresolved_questions": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": MAX_QUESTION_LENGTH}},
    "next_question": {
        "anyOf": [
            {"type": "null"},
            _strict_object({
                "module": {"type": "string", "enum": list(MODULES)},
                "target_fields": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string", "maxLength": 120}},
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_QUESTION_LENGTH},
                "answer_mode": {"type": "string", "enum": ["free_text", "single_choice_with_free_text", "multi_choice_with_free_text"]},
                "options": {"type": "array", "maxItems": MAX_OPTIONS, "items": _strict_object({
                    "key": {"type": "string", "minLength": 1, "maxLength": 40},
                    "label": {"type": "string", "minLength": 1, "maxLength": MAX_OPTION_LABEL_LENGTH},
                })},
                "allow_skip": {"type": "boolean"},
            }),
        ],
    },
})


def _validate_fact(fact, allowed_evidence):
    if not isinstance(fact, dict):
        raise InterviewPayloadError()
    required = {"kind", "subject_id", "field_key", "title", "value_json", "source_refs", "source_kind"}
    if set(fact) != required:
        raise InterviewPayloadError()
    if fact["kind"] not in {"context", "fact", "pattern", "busy_window", "preference", "commitment"}:
        raise InterviewPayloadError()
    if fact["source_kind"] not in {"explicit", "observed", "inferred"}:
        raise InterviewPayloadError()
    if fact["subject_id"] is not None and (not isinstance(fact["subject_id"], str) or len(fact["subject_id"]) > 80):
        raise InterviewPayloadError()
    if not isinstance(fact["field_key"], str) or not fact["field_key"].strip() or len(fact["field_key"]) > 120:
        raise InterviewPayloadError()
    if not isinstance(fact["title"], str) or not fact["title"].strip() or len(fact["title"]) > 160:
        raise InterviewPayloadError()
    if not isinstance(fact["value_json"], str) or len(fact["value_json"].encode("utf-8")) > MAX_VALUE_JSON_BYTES:
        raise InterviewPayloadError()
    try:
        value = json.loads(fact["value_json"])
    except (ValueError, TypeError) as exc:
        raise InterviewPayloadError() from exc
    if not isinstance(value, (dict, list, str, int, float, bool)) and value is not None:
        raise InterviewPayloadError()
    refs = fact["source_refs"]
    if not isinstance(refs, list) or not refs or len(refs) > MAX_EVIDENCE_REFS:
        raise InterviewPayloadError()
    if any(not isinstance(ref, str) or len(ref) > 180 or ref not in allowed_evidence for ref in refs):
        raise InterviewPayloadError()
    return {**fact, "value": value}


def validate_generated_result(candidate, *, selected_modules, allowed_evidence):
    """Reject malformed, out-of-scope, or ungrounded model output before persistence."""
    if not isinstance(candidate, dict) or set(candidate) != {"facts", "module_candidates", "unresolved_questions", "next_question"}:
        raise InterviewPayloadError()
    facts = candidate["facts"]
    modules = candidate["module_candidates"]
    unresolved = candidate["unresolved_questions"]
    if not isinstance(facts, list) or len(facts) > MAX_FACTS_PER_TURN:
        raise InterviewPayloadError()
    if not isinstance(modules, list) or len(modules) > len(MODULES) or len(set(modules)) != len(modules) or any(module not in MODULES for module in modules):
        raise InterviewPayloadError()
    if not isinstance(unresolved, list) or len(unresolved) > 8 or any(not isinstance(q, str) or len(q) > MAX_QUESTION_LENGTH for q in unresolved):
        raise InterviewPayloadError()
    validated_facts = [_validate_fact(fact, allowed_evidence) for fact in facts]
    question = candidate["next_question"]
    if question is not None:
        if not isinstance(question, dict) or set(question) != {"module", "target_fields", "text", "answer_mode", "options", "allow_skip"}:
            raise InterviewPayloadError()
        if question["module"] not in selected_modules or question["module"] not in MODULES:
            raise InterviewPayloadError()
        fields = question["target_fields"]
        options = question["options"]
        if not isinstance(fields, list) or not 1 <= len(fields) <= 5 or any(not isinstance(field, str) or not field or len(field) > 120 for field in fields):
            raise InterviewPayloadError()
        if not isinstance(question["text"], str) or not 1 <= len(question["text"].strip()) <= MAX_QUESTION_LENGTH:
            raise InterviewPayloadError()
        if question["answer_mode"] not in {"free_text", "single_choice_with_free_text", "multi_choice_with_free_text"}:
            raise InterviewPayloadError()
        if not isinstance(options, list) or len(options) > MAX_OPTIONS:
            raise InterviewPayloadError()
        keys = set()
        for option in options:
            if not isinstance(option, dict) or set(option) != {"key", "label"}:
                raise InterviewPayloadError()
            if not isinstance(option["key"], str) or not option["key"] or len(option["key"]) > 40 or option["key"] in keys:
                raise InterviewPayloadError()
            if not isinstance(option["label"], str) or not 1 <= len(option["label"].strip()) <= MAX_OPTION_LABEL_LENGTH:
                raise InterviewPayloadError()
            keys.add(option["key"])
        if question["answer_mode"] in {"single_choice_with_free_text", "multi_choice_with_free_text"} and len(options) < 2:
            raise InterviewPayloadError()
        if not isinstance(question["allow_skip"], bool):
            raise InterviewPayloadError()
    return {**candidate, "facts": validated_facts}
