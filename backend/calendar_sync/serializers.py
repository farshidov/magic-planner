from rest_framework import serializers


class SelectCalendarsSerializer(serializers.Serializer):
    calendar_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=0, max_length=12, allow_empty=True
    )

    def validate_calendar_ids(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("هر تقویم را فقط یک‌بار انتخاب کنید.")
        return value


class AvailabilityQuerySerializer(serializers.Serializer):
    start = serializers.DateTimeField()
    end = serializers.DateTimeField()

    def validate(self, attrs):
        if attrs["end"] <= attrs["start"]:
            raise serializers.ValidationError({"end": "پایان باید بعد از آغاز باشد."})
        if attrs["end"] - attrs["start"] > __import__("datetime").timedelta(days=366):
            raise serializers.ValidationError({"end": "بازهٔ بررسی حداکثر یک سال است."})
        return attrs
