from rest_framework import serializers


class ScheduleWindowSerializer(serializers.Serializer):
    weekday = serializers.IntegerField(min_value=1, max_value=7)
    start = serializers.TimeField(format="%H:%M", input_formats=["%H:%M", "%H:%M:%S"])
    end = serializers.TimeField(format="%H:%M", input_formats=["%H:%M", "%H:%M:%S"])

    def validate(self, attrs):
        if attrs["end"] <= attrs["start"]:
            raise serializers.ValidationError("پایان بازه باید بعد از شروع آن باشد.")
        return attrs


def _validate_windows(windows, label):
    sorted_windows = sorted(windows, key=lambda row: (row["weekday"], row["start"], row["end"]))
    if len(sorted_windows) > 14:
        raise serializers.ValidationError(f"حداکثر ۱۴ بازه برای {label} مجاز است.")
    previous = None
    for row in sorted_windows:
        if previous and row["weekday"] == previous["weekday"] and row["start"] < previous["end"]:
            raise serializers.ValidationError(f"بازه‌های {label} نباید روی هم بیفتند.")
        previous = row
    return sorted_windows


class SchedulingPreferencesSerializer(serializers.Serializer):
    working_windows = ScheduleWindowSerializer(many=True, max_length=14)
    protected_windows = ScheduleWindowSerializer(many=True, max_length=14, required=False)
    minimum_focus_minutes = serializers.IntegerField(min_value=15, max_value=240)
    weekly_focus_days = serializers.IntegerField(min_value=1, max_value=7)

    def validate_working_windows(self, value):
        return _validate_windows(value, "ساعت کاری")

    def validate_protected_windows(self, value):
        return _validate_windows(value, "زمان محافظت‌شده")


class CreateScheduleProposalSerializer(serializers.Serializer):
    week_start = serializers.DateField()


class ConfirmScheduleItemSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    commitment_id = serializers.UUIDField(required=False, allow_null=True)
    date = serializers.DateField()
    start = serializers.TimeField(format="%H:%M", input_formats=["%H:%M", "%H:%M:%S"])
    duration_minutes = serializers.IntegerField(min_value=15, max_value=240)


class ConfirmScheduleSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(min_length=8, max_length=64)
    items = ConfirmScheduleItemSerializer(many=True, min_length=1, max_length=7)
