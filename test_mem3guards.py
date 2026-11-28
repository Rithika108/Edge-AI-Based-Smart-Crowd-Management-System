import json
import os
import tempfile
import unittest

import mem3guards


class DummyLabel:
    def __init__(self):
        self.text = ""
        self.fg = None

    def config(self, **kwargs):
        if "text" in kwargs:
            self.text = kwargs["text"]
        if "fg" in kwargs:
            self.fg = kwargs["fg"]


class DummyDashboard:
    def __init__(self):
        self.email_lbl = DummyLabel()
        self.last_status_text = None

    def set_email_status(self, text):
        self.last_status_text = text
        self.email_lbl.config(text="Email Status: " + text)


class Mem3GuardsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.guards_path = os.path.join(self.tmpdir.name, "guards.json")
        self.status_path = os.path.join(self.tmpdir.name, "email_status.json")
        self.sample_guards = [
            {"name": "Arun", "email": "arun@example.com"},
            {"name": "Bala", "email": "bala@example.com"},
            {"name": "Chitra", "email": "chitra@example.com"},
            {"name": "Divya", "email": "divya@example.com"},
        ]

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_email_and_guard_validation(self):
        self.assertTrue(mem3guards.is_valid_email("guard1@domain.com"))
        self.assertFalse(mem3guards.is_valid_email("not-an-email"))
        self.assertFalse(mem3guards.is_valid_email(""))

        ok, err = mem3guards.validate_guard("", "a@b.com", 1)
        self.assertFalse(ok)
        self.assertIn("Guard 1", err)

        ok, errors = mem3guards.validate_all_guards(self.sample_guards[:3])
        self.assertFalse(ok)
        self.assertIn("Exactly 4 guards", errors[0])

        ok, errors = mem3guards.validate_all_guards(self.sample_guards)
        self.assertTrue(ok)
        self.assertEqual(errors, [])

    def test_save_and_load_guards_json(self):
        payload = mem3guards.save_guards(self.sample_guards, path=self.guards_path)
        self.assertTrue(os.path.exists(self.guards_path))
        self.assertEqual(len(payload["guards"]), 4)

        loaded = mem3guards.load_guards(self.guards_path)
        self.assertEqual(len(loaded), 4)
        self.assertEqual(loaded[0]["id"], 1)
        self.assertEqual(loaded[0]["name"], "Arun")
        self.assertEqual(loaded[0]["email"], "arun@example.com")
        self.assertFalse(loaded[0]["email_sent"])

        emails = mem3guards.get_guard_emails(self.guards_path)
        self.assertEqual(
            emails,
            [
                "arun@example.com",
                "bala@example.com",
                "chitra@example.com",
                "divya@example.com",
            ],
        )

    def test_update_email_status_updates_dashboard_and_json(self):
        mem3guards.save_guards(self.sample_guards, path=self.guards_path)
        dash = DummyDashboard()

        status = mem3guards.update_email_status(
            dash,
            sent=True,
            crowd_status="OVERCROWDED",
            timestamp="10:32:05",
            status_path=self.status_path,
            guards_path=self.guards_path,
        )

        self.assertTrue(status["sent"])
        self.assertEqual(status["state"], "SENT")
        self.assertIn("4 guard(s)", status["message"])
        self.assertIn("10:32:05", status["message"])
        self.assertEqual(dash.last_status_text, status["message"])
        self.assertEqual(dash.email_lbl.fg, mem3guards.COLORS["green"])

        loaded = mem3guards.load_guards(self.guards_path)
        self.assertTrue(all(g["email_sent"] for g in loaded))
        self.assertEqual(loaded[0]["last_sent_at"], "10:32:05")

        with open(self.status_path, "r", encoding="utf-8") as f:
            disk_status = json.load(f)
        self.assertEqual(disk_status["crowd_status"], "OVERCROWDED")

    def test_cooldown_preserves_previous_sent_flag(self):
        mem3guards.save_guards(self.sample_guards, path=self.guards_path)
        mem3guards.update_email_status(
            sent=True,
            timestamp="10:30:00",
            status_path=self.status_path,
            guards_path=self.guards_path,
        )
        cooldown = mem3guards.update_email_status(
            sent=False,
            state="COOLDOWN",
            timestamp="10:31:00",
            status_path=self.status_path,
            guards_path=self.guards_path,
        )
        self.assertEqual(cooldown["state"], "COOLDOWN")
        loaded = mem3guards.load_guards(self.guards_path)
        self.assertTrue(all(g["email_sent"] for g in loaded))
        self.assertEqual(loaded[0]["last_email_status"], "Cooldown (10:31:00)")


if __name__ == "__main__":
    unittest.main()
