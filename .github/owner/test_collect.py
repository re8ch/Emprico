"""Run locally with the pinned .owner-control checkout. No network or model calls."""
import copy
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

with patch.dict(os.environ, OWNER_PRODUCT="1", GITHUB_REPOSITORY="re8ch/Emprico",
                GITHUB_REPOSITORY_ID="1461281689"):
    import collect as c

q = c.q
BASE, HEAD, OID, NEXT = (x * 40 for x in "abcd")
DIGEST = "e" * 64


class Collect(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.pointer = OID
        self.repo = dict(id=c.RID, full_name=c.REPOSITORY, default_branch="main")
        app = dict(id=368899376, login="solaris-of-8i[bot]", type="Bot")
        bot = dict(id=c.ACTIONS_USER, login=c.BOT, type="Bot")
        self.env = dict(GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="workflow_run",
                        GITHUB_REF="refs/heads/main", GITHUB_REF_PROTECTED="true",
                        GITHUB_REPOSITORY=c.REPOSITORY, GITHUB_REPOSITORY_ID=str(c.RID),
                        GITHUB_ACTOR="solaris-of-8i[bot]", GITHUB_ACTOR_ID=str(368899376), GITHUB_SHA=BASE)
        self.state = dict(issue=7, agent="solaris", url=q.valid_issue(7), project=q.PROJECT,
                          approval="101", multi=True, state="unconfirmed", expires=120,
                          fence="a"*32, transition="b"*32, revision=BASE, run="33",
                          task_sha256=hashlib.sha256(b"Title\n\nBody").hexdigest(),
                          consumed="b"*64, handoff=dict(head=HEAD, digest=DIGEST, attempt="1"))
        self.pr = dict(user=app, number=8, state="open", draft=True, created_at="2026-12-28T00:01:00Z",
                       base=dict(repo=self.repo, ref="main", sha=BASE),
                       head=dict(repo=self.repo, ref="8i/repair-7", sha=HEAD),
                       title="8i solaris repair for #7",
                       body=f"Refs #7\n\nWorker: solaris\n\nBase: `{BASE}`\n\nPatch SHA256: `{DIGEST}`\n\nReceipt: 33/1")
        self.run = dict(id=20, run_attempt=1, head_branch="8i/repair-7", head_sha=HEAD,
                        workflow_id=421231381, path=".github/workflows/validate.yml", status="completed",
                        conclusion="success", actor=dict(app), triggering_actor=dict(app), event="pull_request",
                        head_repository=self.repo, repository=self.repo, pull_requests=[])
        self.job = dict(name="validate", run_id=20, run_attempt=1, head_sha=HEAD, conclusion="success")
        self.event = copy.deepcopy(dict(action="completed", repository=self.repo, workflow_run=self.run))
        self.issue = dict(number=7, id=101, html_url=self.state["url"], state="open", locked=False,
                          assignees=[], title="Title", body="Body", labels=[dict(name=c.LABEL)])
        self.label = dict(event="labeled", label=dict(name=c.LABEL), actor=bot,
                          created_at="2026-12-28T00:00:00Z")
        self.commit = dict(author=bot, sha=HEAD, parents=[dict(sha=BASE)],
                           commit=dict(verification=dict(verified=True),
                                       message=self.pr["title"]+"\n\nReviewed patch SHA256 "+DIGEST))

    def api(self, method, path, data):
        self.assertTrue(path.startswith(q.ROOT+"/"))
        route = path[len(q.ROOT):].split("?")[0]
        if method == "GET":
            if route == "/git/ref/heads/8i-claims/issue-7":
                return dict(ref="refs/heads/8i-claims/issue-7", object=dict(type="commit", sha=self.pointer))
            if route == "/actions/runs/20":
                return self.run
            if route == "/actions/runs/20/attempts/1/jobs":
                return dict(total_count=1, jobs=[self.job])
            if route == "/git/commits/" + NEXT:
                return dict(sha=NEXT, tree=dict(sha=BASE), message=q.PREFIX+json.dumps(self.saved),
                            parents=[dict(sha=OID)])
            if route == "/git/commits/" + OID:
                return dict(sha=OID, tree=dict(sha=BASE), message=q.PREFIX+json.dumps(self.state))
            return {"/pulls":[self.pr], "/commits/"+HEAD:self.commit,
                    "/issues/7":self.issue, "/issues/7/events":[self.label]}[route]
        self.writes.append((method,route))
        if method == "POST" and route == "/git/commits":
            self.assertEqual(data["parents"],[OID])
            self.assertEqual(data["tree"],BASE)
            self.saved = json.loads(data["message"].removeprefix(q.PREFIX))
            self.assertEqual(self.saved["state"],"complete")
            self.assertEqual(self.saved["receipt"],DIGEST)
            return dict(sha=NEXT)
        if method == "PATCH" and route == "/git/refs/heads/8i-claims/issue-7":
            self.assertEqual(data,dict(sha=NEXT,force=False))
            self.state = self.saved
            self.pointer = NEXT
            return
        self.assertEqual((method,route),("DELETE","/issues/7/labels/agent%3Aworking"))
        self.issue["labels"] = []

    def run_event(self):
        c.collect(self.api,self.event,self.env)

    def test_other_valid_worker_cannot_collect(self):
        self.pr["user"].update(login="zenith-of-8i[bot]", id=368899384)
        with self.assertRaises(ValueError):
            self.run_event()
        self.assertFalse(self.writes)

    def test_exact_delivery_and_replay(self):
        self.run_event()
        self.run_event()
        self.assertEqual([m for m,_ in self.writes],["POST","PATCH","DELETE"])

    def test_already_ready(self):
        self.pr["draft"] = False
        self.run_event()
        self.assertFalse(self.pr["draft"])
        self.assertEqual(self.pointer,NEXT)

    def test_untrusted_changes(self):
        for change in [
            lambda:self.env.update(GITHUB_REF_PROTECTED="false"),
            lambda:self.env.update(GITHUB_ACTOR_ID="12"),
            lambda:self.env.update(GITHUB_EVENT_NAME="pull_request_target"),
            lambda:self.event.update(action="requested"),
            lambda:self.event["workflow_run"]["actor"].update(id=111),
            lambda:self.event["workflow_run"].update(head_branch="8i/repair-7;echo"),
            lambda:self.event["workflow_run"].update(head_repository=dict(id=8, full_name="fork/repo")),
            lambda:self.event["workflow_run"].update(head_sha=OID),
            lambda:self.run.update(run_attempt=2),
            lambda:self.run.update(event="push"),
            lambda:self.run.update(path=".github/workflows/other.yml"),
            lambda:self.run.update(workflow_id=42),
            lambda:self.run.update(conclusion="failure"),
            lambda:self.run["triggering_actor"].update(id=42),
            lambda:self.job.update(conclusion="skipped"),
            lambda:self.job.update(run_attempt=2),
            lambda:self.job.update(name="other"),
            lambda:self.job.update(head_sha=OID),
            lambda:self.pr.update(performed_via_github_app=dict(id=22)),
            lambda:self.pr["head"].update(repo=dict(id=8, full_name="fork/repo")),
            lambda:self.pr["base"].update(ref="dev"),
            lambda:self.pr.update(state="closed"),
            lambda:self.pr.update(number=0),
            lambda:self.event["workflow_run"].update(pull_requests=[dict(number=9)]),
            lambda:self.pr["user"].update(id=1),
            lambda:self.pr.update(body="other"),
            lambda:self.pr["head"].update(sha=OID),
            lambda:self.commit["commit"]["verification"].update(verified=False),
            lambda:self.commit.update(parents=[dict(sha=OID)]),
            lambda:self.state["handoff"].update(attempt="2"),
            lambda:self.state.update(approval="2"),
            lambda:self.issue.update(assignees=[dict(login="other")]),
            lambda:self.issue.update(locked=True),
            lambda:self.issue.update(body="another task"),
            lambda:self.label.update(actor=dict(login="person",id=42)),
        ]:
            self.setUp()
            change()
            with self.assertRaises(ValueError):
                self.run_event()
            self.assertFalse(self.writes)

    def test_unconfirmed_write_is_not_repeated(self):
        with patch.object(q, "advance", return_value=None) as advance, patch.object(c.time, "sleep"):
            with self.assertRaises(ValueError):
                self.run_event()
        advance.assert_called_once()
        self.assertFalse(self.writes)

    def test_stale_after_successful_write_is_read_only(self):
        original = q.status
        old = original(self.api, 7)
        advance = q.advance

        def delayed(*args):
            advance(*args)
            return None

        with patch.object(q, "advance", side_effect=delayed) as write, patch.object(c.time, "sleep"), \
             patch.object(q, "status", side_effect=[old, old, old, dict(old, oid=NEXT)]):
            with self.assertRaises(ValueError):
                self.run_event()
            write.assert_called_once()
        self.assertEqual([m for m,_ in self.writes], ["POST", "PATCH"])

    def test_late_confirmation_releases_label_once(self):
        real = q.status
        old = real(self.api, 7)
        seen = iter([old, old, old])
        advance = q.advance

        def delayed(*args):
            advance(*args)
            return None

        with patch.object(q, "advance", side_effect=delayed) as write, patch.object(c.time, "sleep"), \
             patch.object(q, "status", side_effect=lambda *args: next(seen, None) or real(*args)):
            self.run_event()
            write.assert_called_once()
        self.assertEqual([m for m,_ in self.writes], ["POST", "PATCH", "DELETE"])

    def test_altered_confirmation_never_releases(self):
        advance = q.advance

        def altered(*args):
            advance(*args)
            self.saved["handoff"]["digest"] = "a"*64
            return None

        with patch.object(q, "advance", side_effect=altered):
            with self.assertRaises(ValueError):
                self.run_event()
        self.assertEqual([m for m,_ in self.writes], ["POST", "PATCH"])

    def test_no_untrusted_checkout(self):
        path = Path(__file__).resolve().parents[1]/"workflows"/"owner-collect.yml"
        workflow, link = path.read_text().split("  link:\n")
        finish = (path.parent / "owner-integrate.yml").read_text()
        self.assertIn("checks: read", finish)
        self.assertIn("contents: write", finish)
        self.assertIn("pull-requests: write", finish)
        self.assertIn("python3 -m product.github_apps.owner_integrate", finish)
        original, rest = finish.split("  describe-merged:\n")
        describe = rest.split("  follow-up:\n")[0]
        self.assertEqual(original.count("persist-credentials: false"), 1)
        self.assertEqual(describe.count("persist-credentials: false"), 2)
        self.assertEqual(describe.count("ref: ${{ github.sha }}"), 1)
        self.assertIn("contents: read", describe)
        self.assertIn("pull-requests: write", describe)
        self.assertIn("python3 -IB .github/owner/present.py", describe)
        self.assertNotIn("contents: write", describe)
        self.assertNotIn("actions: write", describe)
        self.assertIn("repository: 8iops/agent-gitops", describe)
        self.assertIn("repository: 8iops/agent-gitops", finish)
        gate, follow = finish.split("  follow-up:\n")
        self.assertNotIn("actions: write", gate)
        self.assertIn("if: needs.integrate.outputs.merged == 'true'", follow)
        self.assertNotIn("uses:", follow)
        self.assertEqual([line.strip() for line in follow.splitlines() if "run:" in line], [
            'run: gh workflow run owner-finalize.yml --repo "$GITHUB_REPOSITORY" --ref main',
            'run: gh workflow run owner-benchmark.yml --repo "$GITHUB_REPOSITORY" --ref main'])
        for value in ("issues: write", "secrets.", "download-artifact",
                      "pull_request_target", "ref: ${{ github.event", "scripts/", "tests/"):
            self.assertNotIn(value, finish)
        self.assertIn("needs: collect", link)
        self.assertIn("pull-requests: write", link)
        self.assertIn("collect.py link", link)
        self.assertEqual(link.count("persist-credentials: false"), 2)
        self.assertEqual(link.count("ref: ${{ github.sha }}"), 1)
        for value in ("contents: write", "issues: write", "actions: write", "secrets.",
                      "download-artifact", "pull_request_target", "head.sha }}"):
            self.assertNotIn(value, link)
        self.assertEqual(workflow.count("persist-credentials: false"),2)
        self.assertEqual(workflow.count("ref: ${{ github.sha }}"),1)
        self.assertIn('workflows: ["Validate"]', workflow)
        self.assertIn('github.event.workflow_run.workflow_id == 421231381', workflow)
        self.assertIn("actions: read", workflow)
        for value in ("pull_request_target", "download-artifact", "pull_request.head.sha", "pull_request.head.ref }}", "secrets.",
                      "multi_delivery", "owner_dispatch", "workflow_dispatch",
                      "pull-requests: write", "actions: write"):
            self.assertNotIn(value,workflow)

    def leaf(self):
        import owner_peer as peer
        self.issue.update(title="Collector incorrectly counts labels", body="Related #5. Repair this defect.",
                          sub_issues_summary={"total": 0})
        task = self.issue["title"] + "\n\n" + self.issue["body"]
        self.state.update(task_sha256=hashlib.sha256(task.encode()).hexdigest())
        meta = dict(issue=7, agent="solaris", fence=self.state["fence"])
        order = dict(meta, revision=BASE, task=task)
        solution = dict(plan=["fix"], changes=[], tokens=4)
        verdict = dict(meta, reviewer="zenith", digest=peer.digest(solution),
                       review=dict(approved=True, tokens=8, notes="verified"))
        result = dict(order=order, solution=solution, verdict=verdict)
        self.state["consumed"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        self.rows = []
        for prefix, value in [(peer.ORDER, order), (peer.SOLUTION, dict(meta,solution=solution)),
                              (peer.REVIEW, verdict)]:
            login, uid = (c.identity.ACTIONS if prefix == peer.ORDER else
                          c.identity.account("solaris" if prefix == peer.SOLUTION else "zenith"))
            self.rows.append(dict(user=dict(type="Bot", login=login, id=uid),
                                  body=prefix + json.dumps(value),created_at="t",updated_at="t"))
        self.run_event()

    def link(self):
        def api(method, path, data):
            route = path[len(q.ROOT):].split("?")[0]
            if route == "/issues/7/comments":
                return self.rows
            if route == "/pulls/8":
                if method == "PATCH":
                    self.assertEqual(set(data), {"body"})
                    self.writes.append((method, route))
                    self.pr.update(data)
                return self.pr
            return self.api(method, path, data)
        c.link_after_collection(api, self.event, self.env)

    def test_link_uses_claim_not_referenced_parent_once(self):
        self.leaf()
        original = self.pr["body"]
        self.link()
        self.link()
        self.assertEqual(self.pr["body"], original + "\n\nCloses #7")
        self.assertEqual(self.writes.count(("PATCH","/pulls/8")),1)

    def test_link_holds_parent_or_modified_delivery(self):
        self.leaf()
        self.issue["sub_issues_summary"]["total"] = 4
        self.link()
        self.issue["sub_issues_summary"]["total"] = 0
        self.pr["body"] += "\nHuman changes"
        self.link()
        self.assertNotIn(("PATCH","/pulls/8"),self.writes)

    def test_link_requires_matching_consumption(self):
        self.leaf()
        self.state["consumed"] = "1"*64
        with self.assertRaises(ValueError):
            self.link()
        self.assertNotIn(("PATCH","/pulls/8"),self.writes)
