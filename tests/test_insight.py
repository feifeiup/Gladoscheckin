import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import insight
import monitor

KEY = "scx-42-" + "x" * 24
NOW = datetime(2026, 12, 16, 7, 17, tzinfo=insight.BEIJING)


def response(score=120):
    labels = ["< 90", "90–94", "95–99", "100–109", "110–130", "> 130"]
    return {"code": 0, "data": {
        "current": {"score": score}, "ready": True,
        "tiers": [dict(label=k, points=v) for k, v in zip(labels, [9, 7, 5, 3, 2, 1])],
    }}


class InsightTests(unittest.TestCase):
    def test_verified_boundaries(self):
        for score, points in [(89, 9), (90, 7), (94, 7), (95, 5), (99, 5),
                              (100, 3), (109, 3), (110, 2), (130, 2), (131, 1)]:
            self.assertEqual(insight.parse_insight(200, response(score)), ("ok", score))
            self.assertEqual(insight.bonus(score), points)

    def test_bad_data_never_counts_as_low(self):
        for score in [None, -1, 90.1, "85", False, float("nan")]:
            self.assertEqual(insight.parse_insight(200, response(score)), ("invalid", None))
        result = response(89)
        result["data"]["ready"] = False
        self.assertEqual(insight.parse_insight(200, result), ("unavailable", None))

    def test_changed_rules_stop_sampling(self):
        for field, value in [("label", "< 89"), ("points", 8)]:
            data = response()
            data["data"]["tiers"][0][field] = value
            self.assertEqual(insight.parse_insight(200, data), ("rules", None))

    def test_access_and_protocol_errors(self):
        for code, body, expected in [(200, {"code": -2}, "denied"), (200, None, "invalid"),
                                     (403, None, "denied"), (302, None, "denied"),
                                     (429, None, "limited"), (503, None, "unavailable")]:
            self.assertEqual(insight.parse_insight(code, body), (expected, None))

    @patch.dict(os.environ, {"GLADOS_MONITOR_COOKIE": "Cookie: gld:sess=a; gld:sess.sig=b; extra=x",
                             "GLADOS_MONITOR_UA": "local-test"})
    @patch("insight.request", return_value=(200, response()))
    def test_one_read_only_request(self, request):
        self.assertEqual(insight.observe(), ("ok", 120))
        request.assert_called_once_with("glados.space", "/api/user/network-insight", {
            "Cookie": "gld:sess=a; gld:sess.sig=b", "User-Agent": "local-test",
            "Referer": insight.NETWORK_PAGE, "Accept": "application/json",
        })

    @patch.dict(os.environ, {"GLADOS_MONITOR_UA": "test"})
    @patch("insight.request")
    def test_invalid_configuration_never_sent(self, request):
        for raw in ("", "gld:sess=a", "gld:sess=a; gld:sess.sig=b&gld:sess=c",
                    "gld:sess=a;\n gld:sess.sig=b"):
            os.environ["GLADOS_MONITOR_COOKIE"] = raw
            self.assertEqual(insight.observe(), ("config", None))
        for key in ("", "sctp1told", KEY + ".invalid"):
            self.assertEqual(insight.notify(key, NOW, 88, "target"), "rejected")
        request.assert_not_called()

    @patch("insight.request")
    def test_max_protocol(self, request):
        request.return_value = (200, {"pushid": "401", "message_id": "401"})
        self.assertEqual(insight.notify(KEY, NOW, 88, "target"), "accepted")
        host, path, headers, payload = request.call_args.args
        self.assertEqual((host, path), ("42.max.ft07.com", "/v1/send"))
        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY, str(payload))
        self.assertIn("+9", payload["short"])
        self.assertIn(insight.CHECKIN_PAGE, payload["desp"])
        self.assertNotIn("Cookie", headers)

    @patch("insight.request")
    def test_max_requires_real_receipt(self, request):
        for status, body, state in [(401, {}, "rejected"), (429, {}, "rejected"),
                                    (0, None, "unknown"), (500, None, "unknown"),
                                    (200, {"code": 0}, "unknown"),
                                    (200, {"message_id": "1", "pushid": "2"}, "unknown")]:
            request.return_value = status, body
            self.assertEqual(insight.notify(KEY, NOW, None, "fallback"), state)
            self.assertNotIn("Bonus", request.call_args.args[-1]["short"])

    @patch("insight.http.client.HTTPSConnection")
    def test_no_redirect_or_exception_leak(self, connection):
        client = connection.return_value
        client.getresponse.return_value.status = 302
        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(insight.request("example.org", "/", {}), (302, None))
            client.request.assert_called_once_with("GET", "/", None, {})
            client.request.side_effect = TimeoutError(KEY)
            self.assertEqual(insight.notify(KEY, NOW, 89, "target"), "unknown")
        self.assertNotIn(KEY, log.getvalue())
        self.assertEqual(client.request.call_count, 2)


class ScheduleTests(unittest.TestCase):
    def test_external_slot_accepts_window_and_skips_duplicates(self):
        slot = str(int(NOW.timestamp()))
        now = NOW + timedelta(minutes=5)
        sample = {"beijing": (NOW + timedelta(seconds=1)).isoformat(), "decision": "wait"}
        with redirect_stdout(io.StringIO()):
            self.assertTrue(monitor.should_sample_slot(slot, now, []))
            self.assertTrue(monitor.should_sample_slot(slot, now, [dict(sample, decision="setup")]))
            self.assertFalse(monitor.should_sample_slot(slot, now, [sample]))
            self.assertFalse(monitor.should_sample_slot(slot, NOW - timedelta(seconds=1), []))
            self.assertFalse(monitor.should_sample_slot(slot, NOW + timedelta(minutes=30), []))
            next_slot = NOW + timedelta(minutes=30)
            self.assertTrue(monitor.should_sample_slot(str(int(next_slot.timestamp())),
                                                      next_slot, [sample]))

    def test_external_slot_rejects_invalid_time_before_fetch(self):
        for slot in ("not a timestamp", str(int(NOW.replace(hour=6).timestamp())),
                     str(int(NOW.replace(minute=0).timestamp()))):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                monitor.should_sample_slot(slot, NOW, [])

    @patch("monitor.observe")
    def test_duplicate_dispatch_does_not_sample_or_write_history(self, observe):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.csv"
            out = path.with_suffix(".out")
            env = {"MODE": "monitor", "PREVIOUS_RUN": "1", "GITHUB_OUTPUT": str(out),
                   "CRON_SLOT": str(int(NOW.timestamp()))}
            row = {"beijing": NOW.isoformat(), "index": "120", "bonus": "2",
                   "source": "ok", "decision": "wait", "delivery": "none"}
            monitor.save([row], path)
            with patch.dict(os.environ, env), patch.object(monitor, "HISTORY", path), \
                    patch("monitor.datetime", wraps=datetime) as clock, redirect_stdout(io.StringIO()):
                clock.now.return_value = NOW
                monitor.sample()
            observe.assert_not_called()
            self.assertEqual(monitor.read_history(path), [row])
            self.assertFalse(out.exists())

    @patch.dict(os.environ, {"GITHUB_REPOSITORY": "feifeiup/Gladoscheckin"})
    @patch("insight.request", return_value=(200, {"pushid": "4", "message_id": "4"}))
    def test_expiry_notice_shares_daily_send(self, request):
        at = datetime(2027, 1, 9, 22, 47, tzinfo=insight.BEIJING)
        self.assertFalse(insight.dispatch_notice(at - timedelta(days=1)))
        self.assertFalse(insight.dispatch_notice(at + timedelta(days=8)))
        self.assertEqual(insight.notify(KEY, at, None, "fallback"), "accepted")
        request.assert_called_once()
        self.assertIn("2027-01-16", request.call_args.args[-1]["short"])

    @patch("monitor.observe", return_value=("ok", 105))
    def test_evening_late_fallback_once(self, observe):
        rows = []
        for hour, minute in [(21, 17), (22, 17), (22, 47), (23, 17), (23, 47)]:
            rows = monitor.prepare(rows, NOW.replace(hour=hour, minute=minute), False)
        self.assertEqual([row["decision"] for row in rows],
                         ["wait", "wait", "fallback", "duplicate", "duplicate"])

    def test_windows(self):
        for hour, score, expected in [
            (6, 80, "wait"), (7, 89, "target"), (13, 90, "wait"),
            (14, 94, "wait"), (17, 89, "target"), (18, 94, "target"),
            (18, 95, "wait"), (21, 99, "target"), (21, 100, "wait"),
            (20, 100, "wait"), (20, None, "wait"), (21, None, "wait"),
            (23, 140, "fallback"), (0, None, "wait"),
        ]:
            self.assertEqual(insight.reason(hour, score), expected)
        self.assertEqual(insight.reason(22, 100, 29), "wait")
        self.assertEqual(insight.reason(22, None, 30), "fallback")
        self.assertEqual(insight.reason(22, 100, 47), "fallback")

    @patch("monitor.observe", return_value=("ok", 81))
    def test_pending_unknown_and_accepted_block_fallback_but_keep_history(self, observe):
        for state in monitor.LOCKED:
            rows = monitor.prepare([], NOW, False)
            self.assertEqual(rows[-1]["delivery"], "pending")
            rows[-1]["delivery"] = state
            rows = monitor.prepare(rows, NOW.replace(hour=22, minute=47), False)
            self.assertEqual(rows[-1]["decision"], "duplicate")
            rows = monitor.prepare(rows, NOW + timedelta(days=1), False)
            self.assertEqual(rows[-1]["delivery"], "pending")
        self.assertEqual(observe.call_count, 9)

    @patch("monitor.observe", side_effect=[("denied", None), ("ok", 89)])
    def test_pause_until_manual_setup_with_independent_fallback(self, observe):
        rows = monitor.prepare([], NOW, False)
        rows = monitor.prepare(rows, NOW.replace(hour=22, minute=47), False)
        observe.assert_called_once()
        self.assertEqual(rows[-1]["delivery"], "pending")
        rows = monitor.prepare(rows, NOW.replace(hour=23), True)
        self.assertEqual(rows[-1]["source"], "ok")
        self.assertEqual(rows[-1]["delivery"], "none")
        self.assertEqual(observe.call_count, 2)

    @patch("monitor.observe", return_value=("ok", 88))
    def test_rejection_pauses_max_until_setup(self, _):
        rows = monitor.prepare([], NOW, False)
        rows[-1]["delivery"] = "rejected"
        rows = monitor.prepare(rows, NOW, False)
        self.assertEqual(rows[-1]["delivery"], "blocked")
        rows = monitor.prepare(rows, NOW, True)
        self.assertEqual(rows[-1]["delivery"], "none")
        self.assertEqual(monitor.prepare(rows, NOW, False)[-1]["delivery"], "pending")

    @patch("monitor.observe", return_value=("ok", 88))
    @patch("monitor.notify")
    def test_expired_reservation(self, notify, _):
        row = monitor.prepare([], NOW, False)[-1]
        self.assertEqual(monitor.deliver(row, NOW + timedelta(minutes=5), KEY), "expired")
        row["beijing"] = NOW.replace(hour=23, minute=59).isoformat()
        self.assertEqual(monitor.deliver(row, NOW.replace(hour=0, minute=1) + timedelta(days=1), KEY),
                         "expired")
        notify.assert_not_called()

    def test_latest_trusted_snapshot(self):
        run = {"repository_id": 1, "head_repository_id": 1, "head_branch": "master"}
        item = {"workflow_run": run, "expired": False, "name": "insight-history",
                "id": 1, "created_at": "2026-01-01T00:00:00Z"}
        final = dict(item, name="insight-final", id=2)
        others = [dict(item, id=3, expired=True), dict(item, id=4, name="wrong"),
                  dict(item, id=5, workflow_run=dict(run, head_repository_id=2)),
                  dict(item, id=6, workflow_run=dict(run, head_branch="other"))]
        self.assertIs(monitor.latest([final, item] + others, 1, "master"), final)
        self.assertIsNone(monitor.latest(others, 1, "master"))

    @patch("monitor.observe", return_value=("ok", 89))
    def test_history_rollover_and_corruption(self, _):
        rows = monitor.prepare([], NOW - timedelta(days=365), True)
        rows = monitor.prepare(rows, NOW, False)
        self.assertEqual(len(rows), 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.csv"
            monitor.save(rows, path)
            self.assertEqual(monitor.read_history(path), rows)
            rows[0]["delivery"] = "=INVALID()"
            monitor.save(rows, path)
            with self.assertRaises(ValueError):
                monitor.read_history(path)

    @patch("monitor.observe", side_effect=[("ok", 89), ("ok", 91), ("unavailable", None)])
    def test_hourly_report_excludes_missing_samples(self, _):
        rows = []
        for i in range(3):
            rows = monitor.prepare(rows, NOW + timedelta(minutes=i), False)
        with redirect_stdout(io.StringIO()) as out:
            monitor.report(rows)
        self.assertEqual(out.getvalue().splitlines()[-1].split(),
                         ["07:00", "2/3", "89", "8.00", "50.0%", "100.0%"])

    @patch("monitor.subprocess.check_output", return_value=b'{"artifacts":[]}')
    @patch.dict(os.environ, {"GITHUB_REPOSITORY_ID": "1", "GITHUB_REF_NAME": "master",
                             "MODE": "monitor"})
    def test_missing_history_requires_explicit_setup(self, _):
        with self.assertRaises(ValueError):
            monitor.locate()
        os.environ["MODE"] = "setup"
        monitor.locate()

    @patch("monitor.observe", return_value=("ok", 88))
    @patch("monitor.notify", return_value="accepted")
    def test_workflow_round_trip(self, notify, observe):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.csv"
            env = {"MODE": "setup", "PREVIOUS_RUN": "", "SERVERCHAN_MAX_SENDKEY": KEY,
                   "GITHUB_OUTPUT": str(path.with_suffix(".out"))}
            with patch.dict(os.environ, env), patch.object(monitor, "HISTORY", path), \
                    patch("monitor.datetime", wraps=datetime) as clock, redirect_stdout(io.StringIO()) as log:
                clock.now.return_value = NOW
                self.assertEqual(monitor.main("sample"), 0)
                self.assertEqual(monitor.main("key"), 0)
                notify.assert_not_called()
                os.environ.update(MODE="monitor", PREVIOUS_RUN="1")
                self.assertEqual(monitor.main("sample"), 0)
                self.assertEqual(monitor.read_history(path)[-1]["delivery"], "pending")
                self.assertEqual(monitor.main("send"), 0)
                self.assertEqual(monitor.main("sample"), 0)
                self.assertEqual(monitor.read_history(path)[-1]["decision"], "duplicate")
                self.assertNotIn(KEY, log.getvalue() + path.read_text())
                notify.assert_called_once()
