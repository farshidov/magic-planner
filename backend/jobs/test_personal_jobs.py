from unittest.mock import patch
from workgraph.testing import bind_fixture_owner
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from graph.models import Workspace
from jobs.models import ProposalJob
from jobs.services import process_attach_job, public_job_payload


class PersonalJobTests(TestCase):
    def test_personal_handler_is_idempotent_and_does_not_require_whole_graph_snapshot(self):
        user = get_user_model().objects.create_user(username='personal-worker')
        bind_fixture_owner(user)
        workspace = Workspace.objects.create(owner=user)
        job = ProposalJob.objects.create(workspace=workspace, requested_by=user,
            kind=ProposalJob.KIND_PERSONAL_INTERVIEW, available_at=timezone.now(),
            idempotency_key='interview-event', request_hash='x', input_data={'session_id': 'identifier'}, max_attempts=1)
        with patch('interviews.services.process_interview_job', return_value={'session_id': 'identifier'}) as handler:
            self.assertEqual(process_attach_job(str(job.pk), str(workspace.pk), user.pk), 'succeeded')
            self.assertEqual(process_attach_job(str(job.pk), str(workspace.pk), user.pk), 'succeeded')
        self.assertEqual(handler.call_count, 1)
        job.refresh_from_db()
        self.assertEqual(public_job_payload(job)['result'], {'session_id': 'identifier'})
        self.assertEqual(job.input_data, {})
