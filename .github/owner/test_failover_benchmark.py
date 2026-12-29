"""Offline queue history. No GitHub credentials or network required."""
import json
import unittest

import benchmark as b

REPO = "example/product"
START = 1700000000
OLD, NEW, FIRST, TRANSFER, LAST, TREE = (k * 40 for k in "abcdef")
TASK = "Private input text"


class CollectorIdentity(unittest.TestCase):
    def test_workflow_identity(self):
        path = ".github/workflows/owner-collect.yml"

        def get(route):
            self.assertEqual(route, "/actions/workflows/owner-collect.yml")
            return dict(id=77, path=path)

        b.verify_collector(get, dict(path=path, workflow_id=77))
        for bad in (76, "77", True):
            with self.assertRaises(ValueError):
                b.verify_collector(get, dict(path=path, workflow_id=bad))
        with self.assertRaises(ValueError):
            b.verify_collector(lambda _: dict(id=77, path="other"), dict(path=path, workflow_id=77))
        b.verify_collector(self.fail, dict(path=".github/workflows/validate.yml"))


class History(unittest.TestCase):
    def setUp(self):
        self.old = dict(multi=True, issue=7, approval="333", agent="zenith", revision=OLD,
                        state="unconfirmed", project="8i:product", fence="1"*32, expires=START+300,
                        task_sha256=b.digest(TASK), url=f"https://github.com/{REPO}/issues/7")
        self.new = dict(self.old, agent="solaris", revision=NEW, failover="solver_timeout",
                        previous=FIRST, fence="2"*32, expires=START+2100)
        self.claim = dict(self.new, state="complete", receipt="4"*64, handoff=dict(head="9"*40))
        self.records = {FIRST:(self.old, OLD), TRANSFER:(self.new, FIRST), LAST:(self.claim, TRANSFER)}
        self.comparison = dict(status="ahead", files=[
            dict(filename=".github/workflows/owner-dispatch.yml", status="modified")])
        self.events = []
        for claim, when in ((self.old, 4), (self.new, 1808)):
            self.event(claim, when, "8i-multi-v1", dict(revision=claim["revision"], task=TASK))
        solution = dict(plan=["Test"], tokens=10, changes=[dict(path="x", old="a", new="b")])
        self.event(self.new, 1890, "8i-solution-v1", dict(solution=solution))
        self.event(self.new, 1930, "8i-review-v1", dict(reviewer="zenith",
                   digest=b.digest(json.dumps(solution, sort_keys=True)),
                   review=dict(approved=True, tokens=4, notes="Good")))

    def event(self, claim, offset, marker, values):
        actor, uid = (b.identity.ACTIONS if marker == "8i-multi-v1" else
                      b.identity.account(values.get("reviewer", claim["agent"])))
        meta = {k:claim[k] for k in ("agent","issue","fence")}
        when = b.stamp(START+offset)
        self.events.append(dict(user=dict(type="Bot", login=actor, id=uid), id=len(self.events)+1,
                                created_at=when, updated_at=when,
                                body=marker+"\n"+json.dumps(dict(meta, **values))))

    def get(self, path, **params):
        if path.startswith("/git/commits/"):
            oid = path.split("/")[-1]
            claim, parent = self.records[oid]
            return dict(sha=oid, parents=[dict(sha=parent)], tree=dict(sha=TREE),
                        message=b.PREFIX+json.dumps(claim))
        if path == "/git/matching-refs/heads/8i-claims/":
            return [dict(ref="refs/heads/8i-claims/issue-7", object=dict(sha=LAST))]
        if path == "/compare/"+OLD+"..."+NEW:
            return self.comparison
        if path == "/issues/7/comments":
            return self.events
        if path == "/issues/7":
            return dict(body=TASK, **getattr(self, "current", {}))
        if path == "/pulls":
            return [dict(user=dict(login="solaris-of-8i[bot]", type="Bot", id=368899376), number=11,
                         created_at=b.stamp(START+1950), draft=False,
                         head=dict(repo=dict(full_name=REPO), sha="9"*40, ref="8i/repair-7"),
                         closed_at=b.stamp(START+2000), merged_at=b.stamp(START+2000))]
        if path == "/issues":
            return []
        self.fail(path)

    def row(self):
        return b.snapshot(self.get, REPO, START, START+2500)["tasks"][0]

    def peer_resume(self, readable=False):
        self.current = dict(state="open")
        self.events = []
        self.old["agent"] = "solaris"
        self.event(self.old, 4, "8i-multi-v1", dict(revision=OLD, task=TASK))
        decision = dict(plan=["Missing evidence"], tokens=6, changes=[])
        self.event(self.old, 100, "8i-solution-v1", dict(solution=decision))
        self.old.update(decision="deferred", consumed=b.digest(json.dumps(decision, sort_keys=True)))
        self.event(self.old, 200, "8i-evidence-reply-v1", dict(reviewer="zenith", evidence="Private detail"))
        peer = self.events[-1]
        if readable:
            marker, raw = peer["body"].split("\n", 1)
            peer["body"] = b.coord_message.encode(marker, json.loads(raw))
        proof = b.digest(self.old["url"] + "\n" + b.coord_message.decode(peer["body"]))
        self.new.pop("previous")
        self.new.pop("failover")
        self.new.update(resumed_from=FIRST, evidence_sha256=proof)
        self.event(self.new, 1801, "8i-multi-v1", dict(revision=NEW, task=TASK))
        retry = dict(decision, tokens=11)
        self.event(self.new, 1880, "8i-solution-v1", dict(solution=retry))
        self.claim.clear()
        self.claim.update(self.new, decision="deferred", consumed=b.digest(json.dumps(retry, sort_keys=True)))

    def test_peer_evidence_resume_counts_both_turns(self):
        for readable in (False, True):
            self.setUp()
            self.peer_resume(readable)
            row = self.row()
            self.assertEqual(row["alerts"], [])
            self.assertEqual(row["status"], "deferred")
            self.assertEqual(row["tokens"], 17)
            self.assertEqual(row["attempt_tokens"], 11)
            self.assertEqual(row["previous_attempt"]["tokens"], 6)
            self.assertEqual(row["previous_attempt"]["evidence_comment"], 3)
            self.assertNotIn("Private detail", json.dumps(row))

    def test_unverified_peer_resume_is_rejected(self):
        for change in (
            lambda: self.events[2].update(updated_at=b.stamp(START + 202)),
            lambda: self.events[2]["user"].update(id=1),
            lambda: self.events[2].update(body="unrelated"),
            lambda: self.old.update(consumed="9"*64),
            lambda: self.old.update(fence=self.new["fence"]),
            lambda: self.old.update(agent="zenith"),
            lambda: self.new.update(task_sha256="8"*64),
            lambda: self.records.update({TRANSFER:(self.new, LAST)}),
            lambda: self.claim.pop("evidence_sha256"),
            lambda: self.claim.update(failover="solver_timeout"),
        ):
            self.setUp()
            self.peer_resume()
            change()
            with self.assertRaises(ValueError):
                self.row()

    def test_readable_receipts_keep_original_digest_and_identity(self):
        expected = b.multi_events(self.get, self.claim)
        for row in self.events:
            marker, raw = row["body"].split("\n", 1)
            row["body"] = b.coord_message.encode(marker, json.loads(raw))
        for event in expected:
            event["sha256"] = b.digest(self.events[event["comment"] - 1]["body"])
        self.assertEqual(b.multi_events(self.get, self.claim), expected)
        self.events[-1]["user"] = dict(self.events[-2]["user"])
        self.events[-2]["updated_at"] = b.stamp(START + 2000)
        self.assertEqual([e["kind"] for e in b.multi_events(self.get, self.claim)], ["order"])

    def test_actor_receipts_are_bound_to_peer_role(self):
        events = b.multi_events(self.get, self.claim)
        self.assertEqual([(e["kind"], e["actor_id"]) for e in events],
                         [("order", 41898282), ("solution", 368899376), ("review", 368899384)])
        self.events[-1]["user"] = dict(self.events[-2]["user"])
        self.events[-2]["user"]["id"] = 368899384
        self.assertEqual([e["kind"] for e in b.multi_events(self.get, self.claim)], ["order"])

    def test_earlier_config_cannot_reopen_old_window(self):
        def get(route, **params):
            self.assertEqual(route, "/commits")
            self.assertEqual(params["path"], ".github/owner/owner_identity.py")
            return [dict(commit=dict(committer=dict(date=b.stamp(START))))]

        self.assertEqual(b.start_at(get, b.stamp(START - 30)), START)
        self.assertEqual(b.start_at(get, b.stamp(START + 30)), START + 30)

    def test_merged_delivery_requires_actual_resolution(self):
        self.current = dict(state="open")
        self.assertEqual(self.row()["outcome"], "merged_unresolved")
        self.current = dict(state="closed", state_reason="not_planned")
        self.assertEqual(self.row()["outcome"], "merged_unresolved")
        self.current["state_reason"] = "completed"
        self.assertEqual(self.row()["outcome"], "resolved")

    def test_history_timing_and_partial_usage(self):
        row = self.row()
        self.assertEqual(row["prs"][0]["actor_id"], 368899376)
        old = row["previous_attempt"]
        self.assertEqual((old["outcome"],old["agent"],row["agent"]),("solver_timeout","zenith","solaris"))
        self.assertEqual(old["claim_commit"],FIRST)
        self.assertEqual((row["first_claimed"],row["claimed"]),(START,START+1800))
        self.assertEqual((row["seconds_to_pr"],row["attempt_seconds_to_pr"]),(1950,150))
        self.assertEqual(row["tokens"],14)
        self.assertEqual(row["attempt_tokens"],14)
        self.assertIsNone(old["tokens"])
        self.assertIsNone(row["total_tokens"])
        self.assertTrue(row["tokens_missing"])
        self.assertEqual(row["alerts"],[])
        self.assertNotIn(TASK,json.dumps(row))
        self.assertNotIn(self.old["fence"],json.dumps(row))

    def test_pending_transfer_has_no_known_usage(self):
        self.events = self.events[:2]
        self.claim.update(state="unconfirmed")
        self.claim.pop("receipt")
        self.claim.pop("handoff")
        row = self.row()
        self.assertIsNone(row["tokens"])
        self.assertIsNone(row["attempt_tokens"])
        self.assertIsNone(row["total_tokens"])

    def test_untrusted_chains(self):
        for change in [
            lambda:self.old.update(previous=LAST),
            lambda:self.old.update(failover="solver_timeout"),
            lambda:self.old.update(consumed="5"*64),
            lambda:self.old.update(agent="solaris"),
            lambda:self.old.update(fence=self.claim["fence"]),
            lambda:self.old.update(expires=START+301),
            lambda:self.old.update(approval="125"),
            lambda:self.old.update(task_sha256="8"*64),
            lambda:self.claim.update(round=2),
            lambda:self.claim.pop("failover"),
            lambda:self.claim.update(failover="another_kind"),
            lambda:self.records.update({TRANSFER:(self.new, LAST)}),
            lambda:self.comparison["files"][0].update(filename="internal/source.go"),
            lambda:self.events.pop(0),
            lambda:self.event(self.old,1801,"8i-solution-v1",dict(solution={})),
        ]:
            self.setUp()
            change()
            with self.assertRaises(ValueError):
                self.row()

    def rebound(self):
        self.idle_sha = "7"*40
        self.old.update(history_sha256="a"*64, transition="1"*32)
        self.idle = dict(self.new, history_sha256="a"*64, transition="2"*32, revision=OLD)
        self.records[self.idle_sha] = (self.idle, FIRST)
        self.records[TRANSFER] = (self.new, self.idle_sha)
        for step in (self.new, self.claim):
            step.update(resumed_from=self.idle_sha, expires=START+2105,
                        transition="3"*32, history_sha256="a"*64)

    def test_rebound_keeps_first_solver_and_one_retry(self):
        self.rebound()
        row = self.row()
        self.assertEqual(row["previous_attempt"]["claim_commit"], FIRST)
        self.assertEqual(row["resumed_from"], self.idle_sha)
        self.assertEqual(row["seconds_to_retry"], 1805)
        self.assertEqual(row["seconds_to_pr"], 1950)
        self.assertEqual(row["tokens"], 14)
        self.assertIsNone(row["total_tokens"])
        self.assertEqual(row["alerts"], [])

    def test_rebind_requires_an_idle_direct_parent(self):
        for change in [
            lambda:self.idle.update(consumed="6"*64),
            lambda:self.idle.update(receipt="6"*64),
            lambda:self.idle.update(run="11"),
            lambda:self.idle.update(resumed_from=LAST),
            lambda:self.idle.update(agent="zenith"),
            lambda:self.idle.update(fence="4"*32),
            lambda:self.idle.update(history_sha256="b"*64),
            lambda:self.idle.update(revision="8"*40),
            lambda:self.idle.update(transition=self.new["transition"]),
            lambda:self.idle.update(expires=START+2099),
            lambda:self.new.pop("resumed_from"),
            lambda:self.claim.pop("resumed_from"),
            lambda:self.claim.update(resumed_from=FIRST),
            lambda:self.records.update({TRANSFER:(self.new,FIRST)}),
            lambda:self.records.update({self.idle_sha:(self.idle,LAST)}),
            lambda:self.comparison["files"].append(dict(filename="lib.py",status="modified")),
            lambda:self.event(self.idle, 1801, "8i-multi-v1", dict(revision=OLD, task=TASK)),
            lambda:self.event(self.idle, 1801, "8i-solution-v1", dict(solution={})),
        ]:
            self.setUp()
            self.rebound()
            change()
            with self.assertRaises(ValueError):
                self.row()


class Deferred(unittest.TestCase):
    def test_no_patch_is_not_delivery_or_timeout(self):
        from unittest.mock import patch
        solution = dict(plan=["Already delivered."], changes=[], tokens=123)
        event = b.multi_event("solution", {"solution": solution}, {"decision": "deferred"})
        claim = dict(issue=1, agent="zenith", state="unconfirmed", approval="1",
                     fence="a"*32, revision="b"*40, expires=START+300, multi=True,
                     decision="deferred", consumed=event["digest"])
        events = [dict(kind="order", time=START), dict(event, time=START+1, comment=123)]
        with patch.object(b, "collect_events", return_value=events):
            row = b.report_claim(lambda path: {"state":"open"}, REPO, claim, START+4000)
        self.assertEqual((row["outcome"], row["tokens"], row["alerts"]), ("deferred", 123, []))
        self.assertNotIn("Already delivered", json.dumps(row))
