"""Merge only one previously linked, reviewed collector fix. No candidate checkout."""
import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import tokenize

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect as c
import owner_peer as peer

q = c.q
COLLECTOR = 'scripts/collect_github_prs.py'
TESTS = 'tests/test_dataset.py'
FILES = {COLLECTOR, TESTS}
PROTECTED = re.compile(
    r'(?i)\b(browser|chrome|frontend|UI|UX|payment|billing|credential|security|secret|OAuth|'
    r'production|release|migration|manual|WIP|do not merge|keep open|hold|defer|business acceptance)\b'
    r'|浏览器|前端|人工|业务验收|暂缓|暂不|不要合并|支付|密钥|安全|上线')


# Every changed field must be derived from its own previous input. In particular
# never let a display field copy identity, auth, licensing or provenance data.
SOURCES = {
    'title': ('title',),
    'changed_files': ('changedFiles',),
    'additions': ('additions',),
    'deletions': ('deletions',),
    'review_count': ('reviews', 'totalCount'),
}


def source_path(node):
    """Recognize literal JSON reads from the current PR, including null-safe reads."""
    if isinstance(node, ast.Name) and node.id == 'pull':
        return ()
    if isinstance(node, ast.Subscript):
        parent, key = node.value, node.slice
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
          and node.func.attr == 'get' and not node.keywords and 1 <= len(node.args) <= 2):
        parent, key = node.func.value, node.args[0]
        if len(node.args) == 2:
            default = node.args[1]
            if not ((isinstance(default, ast.Dict) and not default.keys)
                    or (isinstance(default, ast.Constant) and default.value in (None, 0, ''))):
                return None
    else:
        return None
    base = source_path(parent)
    if base is not None and isinstance(key, ast.Constant) and type(key.value) is str:
        return base + (key.value,)
    return None


def field_expression(node, field):
    """Allow pure whitespace normalization, integer conversion and empty defaults."""
    text = field == 'title'
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2:
        node, fallback = node.values
        if not (isinstance(fallback, ast.Constant) and fallback.value == ('' if text else 0)):
            return False
    if isinstance(node, ast.Call) and not node.keywords:
        if (text and not node.args and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('strip', 'lstrip', 'rstrip')):
            return field_expression(node.func.value, field)
        if (not text and isinstance(node.func, ast.Name) and node.func.id == 'int' and len(node.args) == 1):
            return field_expression(node.args[0], field)
    return source_path(node) == SOURCES[field]


def connection_expression(value):
    """Sorted unique output, optionally ignoring nulls/blank entries or trimming whitespace."""
    if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == 'sorted'):
        return False
    unique = False
    while isinstance(value, ast.Call):
        if (len(value.args) != 1 or value.keywords
                or ast.unparse(value.func) not in ('sorted', 'set', 'list', 'tuple', 'dict.fromkeys')):
            return False
        unique |= ast.unparse(value.func) in ('set', 'dict.fromkeys')
        value = value.args[0]
    if isinstance(value, ast.Name):
        return unique and value.id == 'values'
    if not (isinstance(value, (ast.SetComp, ast.ListComp, ast.GeneratorExp))
            and len(value.generators) == 1 and (unique or isinstance(value, ast.SetComp))):
        return False
    gen = value.generators[0]
    if (gen.is_async or not isinstance(gen.target, ast.Name) or ast.unparse(gen.iter) != 'values'):
        return False
    var = gen.target.id
    return (ast.unparse(value.elt) in {var, var + '.strip()'}
            and all(ast.unparse(cond) in {var, var + ' is not None', var + '.strip()'} for cond in gen.ifs))


def slots(tree):
    """Mask only value expressions. The rest of the entire module must match."""
    found = {}
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        if fn.name == 'collect_connection' and isinstance(fn.body[-1], ast.Return):
            found['connection'] = fn.body[-1].value
            fn.body[-1].value = ast.Constant(None)
        if fn.name == 'collect':
            for statement in ast.walk(fn):
                if not isinstance(statement, ast.Yield) or not isinstance(statement.value, ast.Dict):
                    continue
                for key, obj in zip(statement.value.keys, statement.value.values):
                    if not (isinstance(key, ast.Constant) and key.value == 'pull_request' and isinstance(obj, ast.Dict)):
                        continue
                    for i, name in enumerate(obj.keys):
                        if isinstance(name, ast.Constant) and name.value in SOURCES:
                            q.require(name.value not in found)
                            found[name.value] = obj.values[i]
                            obj.values[i] = ast.Constant(None)
    return found


def collector_only(old, new):
    before, after = ast.parse(old), ast.parse(new)
    previous, proposed = slots(before), slots(after)
    if previous.keys() != proposed.keys() or ast.dump(before) != ast.dump(after):
        return False
    changes = {k for k in previous if ast.dump(previous[k]) != ast.dump(proposed[k])}
    return bool(changes) and all(
        connection_expression(proposed[k]) if k == 'connection'
        else field_expression(previous[k], k) and field_expression(proposed[k], k)
        for k in changes)


def offline_test(fn):
    if (not isinstance(fn, ast.FunctionDef) or not re.fullmatch('test_collector_[a-z0-9_]+', fn.name)
            or fn.decorator_list or fn.returns or ast.unparse(fn.args) != 'self'):
        return False
    calls = set()
    for node in ast.walk(fn):
        if type(node) not in {
            ast.FunctionDef, ast.arguments, ast.arg, ast.Assign, ast.Name, ast.Load, ast.Store,
            ast.Constant, ast.JoinedStr, ast.FormattedValue, ast.Dict, ast.List, ast.Tuple, ast.Subscript,
            ast.Call, ast.keyword, ast.With, ast.withitem, ast.For, ast.Expr, ast.Attribute,
        }:
            return False
        if isinstance(node, ast.Name) and (node.id.startswith('_') or
                (isinstance(node.ctx, ast.Store) and node.id in {'patch', 'self', 'list', 'connection_page'})):
            return False
        if isinstance(node, ast.Attribute) and (not isinstance(node.ctx, ast.Load) or
                ast.unparse(node) not in {'self.collector_fixture', 'self.subTest', 'self.assertEqual',
                                          'patch.object', 'module.collect', 'pulls.append'}):
            return False
        if isinstance(node, ast.Call):
            call = ast.unparse(node.func)
            if call not in {'self.collector_fixture', 'self.subTest', 'connection_page', 'list',
                             'self.assertEqual', 'patch.object', 'module.collect', 'pulls.append'}:
                return False
            if call == 'patch.object' and ([ast.unparse(arg) for arg in node.args] != ['module', "'gh'"]
                                            or [k.arg for k in node.keywords] != ['side_effect']):
                return False
            calls.add(call)
    return {'self.collector_fixture', 'patch.object', 'module.collect', 'self.assertEqual'} <= calls


def regression_only(old, new):
    before, after = ast.parse(old), ast.parse(new)
    def suite(tree):
        node, = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DatasetTest']
        return node
    existing = {n.name for n in suite(before).body if isinstance(n, ast.FunctionDef)}
    updated = suite(after)
    additions = [n for n in updated.body if isinstance(n, ast.FunctionDef) and n.name not in existing]
    updated.body = [n for n in updated.body if n not in additions]
    return (bool(additions) and len({n.name for n in additions}) == len(additions)
            and ast.dump(before) == ast.dump(after) and all(offline_test(n) for n in additions))


def reviewed_files(api, state, solution):
    def read(sha):
        result = api("GET", q.ROOT + "/git/trees/" + sha + "?recursive=1", None)
        q.require(result['truncated'] is False)
        return {row['path']: row for row in result['tree'] if row['type'] != 'tree'}

    def content(row):
        q.require(row['mode'] == '100644' and row['type'] == 'blob' and row['size'] <= 256 * 1024
                  and re.fullmatch(q.HEX40, row['sha']))
        blob = api('GET', q.ROOT + '/git/blobs/' + row['sha'], None)
        q.require(blob['sha'] == row['sha'] and blob['encoding'] == 'base64')
        data = base64.b64decode(blob['content'])
        q.require(tokenize.detect_encoding(io.BytesIO(data).readline)[0] == 'utf-8')
        return data.decode()

    base, head = read(state['revision']), read(state['handoff']['head'])
    if base.keys() != head.keys() or {p for p in base if base[p]['sha'] != head[p]['sha']
                                      or base[p]['mode'] != head[p]['mode']} != FILES:
        return False
    old = {p: content(base[p]) for p in FILES}
    new = {p: content(head[p]) for p in FILES}
    return (peer.checked(old, solution) == new and collector_only(old[COLLECTOR], new[COLLECTOR])
            and regression_only(old[TESTS], new[TESTS]))


def verified(api, state):
    n = state['issue']
    issue = api('GET', q.ROOT + f'/issues/{n}', None)
    if (not c.single_defect(issue) or issue['number'] != n or str(issue['id']) != state['approval']
            or issue['html_url'] != state['url'] or issue['user']['id'] != 61690719
            or issue.get('milestone') or issue['reactions']['-1'] or issue['reactions']['confused']
            or PROTECTED.search(issue['title'] + '\n' + issue['body'])):
        return False
    comments = list(q.pages(api, f'/issues/{n}/comments'))
    for row in comments:
        if (row['user']['type'] != 'Bot' or row['updated_at'] != row['created_at']
                or not (c.identity.matches(row['user'], c.identity.ACTIONS)
                        or c.identity.event_actor(row['user']))
                or row['reactions']['-1'] or row['reactions']['confused']):
            return False
    order, solution, verdict = peer.read(comments, state)
    q.require(order and solution and verdict and order['task'] == issue['title'] + '\n\n' + issue['body'])
    peer.validate_review(order, solution, verdict)
    peer.distinct(order, solution)
    result = dict(order=order, solution=solution, verdict=verdict)
    q.require(hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() == state['consumed'])
    return reviewed_files(api, state, solution)


def linked(api, state):
    """Re-use delivery's signed commit, parent, identity and receipt checks."""
    suffix = f"\n\nCloses #{state['issue']}"
    def original(method, path, body):
        q.require(method == 'GET')
        rows = api(method, path, body)
        if path.startswith(q.ROOT + '/pulls?'):
            return [dict(row, body=row['body'][:-len(suffix)]) for row in rows
                    if len(rows) == 1 and (row['body'] or '').endswith(suffix)]
        return rows
    pr = c.delivery(original, state)
    return dict(pr, body=pr['body'] + suffix) if pr else None


def green(api, head):
    data = api('GET', q.ROOT + '/commits/' + head + '/check-runs?filter=latest&per_page=100', None)
    rows = data['check_runs']
    required = {('validate', 15368), ('Analyze (python)', 15368), ('Analyze (actions)', 15368), ('CodeQL', 57789)}
    return (len(rows) == data['total_count'] and required <= {(r['name'], r['app']['id']) for r in rows}
            and all(r['head_sha'] == head and r['status'] == 'completed' and r['conclusion'] == 'success'
                    for r in rows))


def quiet(api, pr):
    number = pr['number']
    return (not any(pr[k] for k in ('comments', 'review_comments', 'assignees', 'labels', 'milestone',
                                    'requested_reviewers', 'requested_teams', 'locked', 'auto_merge'))
            and not list(q.pages(api, f'/pulls/{number}/reviews'))
            and not list(q.pages(api, f'/issues/{number}/reactions')))


def finish(api, event, env):
    n, branch, head, base = c.context(api, event, env)
    state = q.status(api, n)
    if not (state and state['state'] == 'complete' and state.get('multi') is True
            and state['revision'] == base and state['handoff']['head'] == head
            and state['receipt'] == state['handoff']['digest'] and re.fullmatch('[0-9a-f]{64}', state['receipt'])):
        return 'no receipt'
    q.require(env['GITHUB_ACTOR'] == c.identity.account(state['agent'])[0])
    pr = linked(api, state)
    if not pr or not pr['draft'] or pr['state'] != 'open':
        return 'no new linked draft'
    c.check_pr(pr, pr['number'], branch, head, base, env["GITHUB_ACTOR"])
    target = q.ROOT + f"/pulls/{pr['number']}"

    def unchanged():
        live = api('GET', target, None)
        c.check_pr(live, pr['number'], branch, head, base, env["GITHUB_ACTOR"])
        q.require(all(live[k] == pr[k] for k in ('node_id', 'title', 'body'))
                  and q.head(api, n) == state['oid'])
        return live

    if not quiet(api, unchanged()) or not verified(api, state):
        return 'manual review'
    for delay in (0, 5, 10, 20, 40, 60):
        time.sleep(delay)
        if green(api, head):
            break
    else:
        return 'checks pending or unsuccessful'
    live = unchanged()
    if not live['draft'] or not quiet(api, live):
        return 'review activity'
    mutation = """mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id}){
        pullRequest{id isDraft headRefOid baseRefOid}}}"""
    reply = api('POST', '/graphql', dict(query=mutation, variables=dict(id=pr['node_id'])))
    q.require(not reply.get('errors') and reply['data']['markPullRequestReadyForReview']['pullRequest'] ==
              dict(id=pr['node_id'], isDraft=False, headRefOid=head, baseRefOid=base))
    for delay in (3, 6, 12, 24, 36):
        time.sleep(delay)
        live = unchanged()
        if not quiet(api, live):
            return 'review activity'
        if not live['draft'] and live['mergeable'] is True and live['mergeable_state'] == 'clean' and green(api, head):
            break
    else:
        return 'branch policy or checks pending'
    if not verified(api, state) or not green(api, head):
        return 'hold after revalidation'
    live = unchanged()
    if not (not live['draft'] and live['mergeable'] is True and live['mergeable_state'] == 'clean' and quiet(api, live)):
        return 'policy changed'
    result = api('PUT', target + '/merge', dict(sha=head, merge_method='squash'))
    q.require(result['merged'] is True and re.fullmatch(q.HEX40, result['sha']))
    saved = api('GET', target, None)
    q.require(saved['merged'] is True and saved['merge_commit_sha'] == result['sha'] and saved['head']['sha'] == head)
    # GitHub may take a moment to process the closing keyword. Never force-close.
    for delay in (0, 2, 5):
        time.sleep(delay)
        item = api('GET', q.ROOT + f'/issues/{n}', None)
        if item['state'] == 'closed' and item['state_reason'] == 'completed':
            return 'merged verified collector fix; issue completed'
    return 'merged verified collector fix; closure pending'


if __name__ == '__main__':
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    print(finish(c.github_api(os.environ.pop('GH_TOKEN')), event, os.environ))
