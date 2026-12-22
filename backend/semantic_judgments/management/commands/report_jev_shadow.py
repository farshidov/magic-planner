from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from jobs.services import database_context
from semantic_judgments.models import SemanticJudgment, SemanticUsageDay


class Command(BaseCommand):
    help = "Print privacy-preserving aggregate status, confidence, token, and override metrics."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, **options):
        days = max(1, min(180, options["days"]))
        today = timezone.localdate()
        since = today - timedelta(days=days - 1)
        with database_context(staff=True):
            rows = list(SemanticJudgment.objects.filter(local_date__gte=since).values(
                "status", "returned_model", "context_version", "policy_version", "answers",
                "user_overrode_deterministic_pick",
            ))
            usage = SemanticUsageDay.objects.filter(day__gte=since).aggregate(
                requests_sum=__import__("django.db.models", fromlist=["Sum"]).Sum("request_count"),
                input_tokens_sum=__import__("django.db.models", fromlist=["Sum"]).Sum("input_tokens"),
                output_tokens_sum=__import__("django.db.models", fromlist=["Sum"]).Sum("output_tokens"),
            )
        confidences = []
        for row in rows:
            for answer in row["answers"].values():
                confidence = answer.get("confidence")
                if isinstance(confidence, (int, float)):
                    confidences.append(float(confidence))
        confidences.sort()
        result = {
            "window_days": days,
            "from": since.isoformat(),
            "to": today.isoformat(),
            "judgments": len(rows),
            "by_status": dict(Counter(row["status"] for row in rows)),
            "by_returned_model": dict(Counter(row["returned_model"] or "unavailable" for row in rows)),
            "versions": sorted({(row["context_version"], row["policy_version"]) for row in rows}),
            "confidence_sample_count": len(confidences),
            "confidence_median": confidences[len(confidences) // 2] if confidences else None,
            "confidence_low_under_0_6": sum(value < 0.6 for value in confidences),
            "explicit_deterministic_pick_overrides": sum(row["user_overrode_deterministic_pick"] for row in rows),
            "override_rate": round(sum(row["user_overrode_deterministic_pick"] for row in rows) / len(rows), 4) if rows else None,
            "usage": {
                "requests": usage["requests_sum"] or 0,
                "input_tokens": usage["input_tokens_sum"] or 0,
                "output_tokens": usage["output_tokens_sum"] or 0,
            },
            "privacy": "Aggregate only; no task content, IDs, or account IDs are included.",
        }
        self.stdout.write(self.style.SUCCESS(__import__("json").dumps(result, sort_keys=True, indent=2)))
