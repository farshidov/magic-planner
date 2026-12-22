from rest_framework import serializers

from .models import WeeklyReview


class CommitmentSelectionSerializer(serializers.Serializer):
    date = serializers.DateField()
    task_id = serializers.UUIDField()
    expected_commitment_id = serializers.UUIDField(allow_null=True)


class WeeklyReviewSubmitSerializer(serializers.Serializer):
    week_start = serializers.DateField()
    status = serializers.ChoiceField(choices=WeeklyReview.STATUS_CHOICES)
    reflection_answer = serializers.ChoiceField(
        choices=[(value, value) for value, _label in WeeklyReview.REFLECTION_CHOICES],
        required=False,
        allow_blank=True,
    )
    selections = CommitmentSelectionSerializer(many=True, required=False, max_length=7)
    expected_updated_at = serializers.DateTimeField(required=False, allow_null=True)
    idempotency_key = serializers.CharField(max_length=64)

    def validate_selections(self, rows):
        dates = [row["date"] for row in rows]
        if len(dates) != len(set(dates)):
            raise serializers.ValidationError("برای هر روز فقط یک Must Win انتخاب کنید.")
        return rows
