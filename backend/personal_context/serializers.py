from rest_framework import serializers

from .models import ContextFact, PersonalContext, PersonalProfile, TaskPattern


class PersonalContextSerializer(serializers.ModelSerializer):
    parent_context_id = serializers.PrimaryKeyRelatedField(
        source="parent_context", queryset=PersonalContext.objects.all(), required=False, allow_null=True
    )
    merged_into_id = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = PersonalContext
        fields = (
            "id", "kind", "label", "aliases", "definition", "included_examples",
            "excluded_examples", "parent_context_id", "planning_mode", "scope_mode",
            "weekly_capacity_minutes", "status", "merged_into_id", "revision",
        )
        read_only_fields = ("id", "revision", "status", "merged_into_id")

    def validate(self, attrs):
        workspace = self.context.get("workspace")
        parent = attrs.get("parent_context", getattr(self.instance, "parent_context", None))
        if parent and workspace and parent.workspace_id != workspace.pk:
            raise serializers.ValidationError({"parent_context_id": "Parent context belongs to another workspace."})
        node = parent
        visited = set()
        while node is not None:
            if node.pk in visited or (self.instance and node.pk == self.instance.pk):
                raise serializers.ValidationError({"parent_context_id": "Context parent cannot create a cycle."})
            visited.add(node.pk)
            node = node.parent_context
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["parent_context_id"] = str(instance.parent_context_id) if instance.parent_context_id else None
        data["merged_into_id"] = str(instance.merged_into_id) if instance.merged_into_id else None
        return data


class TaskPatternSerializer(serializers.ModelSerializer):
    context_id = serializers.PrimaryKeyRelatedField(
        source="context", queryset=PersonalContext.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = TaskPattern
        fields = (
            "id", "context_id", "title", "definition", "positive_examples",
            "negative_examples", "defaults", "status", "revision",
        )

    def validate(self, attrs):
        context = attrs.get("context", getattr(self.instance, "context", None))
        workspace = self.context.get("workspace")
        if context and workspace and context.workspace_id != workspace.pk:
            raise serializers.ValidationError({"context_id": "Context belongs to another workspace."})
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["context_id"] = str(instance.context_id) if instance.context_id else None
        return data


class ContextFactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContextFact
        fields = (
            "id", "subject_id", "field_key", "typed_value", "source_kind", "source_ref",
            "status", "confirmed_at", "valid_from", "valid_until", "revision",
        )


class PersonalProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = PersonalProfile
        fields = ("revision", "policy_version", "last_reviewed_at")
        read_only_fields = fields
