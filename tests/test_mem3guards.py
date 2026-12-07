import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import mem2dashboard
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
        self.sample_gates = [
            {
                "gate_id": 1,
                "gate_name": "Gate 1",
                "guards": [
                    {"name": "Arun", "email": "arun@example.com"},
                    {"name": "Bala", "email": "bala@example.com"},
                ],
            },
            {
                "gate_id": 2,
                "gate_name": "Gate 2",
                "guards": [
                    {"name": "Chitra", "email": "chitra@example.com"},
                ],
            },
        ]

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_email_and_gate_validation(self):
        self.assertTrue(mem3guards.is_valid_email("guard1@domain.com"))
        self.assertFalse(mem3guards.is_valid_email("not-an-email"))
        self.assertFalse(mem3guards.is_valid_email(""))

        ok, err = mem3guards.validate_guard("", "a@b.com", "Gate 1 - Guard 1")
        self.assertFalse(ok)
        self.assertIn("Gate 1 - Guard 1", err)

        ok, errors = mem3guards.validate_gates([])
        self.assertFalse(ok)
        self.assertIn("At least 1 gate", errors[0])

        ok, errors = mem3guards.validate_gates(self.sample_gates)
        self.assertTrue(ok)
        self.assertEqual(errors, [])

    def test_save_and_load_gates_and_guards_json(self):
        payload = mem3guards.save_gates(self.sample_gates, path=self.guards_path)
        self.assertTrue(os.path.exists(self.guards_path))
        self.assertEqual(payload["total_gates"], 2)
        self.assertEqual(payload["total_guards"], 3)

        loaded_gates = mem3guards.load_gates(self.guards_path)
        self.assertEqual(len(loaded_gates), 2)
        self.assertEqual(loaded_gates[0]["gate_name"], "Gate 1")
        self.assertEqual(loaded_gates[0]["guard_count"], 2)
        self.assertEqual(loaded_gates[1]["guard_count"], 1)
        self.assertEqual(loaded_gates[1]["guards"][0]["name"], "Chitra")

        loaded_flat = mem3guards.load_guards(self.guards_path)
        self.assertEqual(len(loaded_flat), 3)
        self.assertEqual(loaded_flat[0]["gate_id"], 1)
        self.assertEqual(loaded_flat[2]["gate_id"], 2)
        self.assertFalse(loaded_flat[0]["email_sent"])

        emails = mem3guards.get_guard_emails(self.guards_path)
        self.assertEqual(
            emails,
            ["arun@example.com", "bala@example.com", "chitra@example.com"],
        )

    def test_update_email_status_syncs_gates_guards_and_dashboard(self):
        mem3guards.save_gates(self.sample_gates, path=self.guards_path)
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
        self.assertIn("3 guard(s)", status["message"])
        self.assertIn("10:32:05", status["message"])
        self.assertEqual(dash.last_status_text, status["message"])
        self.assertEqual(dash.email_lbl.fg, mem3guards.COLORS["green"])

        loaded_flat = mem3guards.load_guards(self.guards_path)
        self.assertTrue(all(g["email_sent"] for g in loaded_flat))
        self.assertEqual(loaded_flat[0]["last_sent_at"], "10:32:05")

        loaded_gates = mem3guards.load_gates(self.guards_path)
        self.assertTrue(all(g["email_sent"] for gate in loaded_gates for g in gate["guards"]))

        with open(self.status_path, "r", encoding="utf-8") as f:
            disk_status = json.load(f)
        self.assertEqual(disk_status["crowd_status"], "OVERCROWDED")

    def test_smtp_alert_contains_requested_fields_and_all_guard_recipients(self):
        recipients = [
            "guard1@example.com",
            "guard2@example.com",
            "guard3@example.com",
            "guard4@example.com",
        ]
        smtp_client = mock.MagicMock()
        smtp_context = mock.MagicMock()
        smtp_context.__enter__.return_value = smtp_client
        smtp_context.__exit__.return_value = False
        config = {
            "host": "smtp.example.com",
            "port": 587,
            "sender": "alerts@example.com",
            "username": "alerts@example.com",
            "password": "test-password",
            "use_tls": True,
        }

        with mock.patch.object(mem3guards.smtplib, "SMTP", return_value=smtp_context):
            result = mem3guards.send_guard_alert_email(
                recipients,
                "NEAR CAPACITY",
                75,
                100,
                75.0,
                config=config,
            )

        email = smtp_client.send_message.call_args.args[0]
        self.assertEqual(result, recipients)
        self.assertEqual(email["To"], ", ".join(recipients))
        for field in (
            "Total Count: 75",
            "Max Capacity: 100",
            "Occupancy %: 75.0%",
            "Status: NEAR CAPACITY",
            "Action: Stop Entry",
        ):
            self.assertIn(field, email.get_content())

    def test_automatic_alert_triggers_near_capacity_and_observes_cooldown(self):
        mem3guards.save_gates(self.sample_gates, path=self.guards_path)
        thread_factory = mock.Mock()
        thread_factory.return_value.start.side_effect = (
            lambda: thread_factory.call_args.kwargs["target"]()
        )
        with mock.patch.object(
            mem3guards,
            "load_smtp_config",
            return_value={
                "host": "smtp.example.com",
                "sender": "alerts@example.com",
                "password": "test-password",
            },
        ), mock.patch.object(mem3guards, "send_guard_alert_email") as send_alert, \
             mock.patch.object(mem3guards, "update_email_status"), \
             mock.patch.object(mem3guards.threading, "Thread", thread_factory):
            for count, expected_status in ((75, "NEAR CAPACITY"), (100, "OVERCROWDED")):
                dashboard = mock.Mock()
                dashboard.count = count
                dashboard.max_capacity = 100
                dashboard.root.after.side_effect = lambda _delay, callback: callback()

                panel = mem3guards.GuardEmailStatusPanel.__new__(
                    mem3guards.GuardEmailStatusPanel
                )
                panel.dashboard = dashboard
                panel.guards_path = self.guards_path
                panel.status_path = self.status_path
                panel._alert_in_progress = False
                panel._last_alert_attempt = 0.0
                panel._last_crowd_status = None

                panel._check_and_send_crowd_alert()
                panel._check_and_send_crowd_alert()

        self.assertEqual(send_alert.call_count, 2)
        self.assertEqual(
            [call.args[1] for call in send_alert.call_args_list],
            ["NEAR CAPACITY", "OVERCROWDED"],
        )
        self.assertEqual(
            [call.args[4] for call in send_alert.call_args_list],
            [75.0, 100.0],
        )

    def test_smtp_password_is_not_written_to_configuration_file(self):
        config_path = os.path.join(self.tmpdir.name, "smtp_config.json")
        config = {
            "host": "smtp.example.com",
            "port": 587,
            "sender": "alerts@example.com",
            "username": "alerts@example.com",
            "password": "secret-password",
            "use_tls": True,
        }

        with mock.patch.dict(os.environ, {"SMTP_PASSWORD": ""}):
            mem3guards.save_smtp_config(config, path=config_path)
            with open(config_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertNotIn("password", saved)
            self.assertEqual(os.environ["SMTP_PASSWORD"], "secret-password")

    def test_cooldown_preserves_previous_sent_flag(self):
        mem3guards.save_gates(self.sample_gates, path=self.guards_path)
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
        loaded_gates = mem3guards.load_gates(self.guards_path)
        self.assertTrue(all(g["email_sent"] for gate in loaded_gates for g in gate["guards"]))
        self.assertEqual(
            loaded_gates[0]["guards"][0]["last_email_status"],
            "Cooldown (10:31:00)",
        )

    def test_validate_media_file_and_monitor_status(self):
        ok, err = mem3guards.validate_media_file("")
        self.assertFalse(ok)
        self.assertIn("select", err.lower())

        missing = os.path.join(self.tmpdir.name, "missing.mp4")
        ok, err = mem3guards.validate_media_file(missing)
        self.assertFalse(ok)
        self.assertIn("not found", err.lower())

        bad_ext = os.path.join(self.tmpdir.name, "notes.txt")
        with open(bad_ext, "w", encoding="utf-8") as f:
            f.write("hello")
        ok, err = mem3guards.validate_media_file(bad_ext)
        self.assertFalse(ok)
        self.assertIn("unsupported", err.lower())

        empty_vid = os.path.join(self.tmpdir.name, "empty.mp4")
        with open(empty_vid, "wb"):
            pass
        ok, err = mem3guards.validate_media_file(empty_vid)
        self.assertFalse(ok)
        self.assertIn("empty", err.lower())

        good_vid = os.path.join(self.tmpdir.name, "crowd.mp4")
        with open(good_vid, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42")
        ok, err = mem3guards.validate_media_file(good_vid)
        self.assertTrue(ok)
        self.assertEqual(err, "")

        # Missing phase1 script returns None cleanly
        handle = mem3guards.start_crowd_monitoring(
            good_vid,
            phase1_script=os.path.join(self.tmpdir.name, "nonexistent.py"),
        )
        self.assertIsNone(handle)

        # Default monitor status when file does not exist
        status = mem3guards.load_monitor_status(
            os.path.join(self.tmpdir.name, "monitor_status.json")
        )
        self.assertEqual(status["state"], "IDLE")

    def test_launch_app_creates_dashboard_before_starting_mem1(self):
        good_vid = os.path.join(self.tmpdir.name, "crowd.mp4")
        with open(good_vid, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42")
        fake_phase1 = os.path.join(self.tmpdir.name, "phase1_crowd_monitor.py")
        with open(fake_phase1, "w", encoding="utf-8") as f:
            f.write("# stub\n")

        events = []

        class FakeMode:
            def __init__(self):
                self.value = "Live (live_count.txt)"

            def set(self, val):
                self.value = val

            def get(self):
                return self.value

        class FakeRoot:
            def __init__(self):
                events.append("tk_root")
                self.after_callbacks = []
                self.protocols = {}
                self.destroyed = False

            def update_idletasks(self):
                events.append("update_idletasks")

            def deiconify(self):
                events.append("deiconify")

            def lift(self):
                events.append("lift")

            def after(self, delay_ms, fn):
                events.append(("after", delay_ms))
                self.after_callbacks.append(fn)

            def protocol(self, name, fn):
                self.protocols[name] = fn

            def mainloop(self):
                events.append("mainloop_enter")
                for fn in list(self.after_callbacks):
                    fn()
                if "WM_DELETE_WINDOW" in self.protocols:
                    self.protocols["WM_DELETE_WINDOW"]()

            def destroy(self):
                self.destroyed = True
                events.append("root_destroy")

        class FakeDashboard:
            def __init__(self, root, count_provider=None, capacity_provider=None):
                self.root = root
                self.mode = FakeMode()
                events.append("dashboard_init")

        class FakePanel:
            def __init__(self):
                self.handle = None

            def set_monitor_handle(self, handle):
                self.handle = handle
                events.append("panel_set_handle")

        class FakeHandle:
            def __init__(self):
                self.proc = type("Proc", (), {"pid": 1234})()
                self.terminated = False

            def terminate(self):
                self.terminated = True
                events.append("handle_terminate")

        fake_panel = FakePanel()
        fake_handle = FakeHandle()

        def fake_attach(*args, **kwargs):
            events.append("attach_panel")
            return fake_panel

        def fake_start_monitor(path, **kwargs):
            events.append(("start_monitor", path))
            return fake_handle

        with mock.patch.object(mem3guards, "Dashboard", FakeDashboard), \
             mock.patch.object(mem3guards.tk, "Tk", FakeRoot), \
             mock.patch.object(
                 mem3guards,
                 "run_guards_registration",
                 return_value={"mode": "video", "video_path": good_vid, "guards": [], "gates": []},
             ), \
             mock.patch.object(mem3guards, "attach_email_status_to_dashboard", side_effect=fake_attach), \
             mock.patch.object(mem3guards, "start_crowd_monitoring", side_effect=fake_start_monitor):
            dash = mem3guards.launch_app(
                guards_path=self.guards_path,
                status_path=self.status_path,
                monitor_status_path=os.path.join(self.tmpdir.name, "monitor_status.json"),
                live_count_path=os.path.join(self.tmpdir.name, "live_count.txt"),
                phase1_script=fake_phase1,
            )

        self.assertIsNotNone(dash)
        self.assertTrue(dash.root.destroyed)
        self.assertTrue(fake_handle.terminated)
        self.assertIs(fake_panel.handle, fake_handle)

        # Verify exact non-blocking sequence: Dashboard & panel before geometry realization & MEM 1
        self.assertLess(events.index("dashboard_init"), events.index("attach_panel"))
        self.assertLess(events.index("attach_panel"), events.index("update_idletasks"))
        self.assertLess(events.index("update_idletasks"), events.index("deiconify"))
        self.assertLess(events.index("deiconify"), events.index("lift"))
        self.assertLess(events.index("lift"), events.index("mainloop_enter"))
        self.assertLess(events.index("mainloop_enter"), events.index(("start_monitor", good_vid)))
        self.assertLess(events.index(("start_monitor", good_vid)), events.index("panel_set_handle"))
        self.assertLess(events.index("panel_set_handle"), events.index("handle_terminate"))
        self.assertLess(events.index("handle_terminate"), events.index("root_destroy"))

    def test_launch_app_simulation_mode_skips_mem1(self):
        class FakeMode:
            def __init__(self):
                self.value = "Live (live_count.txt)"

            def set(self, val):
                self.value = val

        class FakeRoot:
            def __init__(self):
                self.protocols = {}

            def update_idletasks(self):
                pass

            def deiconify(self):
                pass

            def lift(self):
                pass

            def after(self, _ms, _fn):
                raise AssertionError("Should not schedule MEM 1 in simulation mode")

            def protocol(self, name, fn):
                self.protocols[name] = fn

            def mainloop(self):
                self.protocols["WM_DELETE_WINDOW"]()

            def destroy(self):
                pass

        class FakeDashboard:
            def __init__(self, root, **_kwargs):
                self.root = root
                self.mode = FakeMode()

        with mock.patch.object(mem3guards, "Dashboard", FakeDashboard), \
             mock.patch.object(mem3guards.tk, "Tk", FakeRoot), \
             mock.patch.object(
                 mem3guards,
                 "run_guards_registration",
                 return_value={"mode": "simulation", "video_path": "", "guards": [], "gates": []},
             ), \
             mock.patch.object(mem3guards, "attach_email_status_to_dashboard", return_value=mock.Mock()), \
             mock.patch.object(mem3guards, "start_crowd_monitoring") as mock_start:
            dash = mem3guards.launch_app(
                guards_path=self.guards_path,
                status_path=self.status_path,
                phase1_script=os.path.join(self.tmpdir.name, "missing.py"),
            )

        self.assertEqual(dash.mode.value, "Simulation (demo)")
        mock_start.assert_not_called()

    def test_launch_app_cancelled_registration_returns_none(self):
        with mock.patch.object(mem3guards, "Dashboard", object()), \
             mock.patch.object(mem3guards, "run_guards_registration", return_value=None):
            self.assertIsNone(mem3guards.launch_app())

    def test_dashboard_tick_reschedules_after_transient_exception(self):
        class FakeRoot:
            def __init__(self):
                self.scheduled = []

            def after(self, delay_ms, fn):
                self.scheduled.append((delay_ms, fn))

        dash = mem2dashboard.Dashboard.__new__(mem2dashboard.Dashboard)
        dash.root = FakeRoot()
        dash.count_provider = None
        dash.src_note = DummyLabel()
        dash.flash = True

        calls = {"n": 0}
        updated = []

        def flaky_get_count():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient read error")
            return 14

        dash._get_count = flaky_get_count
        dash.update = lambda val: updated.append(val)

        with self.assertLogs("mem2dashboard", level="ERROR"):
            dash._tick()
        self.assertEqual(len(dash.root.scheduled), 1)
        self.assertEqual(dash.root.scheduled[0][0], mem2dashboard.REFRESH_MS)

        # Next scheduled tick succeeds normally
        dash._tick()
        self.assertEqual(updated, [14])
        self.assertEqual(len(dash.root.scheduled), 2)

    @staticmethod
    def _import_phase1_for_test():
        if "phase1_crowd_monitor" in sys.modules:
            return sys.modules["phase1_crowd_monitor"]
        stubs = {}
        if "cv2" not in sys.modules:
            cv2_stub = types.ModuleType("cv2")
            cv2_stub.pointPolygonTest = lambda *_a, **_k: 1
            stubs["cv2"] = cv2_stub
        if "numpy" not in sys.modules:
            stubs["numpy"] = types.ModuleType("numpy")
        with mock.patch.dict(sys.modules, stubs):
            import phase1_crowd_monitor
        return phase1_crowd_monitor

    def test_phase1_finalize_retains_final_count_and_stops_worker(self):
        phase1 = self._import_phase1_for_test()
        live_count_path = os.path.join(self.tmpdir.name, "live_count.txt")
        events = []
        detect_started = threading.Event()
        allow_detect_finish = threading.Event()

        class FakeFrame:
            size = 12
            shape = (10, 10, 3)

            def copy(self):
                return self

        class SlowDetector:
            def detect(self, _frame):
                detect_started.set()
                allow_detect_finish.wait(timeout=2.0)
                return []  # Would produce 0 if allowed to overwrite after stop()

        with mock.patch.object(phase1, "_count_people_from_boxes", return_value=(0, [])):
            worker = phase1._AsyncDetectionWorker(
                SlowDetector(),
                room_poly=None,
                display_shape=(10, 10, 3),
                initial_boxes=[(0, 0, 5, 5)],
                initial_count=56,
                live_count_path=live_count_path,
            )
            phase1._write_dashboard_value(live_count_path, "56\n")
            worker.submit(FakeFrame())
            self.assertTrue(detect_started.wait(timeout=1.0))

            # Release delayed inference after stop_timeout expires
            threading.Timer(0.12, allow_detect_finish.set).start()

            def record_status(state, message="", **extra):
                events.append((state, message, extra))

            final_count = phase1._finalize_video_monitoring(
                worker,
                "crowd.mp4",
                frames=219,
                peak=56,
                live_count_path=live_count_path,
                status_writer=record_status,
                stop_timeout=0.03,
            )

        time.sleep(0.15)
        self.assertEqual(final_count, 56)
        with open(live_count_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "56")
        self.assertEqual(events[0][0], "COMPLETED")
        self.assertEqual(events[0][2]["last_valid_count"], 56)
        self.assertEqual(events[0][2]["actual_final_frame_count"], 56)
        self.assertEqual(events[0][2]["peak"], 56)

    def test_phase1_finalize_prefers_main_loop_count_over_zero_worker_count(self):
        phase1 = self._import_phase1_for_test()
        live_count_path = os.path.join(self.tmpdir.name, "live_count.txt")
        events = []
        detect_started = threading.Event()
        allow_detect_finish = threading.Event()

        class FakeFrame:
            size = 12
            shape = (10, 10, 3)

            def copy(self):
                return self

        class SlowZeroDetector:
            def detect(self, _frame):
                detect_started.set()
                allow_detect_finish.wait(timeout=2.0)
                return []

        with mock.patch.object(phase1, "_count_people_from_boxes", return_value=(0, [])):
            worker = phase1._AsyncDetectionWorker(
                SlowZeroDetector(),
                room_poly=None,
                display_shape=(10, 10, 3),
                initial_boxes=[],
                initial_count=0,
                live_count_path=live_count_path,
            )
            phase1._write_dashboard_value(live_count_path, "42\n")
            worker.submit(FakeFrame())
            self.assertTrue(detect_started.wait(timeout=1.0))

            # Release delayed inference after stop_timeout expires; main-loop count 42 persists
            threading.Timer(0.12, allow_detect_finish.set).start()

            def record_status(state, message="", **extra):
                events.append((state, message, extra))

            final_count = phase1._finalize_video_monitoring(
                worker,
                "crowd.mp4",
                frames=219,
                peak=56,
                final_count=42,
                live_count_path=live_count_path,
                status_writer=record_status,
                stop_timeout=0.03,
            )

        # Wait past delayed inference completion to verify it cannot overwrite live_count.txt
        time.sleep(0.15)
        self.assertEqual(final_count, 42)
        self.assertNotEqual(final_count, 56)
        with open(live_count_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "42")
        self.assertEqual(events[0][0], "COMPLETED")
        self.assertEqual(events[0][2]["last_valid_count"], 42)
        self.assertEqual(events[0][2]["actual_final_frame_count"], 42)
        self.assertEqual(events[0][2]["peak"], 56)

    def test_phase1_write_dashboard_value_retries_permission_error(self):
        phase1 = self._import_phase1_for_test()
        target = os.path.join(self.tmpdir.name, "live_count.txt")
        real_replace = os.replace
        attempts = {"n": 0}

        def flaky_replace(src, dst):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise PermissionError("simulated Windows lock")
            return real_replace(src, dst)

        with mock.patch.object(phase1.os, "replace", side_effect=flaky_replace), \
             mock.patch.object(phase1.time, "sleep"):
            phase1._write_dashboard_value(target, "27\n")

        self.assertEqual(attempts["n"], 3)
        with open(target, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "27")

    def test_phase1_worker_drains_pending_frame_before_shutdown(self):
        phase1 = self._import_phase1_for_test()
        live_count_path = os.path.join(self.tmpdir.name, "live_count.txt")
        events = []
        inflight_started = threading.Event()
        allow_inflight_finish = threading.Event()

        class FakeFrame:
            size = 12
            shape = (10, 10, 3)

            def __init__(self, tag):
                self.tag = tag

            def copy(self):
                return self

        class OrderedDetector:
            def detect(self, frame):
                if frame.tag == "inflight":
                    inflight_started.set()
                    allow_inflight_finish.wait(timeout=1.0)
                    return [("box",)] * 18
                time.sleep(0.02)
                return [("box",)] * 29

        def fake_count_boxes(boxes, *_args):
            return len(boxes), []

        with mock.patch.object(phase1, "_count_people_from_boxes", side_effect=fake_count_boxes):
            worker = phase1._AsyncDetectionWorker(
                OrderedDetector(),
                room_poly=None,
                display_shape=(10, 10, 3),
                initial_boxes=[],
                initial_count=0,
                live_count_path=live_count_path,
            )
            # Frame 1 starts in-flight; frame 2 sits in _pending_frame when EOF hits
            worker.submit(FakeFrame("inflight"))
            self.assertTrue(inflight_started.wait(timeout=1.0))
            worker.submit(FakeFrame("final_pending"))
            threading.Timer(0.03, allow_inflight_finish.set).start()

            def record_status(state, message="", **extra):
                events.append((state, message, extra))

            final_count = phase1._finalize_video_monitoring(
                worker,
                "crowd.mp4",
                frames=219,
                peak=56,
                final_count=18,
                live_count_path=live_count_path,
                status_writer=record_status,
                stop_timeout=2.0,
            )

        self.assertEqual(final_count, 29)
        self.assertNotEqual(final_count, 56)
        with open(live_count_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "29")
        self.assertEqual(events[0][0], "COMPLETED")
        self.assertEqual(events[0][2]["last_valid_count"], 29)
        self.assertEqual(events[0][2]["actual_final_frame_count"], 29)
        self.assertEqual(events[0][2]["peak"], 56)

    def test_phase1_retains_last_nonzero_count_when_final_frame_is_zero(self):
        phase1 = self._import_phase1_for_test()
        live_count_path = os.path.join(self.tmpdir.name, "live_count.txt")
        events = []

        class FakeFrame:
            size = 12
            shape = (10, 10, 3)

            def __init__(self, tag):
                self.tag = tag

            def copy(self):
                return self

        valid_seen = threading.Event()

        class DropToZeroFinalDetector:
            def detect(self, frame):
                if frame.tag == "valid_crowd":
                    valid_seen.set()
                    return [("box",)] * 34
                return []  # Final frame returns 0 raw boxes

        with mock.patch.object(
            phase1,
            "_count_people_from_boxes",
            side_effect=lambda boxes, *_args: (len(boxes), []),
        ):
            worker = phase1._AsyncDetectionWorker(
                DropToZeroFinalDetector(),
                room_poly=None,
                display_shape=(10, 10, 3),
                initial_boxes=[],
                initial_count=0,
                live_count_path=live_count_path,
            )
            worker.submit(FakeFrame("valid_crowd"))
            self.assertTrue(valid_seen.wait(timeout=1.0))
            deadline = time.monotonic() + 1.0
            while worker.completed_detections < 1 and time.monotonic() < deadline:
                time.sleep(0.005)
            worker.submit(FakeFrame("final_zero"))

            def record_status(state, message="", **extra):
                events.append((state, message, extra))

            displayed_count = phase1._finalize_video_monitoring(
                worker,
                "crowd.mp4",
                frames=219,
                peak=56,
                final_count=0,
                last_nonzero_count=34,
                live_count_path=live_count_path,
                status_writer=record_status,
                stop_timeout=2.0,
            )

        self.assertEqual(displayed_count, 34)
        self.assertNotEqual(displayed_count, 56)
        with open(live_count_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "34")
        self.assertEqual(events[0][0], "COMPLETED")
        self.assertEqual(events[0][2]["last_valid_count"], 34)
        self.assertEqual(events[0][2]["actual_final_frame_count"], 0)
        self.assertNotIn("count", events[0][2])

    def test_phase1_completed_frame_renders_last_detected_count_and_controls(self):
        phase1 = self._import_phase1_for_test()
        drawn_texts = []

        class FakeCanvasFrame:
            shape = (540, 960, 3)

            def copy(self):
                return self

        fake_cv2 = types.SimpleNamespace(
            FONT_HERSHEY_SIMPLEX=0,
            LINE_AA=16,
            rectangle=lambda *_args, **_kwargs: None,
            putText=lambda _img, text, *_args, **_kwargs: drawn_texts.append(text),
        )

        with mock.patch.object(phase1, "cv2", fake_cv2):
            phase1._build_completed_frame(
                FakeCanvasFrame(),
                last_valid_count=34,
                actual_final_count=0,
                length=10,
                width=8,
                area=80.0,
                per_person=2,
                capacity=40,
            )

        joined = "\n".join(drawn_texts)
        self.assertIn("LAST DETECTED COUNT: 34", joined)
        self.assertIn("Actual final-frame count: 0", joined)
        self.assertIn("VIDEO COMPLETED - Press R to Replay or Q / Esc to Close", joined)
        self.assertNotIn("CURRENT COUNT", joined)


if __name__ == "__main__":
    unittest.main()
