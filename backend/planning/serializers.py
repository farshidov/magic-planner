from rest_framework import serializers


class SetPrimaryFocusSerializer(serializers.Serializer):
    objective_id = serializers.UUIDField(allow_null=True)
    expected_assignment_id = serializers.UUIDField(allow_null=True)
    idempotency_key = serializers.CharField(max_length=64, required=False, allow_blank=True)
