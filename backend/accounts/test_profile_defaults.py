from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Profile


class ProfileTimeDefaultTests(TestCase):
    """A profile created inside the request must not return string times (was a 500)."""

    def test_me_and_reminders_work_for_a_profile_created_in_the_same_request(self):
        user = get_user_model().objects.create_user(username="fresh-profile", is_staff=True)
        Profile.objects.filter(user=user).delete()
        client = APIClient()
        # Bearer token rather than force_authenticate, so the RLS middleware sees the user.
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        me = client.get("/api/auth/me/")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.data["quiet_start"], "22:00")
        self.assertEqual(me.data["morning_end"], "09:00")
        self.assertEqual(client.get("/api/reminders/").status_code, 200)
