import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import MOVIES, create_app


class MovieMagicFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-key",
            "DATABASE": str(Path(self.temp_dir.name) / "test.sqlite3"),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def token(self, response):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def post_form(self, path, values, page="/"):
        response = self.client.get(page)
        values["_csrf_token"] = self.token(response)
        return self.client.post(path, data=values, follow_redirects=True)

    def register(self):
        return self.post_form(
            "/register",
            {"name": "Demo User", "email": "demo@example.com", "password": "secure-pass-123"},
            page="/register",
        )

    def test_home_search_and_movie_details(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b"Starlight Run", home.data)
        self.assertEqual(self.client.get("/?q=mystery").status_code, 200)
        self.assertIn(b"Midnight in Montrose", self.client.get("/?q=mystery").data)
        self.assertNotIn(b"Starlight Run", self.client.get("/?q=mystery").data)
        self.assertEqual(self.client.get("/movies/starlight").status_code, 200)
        self.assertEqual(self.client.get("/movies/unknown").status_code, 404)

    def test_registration_login_and_logout(self):
        response = self.register()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Demo User", response.data)
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
        login = self.post_form(
            "/login", {"email": "demo@example.com", "password": "secure-pass-123"}, page="/login"
        )
        self.assertIn(b"Welcome back", login.data)
        logout = self.post_form("/logout", {}, page="/")
        self.assertIn(b"You have been logged out", logout.data)

    def test_booking_confirmation_history_and_seat_collision(self):
        self.register()
        booking = self.post_form(
            "/movies/starlight/seats",
            {"show_date": date.today().isoformat(), "seats": ["A1", "A2"]},
            page="/movies/starlight/seats",
        )
        self.assertIn(b"Booking confirmed!", booking.data)
        self.assertIn(b"A1, A2", booking.data)
        self.assertIn(b"My bookings", self.client.get("/history").data)
        available = self.client.get("/movies/starlight/seats").data
        self.assertIn(b'value="A1" disabled', available)
        self.assertIn(b'value="A2" disabled', available)
        second = self.post_form(
            "/movies/starlight/seats",
            {"show_date": date.today().isoformat(), "seats": ["A1"]},
            page="/movies/starlight/seats",
        )
        self.assertIn(b"just booked", second.data)

    def test_password_is_hashed_and_duplicate_email_is_rejected(self):
        self.register()
        user = self.app.extensions["movie_magic_helpers"]["get_user"]("demo@example.com")
        self.assertNotEqual(user["password_hash"], "secure-pass-123")
        duplicate = self.post_form(
            "/register",
            {"name": "Other", "email": "demo@example.com", "password": "secure-pass-456"},
            page="/register",
        )
        self.assertIn(b"already exists", duplicate.data)


if __name__ == "__main__":
    unittest.main()
