from django.test import TestCase
from django.urls import reverse

from .models import CustomUser


class TrainerPasswordChangeTests(TestCase):

    NEW_PASSWORD = "Fresh-Pass-2026!"

    def setUp(self):
        self.admin = CustomUser.objects.create_user(
            username="admin1", password="old-admin-pw", role="ADMIN", phone="9100000001"
        )
        self.trainer = CustomUser.objects.create_user(
            username="trainer1", password="old-trainer-pw", role="TRAINER",
            phone="9100000002", first_name="Tina", last_name="Trainer",
        )
        self.url = reverse("accounts:trainer_password", args=[self.trainer.pk])

    def _post(self, p1, p2=None):
        return self.client.post(self.url, {
            "new_password1": p1,
            "new_password2": p2 if p2 is not None else p1,
        })

    def test_admin_can_set_trainer_password(self):
        self.client.force_login(self.admin)
        resp = self._post(self.NEW_PASSWORD)
        self.assertRedirects(resp, reverse("accounts:trainer_detail", args=[self.trainer.pk]))
        self.trainer.refresh_from_db()
        self.assertTrue(self.trainer.check_password(self.NEW_PASSWORD))

        # The trainer can now log in with the new password.
        self.client.logout()
        self.assertTrue(self.client.login(username="trainer1", password=self.NEW_PASSWORD))

    def test_mismatched_passwords_rejected(self):
        self.client.force_login(self.admin)
        resp = self._post(self.NEW_PASSWORD, "something-else-2026")
        self.assertEqual(resp.status_code, 200)
        self.trainer.refresh_from_db()
        self.assertTrue(self.trainer.check_password("old-trainer-pw"))

    def test_weak_password_rejected(self):
        self.client.force_login(self.admin)
        resp = self._post("12345")
        self.assertEqual(resp.status_code, 200)
        self.trainer.refresh_from_db()
        self.assertTrue(self.trainer.check_password("old-trainer-pw"))

    def test_trainer_cannot_use_admin_password_page(self):
        other = CustomUser.objects.create_user(
            username="trainer2", password="x", role="TRAINER", phone="9100000003"
        )
        self.client.force_login(other)
        resp = self._post(self.NEW_PASSWORD)
        self.assertEqual(resp.status_code, 403)
        self.trainer.refresh_from_db()
        self.assertTrue(self.trainer.check_password("old-trainer-pw"))

    def test_cannot_target_admin_account(self):
        self.client.force_login(self.admin)
        url = reverse("accounts:trainer_password", args=[self.admin.pk])
        resp = self.client.post(url, {
            "new_password1": self.NEW_PASSWORD,
            "new_password2": self.NEW_PASSWORD,
        })
        self.assertEqual(resp.status_code, 404)

    def test_pages_show_change_password_link(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), "Set New Password for Tina Trainer")
        detail = self.client.get(reverse("accounts:trainer_detail", args=[self.trainer.pk]))
        self.assertContains(detail, self.url)
        listing = self.client.get(reverse("accounts:trainer_list"))
        self.assertContains(listing, self.url)
