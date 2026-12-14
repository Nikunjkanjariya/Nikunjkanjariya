"""Regression tests for Kangsiyali operator actions using temporary data and loopback."""
import argparse
import csv
import io
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pair import Node, ROOT
from accounts import Accounts
from mms import TEST, INVALID_OLD, quality_name
from operations import ms
from station import Station

STACK = None


class OperationsTest(unittest.TestCase):
    def test_alarm_quality_and_command_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            station = Station(ROOT / "app", Path(directory), STACK, 19984)
            try:
                self.assertIsNotNone(station.mirror, station.mms_error)
                ops = station.ops
                self.assertEqual(ops.rule_count, 2604)
                worksheet = list(csv.DictReader(io.StringIO(station.export("commands").decode("utf-8-sig"))))
                self.assertEqual(len(worksheet), 1098)
                self.assertEqual(sum(r["Operation"] == "OPEN" for r in worksheet), 140)
                self.assertTrue(all(not r["Verified feedback indication"] for r in worksheet))
                n, rules = next(iter(ops.rules.items()))
                rule = rules[0]
                asserted = rule["state"] == "SET"

                def observe(value, quality):
                    sample = dict(value=value, q=quality, received=ms(), sourceTime=123456,
                                  status="MMS read", quality=quality_name(quality))
                    with station.lock, station.db:
                        station.samples[n] = sample
                        ops.observe(n, sample)

                def alarm():
                    return next(a for a in ops.alarms(True) if a["rule"] == rule["ruleId"])

                observe(asserted, TEST)
                self.assertFalse(ops.alarms())
                observe(asserted, 0)
                a = alarm()
                self.assertEqual((a["first_source"], a["source"]), (123456, "Station"))
                observe(not asserted, INVALID_OLD)
                self.assertIsNone(alarm()["returned"])
                self.assertEqual(alarm()["inputQuality"], quality_name(INVALID_OLD))
                with self.assertRaises(ValueError):
                    ops.alarm_action(a["seq"], "clear", "operator")
                ops.alarm_action(a["seq"], "ack", "operator")
                observe(not asserted, 0)
                self.assertIsNotNone(alarm()["returned"])
                self.assertIsNone(alarm()["cleared"])
                ops.alarm_action(a["seq"], "clear", "operator")
                self.assertEqual(alarm()["clear_by"], "operator")

                point = next(iter(ops.commands.values()))
                action = point["command"]["actions"][0]["label"]

                def select():
                    return ops.select(point["n"], action, "normal", "operator", "session-A", "term-A")

                run = select()
                with self.assertRaises(ValueError):
                    select()
                for session, term in [("different-session", "term-A"), ("session-A", "different-term")]:
                    with self.assertRaises(ValueError):
                        ops.decide(run["ref"], True, "operator", session, term)
                ops.tick(now=run["expires"])
                self.assertEqual(ops.command_log()[0]["status"], "Selection expired")
                with self.assertRaises(ValueError):
                    ops.decide(run["ref"], True, "operator", "session-A", "term-A")
                selected = select()
                ops.decide(selected["ref"], True, "operator", "session-A", "term-A")
                ops.reset_pending("Isolated FAT role change")
                ops.tick(now=ms()+60000)
                record = ops.command_log()[0]
                self.assertEqual(record["status"], "Feedback indeterminate")
                self.assertIsNone(record["feedback"])
            finally:
                station.close()

    def test_real_sign_in_roles_and_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            share = base / "pair"
            share.mkdir()
            node = Node("OISERVM", base, share, 19985, 19986, STACK)
            # Use a standalone non-demo server and a fresh real account store on this test PC.
            (node.profile / "node.json").unlink()
            accounts = Accounts(node.profile)
            try:
                password = secrets.token_urlsafe(20)
                accounts.provision("test.operator", password, "operator")
                node.start()
                self.assertFalse(node.get("/api/health")["demo"])
                self.assertEqual(node.get("/api/session")["role"], "viewer")
                self.assertIn("Sign in", node.expect_blocked("/api/alarm/training", {"on": True}))
                node.expect_blocked("/api/login", {"name":"test.operator","password":"invalid"})
                login = {"name":"test.operator", "password":password}
                self.assertEqual(node.post("/api/login", login)["role"], "operator")
                for path, data in [("/api/acquire", {"start":True}), ("/api/endpoint", {}),
                                   ("/api/transfer", {}), ("/api/shutdown", {})]:
                    self.assertIn("engineer", node.expect_blocked(path, data))
                node.post("/api/alarm/training", {"on": True})
                alarm = node.get("/api/alarms")[0]
                node.post("/api/alarm/action", {"id":alarm["seq"],"action":"ack","actor":"ignored"})
                self.assertEqual(node.get("/api/alarms")[0]["ack_by"], "test.operator")
                # The same separate administrative process path used by Station Administration.
                new_password = secrets.token_urlsafe(20)
                accounts.provision("test.operator", new_password, "engineer")
                self.assertEqual(node.get("/api/session")["role"], "viewer")
                node.expect_blocked("/api/alarm/training", {"on":False})
                node.expect_blocked("/api/login", login)
                self.assertEqual(node.post("/api/login", {"name":"test.operator","password":new_password})["role"], "engineer")
                node.post("/api/resume", {"enable":False})
                node.post("/api/logout", {})
                self.assertEqual(node.get("/api/session")["role"], "viewer")
            finally:
                node.kill()
                node.close()
                accounts.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stack")
    STACK = parser.parse_args().stack
    unittest.main(argv=[sys.argv[0]], verbosity=2)
