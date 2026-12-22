from rest_framework import serializers

from .models import ExecutionRecord


class CheckInSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    focus_block_id = serializers.UUIDField(required=False, allow_null=True)
    result = serializers.ChoiceField(choices=ExecutionRecord.RESULT_CHOICES)
    routine_action = serializers.ChoiceField(choices=["early", "finish"], required=False)
    expected_updated_at = serializers.DateTimeField()
    actual_minutes = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=1440)
    duration_source = serializers.ChoiceField(
        choices=[(ExecutionRecord.DURATION_USER, "گزارش کاربر")],
        required=False,
        allow_null=True,
    )
    friction = serializers.CharField(required=False, allow_blank=True, max_length=500, trim_whitespace=True)
    corrects_id = serializers.UUIDField(required=False, allow_null=True)
    idempotency_key = serializers.CharField(max_length=64)

    def validate(self, attrs):
        if attrs.get("routine_action") and (attrs.get("result") != "done" or attrs.get("corrects_id")):
            raise serializers.ValidationError({"routine_action": "این انتخاب فقط برای انجام نوبت باز است."})
        minutes = attrs.get("actual_minutes")
        source = attrs.get("duration_source")
        if minutes is None and source is not None:
            raise serializers.ValidationError({"duration_source": "برای زمان نامشخص منبع ثبت نمی‌شود."})
        if minutes is not None and source is None:
            attrs["duration_source"] = ExecutionRecord.DURATION_USER
        return attrs


class UndoCheckInSerializer(serializers.Serializer):
    expected_updated_at = serializers.DateTimeField()
    idempotency_key = serializers.CharField(max_length=64)


class DecompositionProposalSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    expected_updated_at = serializers.DateTimeField()
    idempotency_key = serializers.CharField(max_length=64)


class DecompositionContinueSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    evidence_id = serializers.UUIDField()
    expected_updated_at = serializers.DateTimeField()


class DecompositionApplySerializer(serializers.Serializer):
    resolve_decision = serializers.BooleanField(required=False, default=False)
    tasks = serializers.ListField(
        child=serializers.CharField(max_length=300, trim_whitespace=True), min_length=2, max_length=8
    )
    confirm_source_plan_handling = serializers.BooleanField(default=False)
    idempotency_key = serializers.CharField(max_length=64)


class DecompositionSettingsSerializer(serializers.Serializer):
    partly_threshold = serializers.IntegerField(min_value=2, max_value=5)
