from django.db import migrations


FREE = ["core_loop", "basic_weekly_review"]
PRO = [
    "advanced_weekly_review",
    "ai_weekly_adjustments",
    "strategy_experiments",
    "calendar_auto_schedule",
    "calendar_reconciliation",
    "adaptive_rescheduling",
    "personal_estimation_calibration",
    "advanced_execution_history",
    "historical_friction_insights",
    "advanced_ai_recommendations",
    "calendar_integration",
]


def seed_entitlements(apps, schema_editor):
    Plan = apps.get_model("billing", "Plan")
    free = Plan.objects.filter(slug="free").first()
    if free:
        free.entitlements = FREE
        free.save(update_fields=["entitlements"])
    # Keep the historical internal `plus` plan usable for existing admin grants,
    # but do not enable its checkout or alter its pricing/availability.
    plus = Plan.objects.filter(slug="plus").first()
    if plus:
        plus.entitlements = PRO
        plus.save(update_fields=["entitlements"])
    Plan.objects.get_or_create(
        slug="pro",
        defaults={
            "name": "پرو",
            "monthly_request_limit": None,
            "monthly_ai_limit": None,
            "is_active": True,
            "stripe_price_id": "",
            "stripe_annual_price_id": "",
            "currency": "",
            "monthly_price_minor": None,
            "annual_price_minor": None,
            "commercially_eligible": False,
            "entitlements": PRO,
            "sort_order": 1,
        },
    )


def clear_new_pro(apps, schema_editor):
    Plan = apps.get_model("billing", "Plan")
    # Plans may now be referenced by trial records, so intentionally preserve it.
    pro = Plan.objects.filter(slug="pro").first()
    if pro and pro.commercially_eligible:
        pro.commercially_eligible = False
        pro.currency = ""
        pro.stripe_price_id = ""
        pro.stripe_annual_price_id = ""
        pro.monthly_price_minor = None
        pro.annual_price_minor = None
        pro.save(update_fields=[
            "commercially_eligible", "currency", "stripe_price_id", "stripe_annual_price_id",
            "monthly_price_minor", "annual_price_minor",
        ])


class Migration(migrations.Migration):
    dependencies = [("billing", "0002_plan_annual_price_minor_plan_commercially_eligible_and_more")]
    operations = [migrations.RunPython(seed_entitlements, clear_new_pro)]
