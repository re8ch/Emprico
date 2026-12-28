"""Offline merge gate tests. No repository or workflow writes."""
import copy
from unittest import TestCase
from unittest.mock import patch

import test_collect as fixture
import finish as f


class Guard(TestCase):
    def setUp(self):
        self.base = fixture.Collect()
        self.base.setUp()
        self.base.leaf()
        self.base.link()
        self.base.pr.update(node_id='PR', comments=0, review_comments=0, assignees=[], labels=[], locked=False,
                            milestone=None, requested_reviewers=[], requested_teams=[], auto_merge=None,
                            mergeable=True, mergeable_state='clean')
        self.base.issue.update(user=dict(id=61690719), reactions={'-1': 0, 'confused': 0})
        for row in self.base.rows:
            row['user']['id'] = 41898282 if row['user']['login'] == f.peer.ACTIONS else 368531144
            row['reactions'] = {'-1': 0, 'confused': 0}
        self.writes = []
        self.checks = [dict(head_sha=fixture.HEAD, status='completed', conclusion='success',
                       name=name, app=dict(id=57789 if name == 'CodeQL' else 15368))
                       for name in ('validate', 'Analyze (python)', 'Analyze (actions)', 'CodeQL')]
        self.reviews = []
        self.after_ready = lambda: None

    def api(self, method, path, data):
        route = path.removeprefix(f.q.ROOT).split('?')[0]
        if method == 'GET':
            if route == '/issues/7/comments':
                return self.base.rows
            if route == '/pulls/8/reviews':
                return self.reviews
            if route == '/issues/8/reactions':
                return []
            if route == '/pulls/8':
                return copy.deepcopy(self.base.pr)
            if route == '/commits/' + fixture.HEAD + '/check-runs':
                return dict(check_runs=self.checks, total_count=len(self.checks))
            return self.base.api(method, path, data)
        self.writes.append((method, route))
        if method == 'POST':
            self.assertEqual(route, '/graphql')
            self.assertIn('markPullRequestReadyForReview', data['query'])
            self.assertEqual(data['variables'], dict(id='PR'))
            self.base.pr.update(draft=False)
            self.after_ready()
            return dict(data=dict(markPullRequestReadyForReview=dict(pullRequest=dict(
                id='PR', isDraft=False, headRefOid=fixture.HEAD, baseRefOid=fixture.BASE))))
        self.assertEqual((method, route), ('PUT', '/pulls/8/merge'))
        self.assertEqual(data, dict(sha=fixture.HEAD, merge_method='squash'))
        self.base.pr.update(merged=True, merge_commit_sha='f' * 40)
        self.base.issue.update(state='closed', state_reason='completed')
        return dict(merged=True, sha='f' * 40)

    def run_finish(self):
        with patch.object(f.time, 'sleep'), patch.object(f, 'reviewed_files', return_value=True):
            return f.finish(self.api, self.base.event, self.base.env)

    def test_success_no_approval_or_direct_close(self):
        self.assertIn('issue completed', self.run_finish())
        self.assertEqual(self.writes, [('POST', '/graphql'), ('PUT', '/pulls/8/merge')])
        self.assertEqual(self.run_finish(), 'no new linked draft')
        self.assertEqual(len(self.writes), 2)

    def test_hold_on_ci_or_user_activity(self):
        for row, update in [
                (self.base.pr, dict(comments=1)), (self.base.pr, dict(requested_reviewers=['reviewer'])),
                (self.base.issue, dict(body='Requires manual browser acceptance.')),
                (self.base.issue, dict(reactions={'-1': 1, 'confused': 0})),
                (self.checks[0], dict(conclusion='failure')), (self.checks[0], dict(head_sha='c'*40)),
                (self.checks[-1], dict(app=dict(id=1)))]:
            with self.subTest(update=update), patch.dict(row, update):
                self.run_finish()
                self.assertFalse(self.writes)
        self.reviews.append(dict(state='CHANGES_REQUESTED'))
        self.assertEqual(self.run_finish(), 'manual review')
        self.assertFalse(self.writes)

    def test_no_merge_on_head_race(self):
        self.after_ready = lambda: self.base.pr['head'].update(sha='c' * 40)
        with self.assertRaises(ValueError):
            self.run_finish()
        self.assertEqual(self.writes, [('POST', '/graphql')])

    def test_branch_rule_and_late_objection(self):
        self.after_ready = lambda: self.base.pr.update(mergeable_state='blocked')
        self.assertIn('policy', self.run_finish())
        self.assertEqual(self.writes, [('POST', '/graphql')])
        self.base.pr.update(draft=True, mergeable_state='clean')
        self.after_ready = lambda: self.reviews.append(dict(state='CHANGES_REQUESTED'))
        self.assertEqual(self.run_finish(), 'review activity')
        self.assertEqual(self.writes, [('POST', '/graphql')] * 2)

    def test_unverified_receipt(self):
        self.base.pr['body'] += '\nAdditional instructions'
        self.assertEqual(self.run_finish(), 'no new linked draft')
        self.assertFalse(self.writes)

    def test_collector_scope(self):
        old = 'def collect_connection(values):\n    return sorted(values)\n'
        new = old.replace('sorted(values)', 'sorted(set(values))')
        self.assertTrue(f.collector_only(old, new))
        for modified in (new + 'send()\n', new.replace('set', 'gh'), new.replace('set(values)', 'set([1])'),
                         new.replace('return', 'save(); return')):
            self.assertFalse(f.collector_only(old, modified))
        self.assertFalse(f.collector_only('def collect(): pass', new))

    def test_connection_filters_and_trimming(self):
        source = 'def collect_connection(values):\n    return sorted(set(values))\n'
        for value in ('sorted({v.strip() for v in values if v})',
                      'sorted(set(x for x in values if x is not None))',
                      'sorted(dict.fromkeys([v for v in values if v]))'):
            self.assertTrue(f.collector_only(source, source.replace('sorted(set(values))', value)))
        for blocked in ('sorted({v for v in credentials})', 'sorted(set(map(fetch, values)))',
                        'sorted({v for v in values if print(v)})', 'sorted(values)'):
            self.assertFalse(f.collector_only(source, source.replace('sorted(set(values))', blocked)))

    def test_real_output_slots_and_boundary(self):
        # Fixed old syntax stays useful after a legitimate field correction lands.
        original = '''
def collect(repository, limit, collected_at):
    payload = gh("api", "graphql")
    for pull in payload:
        yield {
            "source": {"repository": canonical_repository},
            "pull_request": {
                "title": pull["title"],
                "review_count": pull["reviews"]["totalCount"],
                "changed_files": pull["changedFiles"],
                "additions": pull["additions"],
            },
            "license": {"training_eligible": False},
        }
'''
        for old, new in [
            ('pull["title"]', 'pull["title"].strip()'),
            ('pull["additions"]', 'int(pull.get("additions") or 0)'),
            ('pull["changedFiles"]', 'pull.get("changedFiles", 0)'),
            ('pull["reviews"]["totalCount"]', 'pull.get("reviews", {}).get("totalCount", 0)'),
        ]:
            with self.subTest(expression=new):
                self.assertTrue(f.collector_only(original, original.replace(old, new)))
        for old, new in [
            ('pull["title"]', 'pull["url"]'),
            ('pull["additions"]', 'pull.get("deletions", 0)'),
            ('pull["title"]', 'gh("api", "users")'),
            ('pull["title"]', 'pull.get("title", open("data"))'),
            ('pull["title"]', 'pull["title"].replace("X","")'),
            ('"training_eligible": False', '"training_eligible": True'),
            ('"repository": canonical_repository', '"repository": repository'),
            ('"api", "graphql"', '"api", "arbitrary"'),
        ]:
            with self.subTest(expression=new):
                self.assertFalse(f.collector_only(original, original.replace(old, new)))
        self.assertFalse(f.collector_only(original, original.replace('pull["title"]', 'pull["title"].strip()')
                                          + 'print("side effect")\n'))

    def test_regression_scope(self):
        old = 'class DatasetTest:\n    def test_kept(self): pass\n'
        new = old + '''
    def test_collector_bug(self):
        module, timestamp, payload = self.collector_fixture()
        with patch.object(module, "gh", side_effect=[payload]):
            records = module.collect("example/repo", 1, timestamp)
        self.assertEqual(list(records), [])
'''
        self.assertTrue(f.regression_only(old, new))
        for bad in (new.replace('pass', 'return'), new.replace('module.collect', 'subprocess.run'),
                    new.replace('self.assertEqual', 'self.skipTest'), new + 'import os\n'):
            self.assertFalse(f.regression_only(old, bad))
