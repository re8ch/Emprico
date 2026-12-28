"""Completed GitHub issues may retain failed repair history without paging again."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location("owner_benchmark", Path(__file__).parents[1] / ".github/owner/benchmark.py")
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)


class Resolution(unittest.TestCase):
    def setUp(self):
        self.claim = dict(issue=48, agent="zenith", state="unconfirmed", expires=400,
                          approval="1", fence="b" * 32, revision="d" * 40, multi=True)
        self.issue = dict(state="closed", state_reason="completed", closed_at=b.stamp(200), node_id="ISSUE")
        self.pr = {"__typename": "PullRequest", "number": 51, "mergedAt": b.stamp(199),
                   "baseRefName": "main", "repository": {"nameWithOwner": "re8ch/Emprico",
                                                         "defaultBranchRef": {"name": "main"}}}
        self.event = dict(createdAt=b.stamp(200), closer=self.pr)
        self.current = dict(id="ISSUE", number=48, state="CLOSED", stateReason="COMPLETED",
                            closedAt=b.stamp(200), timelineItems=dict(nodes=[self.event]))
        self.get = Mock(side_effect=lambda path, **kw: {"/issues/48": self.issue, "/pulls": []}[path])
        self.get.closure.return_value = self.current
        self.events = [dict(kind="order", time=100),
                       dict(kind="solution", time=105, tokens=2, digest="a", changes=[dict(before="a", after="b")]),
                       dict(kind="review", time=120, approved=False, tokens=1, digest="a")]

    def run_report(self):
        with patch.object(b, "collect_events", return_value=self.events):
            return b.report_claim(self.get, "re8ch/Emprico", self.claim, 500)

    def test_later_merge_is_not_agent_delivery(self):
        row = self.run_report()
        self.assertEqual(row["alerts"], [])
        self.assertEqual(row["historical_alerts"], ["review_rejected"])
        self.assertEqual(row["resolution"], dict(pr=51, merged=199, closed=200, reason="closed_by_later_merge"))
        self.assertEqual((row["status"], row["prs"], row["events"], row["tokens"]),
                         ("unconfirmed", [], self.events, 3))

    def test_stale_or_incomplete_proof_preserves_rejection(self):
        for obj, key, bad in ((self.issue, "state", "open"), (self.issue, "state_reason", "not_planned"),
                              (self.current, "id", "unrelated"), (self.current, "state", "OPEN"),
                              (self.event, "createdAt", b.stamp(190)), (self.event, "closer", None),
                              (self.pr, "__typename", "Commit"), (self.pr, "mergedAt", None),
                              (self.pr, "mergedAt", b.stamp(120)), (self.pr, "mergedAt", b.stamp(201)),
                              (self.pr, "baseRefName", "dev"), (self.pr["repository"], "nameWithOwner", "other/repo")):
            with self.subTest(key=key, value=bad), patch.dict(obj, {key: bad}):
                self.assertEqual(self.run_report()["alerts"], ["review_rejected"])

    def test_missing_api_access_keeps_original_alert(self):
        self.get.closure.side_effect = OSError("unavailable")
        row = self.run_report()
        self.assertTrue(row["resolution_unverified"])
        self.assertEqual(row["alerts"], ["review_rejected"])

    def test_integrity_alerts_are_never_retired(self):
        self.events[-1]["digest"] = "tampered"
        row = self.run_report()
        self.assertIn("review_digest_mismatch", row["alerts"])
        self.assertIn("review_rejected", row["alerts"])
        self.get.closure.assert_not_called()
