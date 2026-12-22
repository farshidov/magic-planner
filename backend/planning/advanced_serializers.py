import json

from rest_framework import serializers

from .models import ExperimentAction, StrategyExperiment


class ExperimentActionInputSerializer(serializers.Serializer):
    work_item_id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=ExperimentAction.ROLE_CHOICES, default=ExperimentAction.ROLE_ACTION)


class CreateExperimentDraftSerializer(serializers.Serializer):
    key_result_id = serializers.UUIDField()
    title = serializers.CharField(max_length=200, allow_blank=False)
    hypothesis = serializers.CharField(max_length=1200, allow_blank=False)
    success_signal_text = serializers.CharField(max_length=500, allow_blank=False)
    success_signal_schema = serializers.JSONField(required=False, allow_null=True)
    review_at = serializers.DateTimeField()
    actions = ExperimentActionInputSerializer(many=True, min_length=2, max_length=5)
    idempotency_key = serializers.CharField(max_length=64)

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("عنوان آزمایش خالی است.")
        return value.strip()

    def validate_hypothesis(self, value):
        if len(value.strip()) < 12:
            raise serializers.ValidationError("فرضیه را کمی روشن‌تر بنویسید.")
        return value.strip()

    def validate_success_signal_text(self, value):
        if len(value.strip()) < 8:
            raise serializers.ValidationError("نشانهٔ قابل مشاهدهٔ نتیجه را مشخص کنید.")
        return value.strip()

    def validate_success_signal_schema(self, value):
        if value is not None and not isinstance(value, dict):
            raise serializers.ValidationError("ساختار نشانه باید یک شیء باشد.")
        if value is not None and len(json.dumps(value, ensure_ascii=False)) > 2000:
            raise serializers.ValidationError("ساختار نشانه بیش از اندازه بزرگ است.")
        return value

    def validate_actions(self, rows):
        ids = [row["work_item_id"] for row in rows]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("هر کار را فقط یک بار به آزمایش اضافه کنید.")
        return rows


class UpdateExperimentDraftSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, allow_blank=False)
    hypothesis = serializers.CharField(max_length=1200, allow_blank=False)
    success_signal_text = serializers.CharField(max_length=500, allow_blank=False)
    success_signal_schema = serializers.JSONField(required=False, allow_null=True)
    review_at = serializers.DateTimeField()
    actions = ExperimentActionInputSerializer(many=True, min_length=2, max_length=5)
    expected_updated_at = serializers.DateTimeField()
    idempotency_key = serializers.CharField(max_length=64)

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("عنوان آزمایش خالی است.")
        return value.strip()

    def validate_hypothesis(self, value):
        if len(value.strip()) < 12:
            raise serializers.ValidationError("فرضیه را کمی روشن‌تر بنویسید.")
        return value.strip()

    def validate_success_signal_text(self, value):
        if len(value.strip()) < 8:
            raise serializers.ValidationError("نشانهٔ قابل مشاهدهٔ نتیجه را مشخص کنید.")
        return value.strip()

    def validate_success_signal_schema(self, value):
        if value is not None and not isinstance(value, dict):
            raise serializers.ValidationError("ساختار نشانه باید یک شیء باشد.")
        if value is not None and len(json.dumps(value, ensure_ascii=False)) > 2000:
            raise serializers.ValidationError("ساختار نشانه بیش از اندازه بزرگ است.")
        return value

    def validate_actions(self, rows):
        ids = [row["work_item_id"] for row in rows]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("هر کار را فقط یک بار به آزمایش اضافه کنید.")
        return rows


class ApplyExperimentDraftSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=[
        ("create_strategy_experiment", "Create experiment"),
        ("update_strategy_experiment", "Update experiment"),
    ])
    experiment_id = serializers.UUIDField(required=False)
    expected_updated_at = serializers.DateTimeField(required=False)
    title = serializers.CharField(max_length=200, allow_blank=False)
    hypothesis = serializers.CharField(max_length=1200, allow_blank=False)
    success_signal_text = serializers.CharField(max_length=500, allow_blank=False)
    success_signal_schema = serializers.JSONField(required=False, allow_null=True)
    review_at = serializers.DateTimeField()
    actions = ExperimentActionInputSerializer(many=True, min_length=2, max_length=5)

    def validate_actions(self, rows):
        ids = [row["work_item_id"] for row in rows]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("هر کار را فقط یک بار به آزمایش اضافه کنید.")
        return rows


class WeeklyAdjustmentInputSerializer(serializers.Serializer):
    date = serializers.DateField()
    task_id = serializers.UUIDField(required=False, allow_null=True)
    expected_commitment_id = serializers.UUIDField(required=False, allow_null=True)


class CreateWeeklyAdjustmentDraftSerializer(serializers.Serializer):
    week_start = serializers.DateField()
    adjustments = WeeklyAdjustmentInputSerializer(many=True, min_length=1, max_length=7)
    idempotency_key = serializers.CharField(max_length=64)

    def validate_adjustments(self, rows):
        days = [row["date"] for row in rows]
        if len(days) != len(set(days)):
            raise serializers.ValidationError("برای هر روز فقط یک تغییر انتخاب کنید.")
        return rows


class ApplyWeeklyAdjustmentSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=[("apply_weekly_adjustments", "Apply weekly adjustments")])
    adjustments = WeeklyAdjustmentInputSerializer(many=True, max_length=7)

    def validate_adjustments(self, rows):
        days = [row["date"] for row in rows]
        if len(days) != len(set(days)):
            raise serializers.ValidationError("برای هر روز فقط یک تغییر انتخاب کنید.")
        return rows


class ExperimentTransitionSerializer(serializers.Serializer):
    lifecycle = serializers.ChoiceField(choices=[
        (StrategyExperiment.LIFECYCLE_ACTIVE, "active"),
        (StrategyExperiment.LIFECYCLE_COMPLETED, "completed"),
        (StrategyExperiment.LIFECYCLE_ABANDONED, "abandoned"),
    ])
    expected_updated_at = serializers.DateTimeField()
    idempotency_key = serializers.CharField(max_length=64)


class ExperimentEvaluationSerializer(serializers.Serializer):
    evaluation = serializers.ChoiceField(choices=[
        (StrategyExperiment.EVALUATION_SUPPORTED, "supported"),
        (StrategyExperiment.EVALUATION_NOT_SUPPORTED, "not_supported"),
        (StrategyExperiment.EVALUATION_INCONCLUSIVE, "inconclusive"),
    ])
    evidence_summary = serializers.CharField(max_length=1200, allow_blank=False)
    expected_updated_at = serializers.DateTimeField()
    idempotency_key = serializers.CharField(max_length=64)

    def validate_evidence_summary(self, value):
        value = value.strip()
        if len(value) < 20:
            raise serializers.ValidationError("برای ارزیابی، دست‌کم یک شاهد مشخص ثبت کنید.")
        return value
