"""Retire a verified second rejection. Never consume, close, or reissue an order."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '.owner-control'))
from product.github_apps import multi_queue as queue, owner_doctor, owner_identity, owner_queue as q
from product.github_apps.installer import github_api
import owner_peer as peer

WORKING = 'agent:working'
BLOCKED = 'agent:blocked'


def evidence(state, rows):
    if (state.get('state') != 'unconfirmed' or state.get('multi') is not True
            or state.get('round') != 2 or any(k in state for k in ('run', 'consumed', 'handoff', 'receipt'))):
        return None
    order, solution, verdict = peer.read(rows, state)
    if not verdict or verdict['review']['approved'] is not False:
        return None
    # Check the verdict at its server timestamp. A delayed observer must not
    # retire a late verdict or lose a valid one solely because CI was queued.
    reviews = [r for r in rows if owner_identity.worker(r.get('user'), verdict['reviewer'])
               and r['body'].startswith(peer.REVIEW)
               and json.loads(r['body'][len(peer.REVIEW):]) == verdict]
    q.require(len(reviews) == 1)
    review = reviews[0]
    q.require(review['created_at'] == review['updated_at'])
    when = int(datetime.fromisoformat(review['created_at'].replace('Z', '+00:00')).timestamp())
    q.require(when >= state['expires'] - q.LEASE_SECONDS)
    diagnosis = owner_doctor.diagnose(state, order, solution, verdict, now=when)
    if diagnosis['reason'] != 'revision_rejected':
        return None
    notes = verdict['review']['notes']
    return dict(reason=diagnosis['reason'], review=review['id'], key=diagnosis['key'],
                notes=hashlib.sha256(notes.encode()).hexdigest(),
                category='changes_requested')


def retire(api):
    slot = queue.slot(api)
    if not slot:
        return
    n = slot['issue']
    state = q.status(api, n)
    if not state or state.get('round') != 2 or state['state'] != 'unconfirmed':
        return
    route = f'/issues/{n}'
    def labels():
        item = api('GET', q.ROOT + route, None)
        q.require(item['state'] == 'open' and str(item['id']) == state['approval']
                  and item['html_url'] == state['url'] and not item['assignees'] and not item['locked']
                  and hashlib.sha256((item['title']+'\n\n'+(item['body'] or '')).encode()).hexdigest() == state['task_sha256'])
        return {x['name'] for x in item['labels']}
    def unchanged():
        q.require(q.head(api, n) == state['oid'] and queue.slot(api) == slot)
    names = labels()
    if WORKING not in names:
        return
    events = [e for e in q.pages(api, route + '/events')
              if e['event'] in ('labeled','unlabeled') and e['label']['name'] == WORKING]
    q.require(events and events[-1]['event'] == 'labeled'
              and owner_identity.matches(events[-1]['actor'], owner_identity.ACTIONS))
    result = evidence(state, list(q.pages(api, route + '/comments')))
    if not result:
        return
    released = dict(issue=n, fence=result['key'][:32], expires=0)
    if 'hold' not in state:
        q.require(slot['issue'] == n and slot['fence'] == state['fence']
                  and slot['expires'] == state['expires'] and not queue.superseded(api, state))
        unchanged()
        saved = q.advance(api, state, dict(state, hold=result))
        q.require(saved)
        state = saved
    q.require(state['hold'] == result)
    unchanged()
    if slot['fence'] == state['fence'] and slot['expires'] == state['expires']:
        q.require(queue.acquire(api, slot, released))
        slot = queue.slot(api)
    q.require(all(slot[k] == v for k,v in released.items()))
    unchanged()
    if BLOCKED not in labels():
        api('POST', q.ROOT + route + '/labels', dict(labels=[BLOCKED]))
    unchanged()
    q.require(BLOCKED in labels())
    api('DELETE', q.ROOT + route + '/labels/agent%3Aworking', None)
    names = labels()
    q.require(BLOCKED in names and WORKING not in names and q.head(api, n) == state['oid'])
    return dict(issue=n, **result)


if __name__ == '__main__':
    q.require(os.environ['GITHUB_REF'] == 'refs/heads/main' and os.environ['GITHUB_REF_PROTECTED'] == 'true'
              and os.environ['GITHUB_EVENT_NAME'] in ('workflow_run', 'workflow_dispatch')
              and q.REPO == 're8ch/Emprico' and q.SCOPE == 're8ch/id-1461281689')
    record = retire(github_api(os.environ.pop('GH_TOKEN')))
    if record:
        print(json.dumps(record, sort_keys=True))
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
            print(f"Issue #{record['issue']} blocked after peer review. {record['category']}. "
                  f"[Review]({q.valid_issue(record['issue'])}#issuecomment-{record['review']})", file=output)
