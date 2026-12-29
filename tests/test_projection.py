import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/owner"))
import project_state as p


class Projection(unittest.TestCase):
    def setUp(self):
        self.issue = json.loads(Path(__file__).with_name("issue8.json").read_text())
        self.timeline = self.issue["timelineItems"]["nodes"]

    def test_issue_8_merge_and_auto_close_are_distinct(self):
        row = p.project(self.issue)
        self.assertEqual(row["target"], "status:done")
        self.assertIsNone(row["runtime_verified"])
        self.assertEqual([e["kind"] for e in row["events"]],
                         ["issue_opened", "pr_opened", "pr_merged", "issue_closed"])
        self.assertEqual(row["events"][-1]["closer"]["id"], row["events"][1]["id"])
        self.assertEqual(len({e["id"] for e in row["events"]}), 4)

    def test_conflicting_labels_converge_once(self):
        labels = {"status:done", "status:verifying", "case", "agent:working"}
        writes = []
        def gh(*args):
            if len(args) == 1:
                return json.dumps(dict(state="closed", labels=[dict(name=x) for x in labels]))
            writes.append(args)
            self.assertEqual(args[:2], ("--method", "DELETE"))
            labels.remove(args[-1].split("/")[-1])
        with patch.object(p, "gh", gh), patch.object(p, "observe", return_value=self.issue):
            self.assertTrue(p.reconcile(8, True)["changed"])
            self.assertFalse(p.reconcile(8, True)["changed"])
        self.assertEqual(len(writes), 1)
        self.assertEqual(labels, {"status:done", "case", "agent:working"})

    def test_open_merge_reopen_and_recording_delay(self):
        closed = self.timeline.pop()
        self.issue.update(state="OPEN", stateReason=None)
        self.assertEqual(p.project(self.issue)["target"], "status:verifying")
        self.timeline.extend([closed, dict(__typename="ReopenedEvent", id="R", createdAt=closed["createdAt"])])
        pr = self.issue["closedByPullRequestsReferences"]["nodes"][0]
        pr["timelineItems"]["nodes"][0]["createdAt"] = "2026-11-17T14:23:00Z"
        self.assertEqual(p.project(self.issue)["target"], "status:in-progress")

    def test_retirement_is_not_delivery(self):
        self.issue["stateReason"] = "NOT_PLANNED"
        self.assertIsNone(p.project(self.issue)["target"])

    def test_partial_and_stale_snapshots_hold(self):
        self.issue["timelineItems"]["pageInfo"]["hasNextPage"] = True
        with self.assertRaises(ValueError):
            p.project(self.issue)
        self.issue["timelineItems"]["pageInfo"]["hasNextPage"] = False
        self.issue["state"] = "OPEN"
        with self.assertRaises(ValueError):
            p.project(self.issue)

    def test_synthetic_mixed_pr_status(self):
        path = Path(__file__).with_name("synthetic-mixed-pr-status.json")
        case = json.loads((path.parents[1] / "cases" / path.name).read_text())
        example = json.loads(path.read_text())
        self.assertEqual(case["id"], example["case_id"])
        self.assertTrue(example["synthetic"])
        self.assertFalse(example["training_eligible"])
        issue = example["issue"]
        for _ in range(2):
            row = p.project(issue)
            self.assertEqual(row["target"], "status:verifying")
            self.assertIsNone(row["runtime_verified"])
            self.assertTrue(all(e["at"] <= example["observed_at"] for e in row["events"]))
            issue["closedByPullRequestsReferences"]["nodes"].reverse()

        later = example["later_observation"]
        self.assertLess(example["observed_at"], later["event"]["createdAt"])
        self.assertLessEqual(later["event"]["createdAt"], later["observed_at"])
        issue["timelineItems"]["nodes"].append(later["event"])
        issue.update(state=later["state"], stateReason=later["stateReason"])
        row = p.project(issue)
        self.assertEqual(row["target"], "status:done")
        self.assertIsNone(row["runtime_verified"])
