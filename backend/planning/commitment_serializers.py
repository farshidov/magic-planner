from rest_framework import serializers

from .models import StrategicCommitment


class SetCommitmentSerializer(serializers.Serializer):
    task_id = serializers.UUIDField()
    date = serializers.DateField()
    expected_commitment_id = serializers.UUIDField(allow_null=True)
    source = serializers.ChoiceField(
        choices=StrategicCommitment.SOURCE_CHOICES,
        default=StrategicCommitment.SOURCE_DAILY_RECOMMENDATION,
    )
    idempotency_key = serializers.CharField(max_length=64, required=False, allow_blank=True)


class StartCommitmentSerializer(SetCommitmentSerializer):
    pass


class RescheduleCommitmentSerializer(serializers.Serializer):
    date = serializers.DateField()
    idempotency_key = serializers.CharField(max_length=64, required=False, allow_blank=True)


class CancelCommitmentSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(max_length=64, required=False, allow_blank=True)
