"""Run alongside review_hold.py with the pinned control checkout."""
import hashlib
from unittest import TestCase
from unittest.mock import patch

import review_hold as h


class TestHold(TestCase):
    def setUp(self):
        self.state = dict(issue=5, state='unconfirmed', round=2, multi=True, oid='old',
                          url='url', approval='1', fence='f'*32, expires=500,
                          task_sha256=hashlib.sha256(b'title\n\nbody').hexdigest())
        self.slot = dict(issue=5, oid='slot', fence='f'*32, expires=500)
        self.names = {h.WORKING, 'task'}
        self.writes = []
        def advance(api, old, updated):
            self.state = dict(updated, oid='new')
            return self.state
        def acquire(api, old, updated):
            self.slot = dict(updated, oid='released')
            return True
        self.enterContext(patch.object(h.queue, 'slot', lambda api: self.slot))
        self.enterContext(patch.object(h.q, 'status', lambda api, n: self.state))
        self.enterContext(patch.object(h.q, 'head', lambda api, n: self.state['oid']))
        self.enterContext(patch.object(h.q, 'pages', lambda *a: [dict(event='labeled',
            label=dict(name=h.WORKING), actor=dict(type='Bot', id=41898282, login='github-actions[bot]'))]))
        self.enterContext(patch.object(h.q, 'advance', advance))
        self.enterContext(patch.object(h.queue, 'acquire', acquire))
        self.enterContext(patch.object(h.queue, 'superseded', lambda *_: False))
        self.enterContext(patch.object(h, 'evidence', lambda *_: dict(key='c'*64, reason='revision_rejected')))

    def api(self, method, path, data):
        if method == 'GET':
            return dict(state='open', id=1, html_url='url', title='title', body='body',
                        locked=False, assignees=[], labels=[dict(name=x) for x in self.names])
        self.writes.append(method)
        if method == 'POST':
            self.names.update(data['labels'])
        elif method == 'DELETE':
            self.names.remove(h.WORKING)

    def test_release_and_repeat(self):
        self.assertEqual(h.retire(self.api)['issue'], 5)
        self.assertEqual(self.names, {'task', h.BLOCKED})
        self.assertEqual(self.state['state'], 'unconfirmed')
        self.assertEqual(self.slot['expires'], 0)
        self.assertNotEqual(self.slot['fence'], self.state['fence'])
        self.assertIsNone(h.retire(self.api))
        self.assertEqual(self.writes, ['POST', 'DELETE'])

    def test_changed_head_no_write(self):
        with patch.object(h.q, 'head', return_value='changed'), self.assertRaises(ValueError):
            h.retire(self.api)
        self.assertFalse(self.writes)

    def test_slot_changed_no_label_mutation(self):
        with patch.object(h.queue, 'acquire', return_value=False), self.assertRaises(ValueError):
            h.retire(self.api)
        self.assertFalse(self.writes)

    def test_prior_complete_not_overwritten(self):
        self.state.update(state='complete')
        self.assertIsNone(h.retire(self.api))
        self.assertNotIn('hold', self.state)

    def test_first_rejection_not_blocked(self):
        self.state.update(round=1)
        self.assertIsNone(h.retire(self.api))
        self.assertNotIn('hold', self.state)

    def test_retry_label_cleanup_after_interruption(self):
        with patch.object(h.queue, 'acquire', return_value=False), self.assertRaises(ValueError):
            h.retire(self.api)
        self.assertEqual(h.retire(self.api)['issue'], 5)
        self.assertEqual(self.names, {'task', h.BLOCKED})


class TestEvidence(TestCase):
    def test_generic_rejection_records_only_hash_and_review(self):
        import json
        notes = "The regression test does not cover empty input"
        verdict = dict(reviewer="solaris", review=dict(approved=False, notes=notes))
        state = dict(state="unconfirmed", multi=True, round=2, expires=500)
        when = "1970-01-01T00:05:10Z"
        review = dict(user=dict(type="Bot", login="solaris-of-8i[bot]", id=368899376),
                      body=h.peer.REVIEW+json.dumps(verdict), created_at=when, updated_at=when, id=7)
        with patch.object(h.peer, "read", return_value=({}, {}, verdict)), patch.object(
                h.owner_doctor, "diagnose", return_value=dict(reason="revision_rejected", key="b"*64)):
            result = h.evidence(state, [review])
            self.assertEqual(result["category"], "changes_requested")
            self.assertEqual(result["review"], 7)
            self.assertEqual(result["notes"], hashlib.sha256(notes.encode()).hexdigest())
            self.assertIsNone(h.evidence(dict(state, consumed="x"), [review]))
            with self.assertRaises(ValueError):
                h.evidence(state, [dict(review, updated_at="modified")])
            verdict["review"]["approved"] = True
            self.assertIsNone(h.evidence(state, [review]))
