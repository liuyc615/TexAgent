import unittest
from threading import Event
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import eval_service
from app.main import app, settings


class ServiceTests(unittest.TestCase):
    def test_compose_api_has_no_embedded_consumer(self):
        with patch.object(settings, "eval_embedded", False), patch("app.main.Thread") as thread:
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/v1/health/live").status_code, 200)
            thread.assert_not_called()

    def test_local_api_still_runs_embedded_consumer(self):
        with patch.object(settings, "eval_embedded", True), patch("app.main.Thread") as thread, \
                patch("app.main.wake"):
            with TestClient(app):
                thread.return_value.start.assert_called_once()
            thread.return_value.join.assert_called_once()

    def test_separate_roles_and_stop_after_current_job(self):
        for role in ("worker", "scheduler"):
            with self.subTest(role=role), patch.object(eval_service, "process_one") as job, \
                    patch.object(eval_service, "tick") as tick, \
                    patch.object(eval_service, "HEARTBEAT") as heartbeat:
                stop = Event()
                action, other = (job, tick) if role == "worker" else (tick, job)
                action.side_effect = stop.set
                eval_service.serve(role, stop)
                action.assert_called_once()
                other.assert_not_called()
                heartbeat.touch.assert_called_once()

    def test_queue_error_backs_off_without_marking_ready(self):
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with patch.object(eval_service, "process_one", side_effect=RuntimeError), \
                patch.object(eval_service, "HEARTBEAT") as heartbeat, \
                self.assertLogs(eval_service.log, "WARNING"):
            eval_service.serve("worker", stop)
        heartbeat.touch.assert_not_called()
        stop.wait.assert_called_once_with(5)
