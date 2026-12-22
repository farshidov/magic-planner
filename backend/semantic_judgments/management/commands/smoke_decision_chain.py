import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.test.utils import override_settings
from django.utils import timezone

from ai.proposals import link_draft_decisions, propose_json
from billing.models import AiUsageEvent
from graph.models import Draft, Workspace
from jobs.services import database_context


class Command(BaseCommand):
    help = "Explicitly smoke-test Luna to Jev using synthetic data in a new fixture workspace; never applies a Draft."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true")

    def handle(self, *args, **options):
        if not options["live"]:
            raise CommandError("No provider call made. Use --live with a disposable database to test the paid providers.")
        if not settings.OPENAI_API_KEY or not settings.TYPESAFE_API_KEY:
            raise CommandError("Both server-side provider keys are required. No provider call made.")
        suffix = uuid.uuid4().hex[:12]
        with database_context(staff=True):
            user = get_user_model().objects.create_user(username=f"ai-smoke-{suffix}")
            workspace = Workspace.objects.create(owner=user, name="Synthetic AI smoke")
        with database_context(user_id=user.pk), override_settings(DECISION_REGISTRY_JEV_ENABLED=True, DECISION_REGISTRY_SHADOW=True):
            candidate = propose_json(
                workspace=workspace, decision_key="coach_high_level",
                observed={"title": "تهیه گزارش فروش این هفته برای بازبینی نتایج", "language": "fa"},
                explicit={"title": "تهیه گزارش فروش این هفته برای بازبینی نتایج"},
                messages=[{"role": "system", "content": "Return a short Persian JSON object with suggested_title and reasoning. Preserve the user's request. No IDs, dates, actual status or current progress."}],
                validator=lambda row: {"suggested_title": str(row["suggested_title"])[:300], "reasoning": str(row.get("reasoning") or "")[:500]},
                effort="low", reserve_first=True,
            )
            draft = Draft.objects.create(workspace=workspace, kind="coach", payload=candidate, expires_at=timezone.now() + timedelta(minutes=30))
            link_draft_decisions(draft)
            receipts = list(AiUsageEvent.objects.filter(workspace=workspace).values(
                "provider", "service", "model", "requested_model", "request_id", "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens", "cost_microusd", "status", "error_code",
            ))
            self.stdout.write(json.dumps({
                "workspace_id": str(workspace.pk), "draft_id": str(draft.pk), "applied": False,
                "decision": draft.validation.get("decision"), "receipts": receipts,
            }, ensure_ascii=False, indent=2))
