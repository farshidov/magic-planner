from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from accounts.models import Profile
from graph.models import WorkItem, Workspace
from jobs.models import ProposalJob

from .api import PersonalContextCollectionView, PersonalContextDetailView
from .models import ContextFact, PersonalContext, PersonalProfile, TaskPattern


class PersonalContextApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="context-api@example.com", email="context-api@example.com"
        )
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        bind_fixture_owner(self.user)
        self.workspace = Workspace.objects.create(owner=self.user)
        self.factory = APIRequestFactory()

    def call(self, view, method, path, data=None, **kwargs):
        request = getattr(self.factory, method)(path, data=data, format="json")
        force_authenticate(request, user=self.user)
        return view(request, **kwargs)

    def test_get_returns_profile_revision_contexts_patterns_facts_and_feature_state(self):
        response = self.call(PersonalContextCollectionView.as_view(), "get", "/api/personal-context/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["revision"], 1)
        self.assertEqual(response.data["contexts"], [])
        self.assertEqual(response.data["patterns"], [])
        self.assertEqual(response.data["facts"], [])
        self.assertTrue(response.data["interview_due"])
        self.assertIn("features", response.data)

    def test_context_create_requires_current_profile_revision_and_bumps_revision(self):
        payload = {
            "expected_revision": 1,
            "context": {
                "kind": "role",
                "label": "دانشگاه",
                "definition": "درس و پروژه‌های درسی",
                "included_examples": ["تمرین"],
            },
        }
        response = self.call(PersonalContextCollectionView.as_view(), "post", "/api/personal-context/", payload)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["revision"], 2)
        self.assertEqual(response.data["context"]["label"], "دانشگاه")
        self.assertEqual(PersonalContext.objects.filter(workspace=self.workspace).count(), 1)

    def test_profile_marks_two_similar_no_match_jobs_as_exception_review(self):
        first = WorkItem.objects.create(workspace=self.workspace, title="آماده کردن گزارش فروش", okr_level=WorkItem.OKR_TASK)
        second = WorkItem.objects.create(workspace=self.workspace, title="بازبینی گزارش فروش", okr_level=WorkItem.OKR_TASK)
        for item, key in ((first, "outlier-1"), (second, "outlier-2")):
            ProposalJob.objects.create(
                workspace=self.workspace,
                requested_by=self.user,
                kind=ProposalJob.KIND_PERSONAL_AUTOFILL,
                status=ProposalJob.STATUS_SUCCEEDED,
                child_id=item.pk,
                idempotency_key=key,
                request_hash=key,
                source_revisions={},
                input_data={},
                result_data={"status": "no_match"},
                available_at=timezone.now(),
            )

        response = self.call(PersonalContextCollectionView.as_view(), "get", "/api/personal-context/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["exception_interview_due"])

    def test_profile_does_not_mark_one_outlier_or_unrelated_jobs(self):
        first = WorkItem.objects.create(workspace=self.workspace, title="آماده کردن گزارش", okr_level=WorkItem.OKR_TASK)
        second = WorkItem.objects.create(workspace=self.workspace, title="خرید نان", okr_level=WorkItem.OKR_TASK)
        for item, key in ((first, "outlier-3"), (second, "outlier-4")):
            ProposalJob.objects.create(
                workspace=self.workspace,
                requested_by=self.user,
                kind=ProposalJob.KIND_PERSONAL_AUTOFILL,
                status=ProposalJob.STATUS_SUCCEEDED,
                child_id=item.pk,
                idempotency_key=key,
                request_hash=key,
                source_revisions={},
                input_data={},
                result_data={"status": "no_match"},
                available_at=timezone.now(),
            )

        response = self.call(PersonalContextCollectionView.as_view(), "get", "/api/personal-context/")

        self.assertFalse(response.data["exception_interview_due"])

    def test_busy_only_context_discards_descriptive_details_and_linked_profile_evidence(self):
        context = PersonalContext.objects.create(
            workspace=self.workspace,
            kind="role",
            label="شغل خارج از برنامه",
            definition="جزئیات محرمانهٔ کار",
            included_examples=["مشتری الف"],
            excluded_examples=["موضوع محرمانه"],
        )
        TaskPattern.objects.create(
            workspace=self.workspace,
            context=context,
            title="کار محرمانه",
            definition="جزئیات کار",
            positive_examples=["مشتری الف"],
            defaults={"importance": 3},
            status=TaskPattern.STATUS_CONFIRMED,
        )
        ContextFact.objects.create(
            workspace=self.workspace,
            subject_id=str(context.pk),
            field_key="description",
            typed_value={"text": "جزئیات محرمانه"},
            source_kind=ContextFact.SOURCE_EXPLICIT,
        )
        PersonalProfile.objects.create(workspace=self.workspace)
        url = f"/api/personal-context/{context.pk}/"
        response = self.call(
            PersonalContextDetailView.as_view(),
            "patch",
            url,
            {
                "expected_revision": 1,
                "expected_context_revision": context.revision,
                "context": {"scope_mode": "busy_only"},
            },
            pk=context.pk,
        )

        self.assertEqual(response.status_code, 200)
        context.refresh_from_db()
        self.assertEqual(context.scope_mode, PersonalContext.SCOPE_BUSY_ONLY)
        self.assertEqual(context.definition, "")
        self.assertEqual(context.included_examples, [])
        self.assertFalse(ContextFact.objects.filter(subject_id=str(context.pk)).exists())
        pattern = TaskPattern.objects.get(context=context)
        self.assertEqual(pattern.status, TaskPattern.STATUS_ARCHIVED)
        self.assertEqual(pattern.defaults, {})

    def test_stale_profile_revision_is_rejected_without_mutating_context(self):
        context = PersonalContext.objects.create(workspace=self.workspace, kind="area", label="خانه")
        PersonalProfile.objects.create(workspace=self.workspace, revision=5)

        response = self.call(
            PersonalContextDetailView.as_view(),
            "patch",
            f"/api/personal-context/{context.pk}/",
            {
                "expected_revision": 4,
                "expected_context_revision": context.revision,
                "context": {"label": "خانه و زندگی"},
            },
            pk=context.pk,
        )

        self.assertEqual(response.status_code, 409)
        context.refresh_from_db()
        self.assertEqual(context.label, "خانه")
