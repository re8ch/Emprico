import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, OWNER_PRODUCT="1", GITHUB_REPOSITORY="re8ch/Emprico",
                GITHUB_REPOSITORY_ID="1461281689"):
    import present as p


class Present(unittest.TestCase):
    def setUp(self):
        self.raw = "Refs #76\n\nWorker: zenith\n\nReceipt: 10/1"
        repo = dict(full_name=p.q.REPO)
        self.pr = dict(number=77, title="8i zenith repair for #76", state="closed", merged_at="date",
                       updated_at="now", commits=1, merged=True,
                       head=dict(ref="8i/repair-76", repo=repo, sha="a"*40),
                       base=dict(ref="main", repo=repo), body=self.raw+"\n\nCloses #76",
                       user=dict(type="Bot", id=368899384, login="zenith-of-8i[bot]"))
        self.signed = dict(self.pr, body=self.raw)
        self.solution = dict(plan=["Reject malformed repository names before fetching."])
        verdict = dict(reviewer="solaris", review=dict(approved=True, notes="OK", tokens=1),
                       digest=p.peer.digest(self.solution))
        values = dict(order=dict(agent="zenith"), solution=self.solution, verdict=verdict)
        self.state = dict(issue=76, agent="zenith", multi=True, state="complete", oid="o",
                          handoff=dict(head="a"*40), consumed=p.peer.digest(values))
        for obj, attr, result in [(p.q, "status", self.state), (p.q, "head", "o"),
                                  (p.owner_integrate, "receipt", self.signed),
                                  (p.peer, "read", tuple(values.values()))]:
            override = patch.object(obj, attr, return_value=result)
            override.start()
            self.addCleanup(override.stop)
        self.edits = []
        self.live = dict(self.pr)

    def api(self, method, path, data):
        self.assertEqual(path, p.q.ROOT+"/pulls/77")
        if method == "GET":
            return dict(self.live)
        self.assertEqual(method, "PATCH")
        self.assertEqual(set(data), {"body"})
        self.edits.append(data["body"])
        self.live.update(data)

    def test_preserve_links_and_skip_replay(self):
        for link in ("Closes #76", "Refs #76"):
            self.pr["body"] = self.raw + ("\n\n"+link if link.startswith("Closes") else "")
            self.live = dict(self.pr)
            self.edits.clear()
            p.present(self.api, self.pr)
            p.present(self.api, self.live)
            self.assertEqual(self.edits, ["Reject malformed repository names before fetching.\n\n"+link])

    def test_no_change_after_drift(self):
        for changed in [dict(merged_at=None), dict(state="open"), dict(title="Manual"),
                        dict(body=self.pr["body"]+"\nMy notes"), dict(body=self.raw+"\n\nCloses #99"),
                        dict(user=dict(type="User", login="human", id=4))]:
            p.present(self.api, dict(self.pr, **changed))
        self.live["body"] += "\nEdited during verification"
        p.present(self.api, self.pr)
        self.assertFalse(self.edits)

    def test_changed_merge_timestamp(self):
        # The broker's GitHub REST version exposes merged_at on both responses.
        self.live["merged_at"] = "changed"
        p.present(self.api, self.pr)
        self.assertFalse(self.edits)

    def test_only_completed_reviewed_delivery(self):
        self.state["state"] = "unconfirmed"
        p.present(self.api, self.pr)
        self.state.update(state="complete", consumed="other")
        p.present(self.api, self.pr)
        self.assertFalse(self.edits)

    def test_no_extra_mentions_or_links(self):
        for text in ["Closes #222", "@someone", "[go](url)", "Receipt: 33/2", "d"*64]:
            self.assertIsNone(p.describe(dict(plan=[text]), "Refs #76"))
