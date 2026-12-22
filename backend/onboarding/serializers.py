from rest_framework import serializers


class FocusSerializer(serializers.Serializer):
    objective_id = serializers.UUIDField(required=False, allow_null=True)
    title = serializers.CharField(required=False, allow_blank=True, max_length=300)
    idempotency_key = serializers.CharField(max_length=64)

    def validate(self, attrs):
        has_id = bool(attrs.get("objective_id"))
        has_title = bool((attrs.get("title") or "").strip())
        if has_id == has_title:
            raise serializers.ValidationError("یک هدف را انتخاب کنید یا نام هدف تازه را بنویسید.")
        attrs["title"] = (attrs.get("title") or "").strip()
        return attrs


class BrainDumpSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=1500)
    idempotency_key = serializers.CharField(max_length=64)

    def validate_text(self, value):
        lines = [line.strip(" •-*\t") for line in value.splitlines() if line.strip(" •-*\t")]
        if not 3 <= len(lines) <= 5:
            raise serializers.ValidationError("سه تا پنج کار کوتاه بنویسید؛ هر کار در یک خط.")
        if any(len(line) > 200 for line in lines):
            raise serializers.ValidationError("هر کار باید حداکثر ۲۰۰ نویسه باشد.")
        return "\n".join(lines)


class ProposalRequestSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(max_length=64)


class ManualProposalSerializer(serializers.Serializer):
    key_result = serializers.CharField(max_length=300)
    initiative = serializers.CharField(max_length=300)
    metric_target = serializers.FloatField(required=False, allow_null=True, min_value=0)
    metric_unit = serializers.CharField(required=False, allow_blank=True, max_length=32)
    idempotency_key = serializers.CharField(max_length=64)

    def validate(self, attrs):
        attrs["key_result"] = attrs["key_result"].strip()
        attrs["initiative"] = attrs["initiative"].strip()
        attrs["metric_unit"] = (attrs.get("metric_unit") or "").strip()
        if not attrs["key_result"] or not attrs["initiative"]:
            raise serializers.ValidationError("نتیجه و ابتکار عمل را بنویسید.")
        return attrs
