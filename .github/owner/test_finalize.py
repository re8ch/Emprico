import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import finalize as f


class TestFinalization(unittest.TestCase):
    def setUp(self):
        self.issue = dict(number=7, id=22, title="Fix an error", body="Fix this", state="open",
                          html_url="https://github.com/a/b/issues/7", updated_at="now",
                          sub_issues_summary=dict(total=0), labels=[], locked=False, assignees=[])
        self.claim = dict(multi=True, state="complete", issue=7, approval="22", url=self.issue["html_url"],
                          task_sha256=f.b.digest("Fix an error\n\nFix this"), revision="a"*40, agent="zenith",
                          receipt="1"*64, handoff=dict(head="b"*40, digest="1"*64))
        repo = dict(full_name="a/b")
        self.pr = dict(number=8, merged=True, merged_at="now", created_at="before", commits=1,
                       user=dict(type="Bot", login="zenith-of-8i[bot]", id=368899384),
                       head=dict(ref="8i/repair-7", sha="b"*40, repo=repo), base=dict(ref="main", repo=repo))
        self.commit = dict(sha="b"*40, parents=[dict(sha="a"*40)],
                           author=dict(type="Bot", login="github-actions[bot]", id=41898282),
                           commit=dict(verification=dict(verified=True),
                                       message="8i zenith repair for #7\n\nReviewed patch SHA256 " + "1"*64))
        self.api = {"/pulls": [self.pr], "/pulls/8": self.pr, "/commits/"+"b"*40: self.commit,
                    "/issues/7": self.issue, "/issues/7/events": [], "/issues/7/comments": []}

    def eligible(self):
        return f.eligible(lambda path, **kw: self.api[path], "a/b", self.issue, self.claim)

    def test_leaf(self):
        self.assertTrue(self.eligible())
        for changes in (dict(locked=True), dict(body="edited"), dict(assignees=["someone"]),
                        dict(sub_issues_summary=dict(total=1)), dict(state="closed"),
                        dict(labels=[dict(name="tracking")])):
            original = self.issue.copy()
            self.issue.update(changes)
            self.assertFalse(self.eligible())
            self.issue.update(original)
        self.assertFalse(f.leaf(dict(self.issue, title="Parent task")))
        self.assertFalse(f.leaf(dict(self.issue, body="- [ ] more")))

    def test_require_exact_delivery(self):
        for field, value in (("merged", False), ("commits", 2), ("user", {})):
            old = self.pr[field]
            self.pr[field] = value
            self.assertFalse(self.eligible())
            self.pr[field] = old
        self.commit["commit"]["verification"]["verified"] = False
        self.assertFalse(self.eligible())

    def test_user_override(self):
        self.api["/issues/7/events"] = [dict(event="reopened")]
        self.assertFalse(self.eligible())
        self.api["/issues/7/events"] = []
        self.api["/issues/7/comments"] = [dict(user=dict(type="User"), created_at="now")]
        self.assertFalse(self.eligible())


if __name__ == "__main__":
    unittest.main()
