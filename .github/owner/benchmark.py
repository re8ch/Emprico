"""Read-only seven-day audit of this repository's R640 repair queue.

No issue bodies, source, prompts, patches, logs, or bearer credentials are
persisted here. Stable GitHub IDs and content hashes link back to the originals
under the repository's own access policy. A hash is not a backup of a body.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_identity as identity
import coord_message

WINDOW = 7 * 86400
PENDING = 1800
AGENTS = identity.WORKERS
WORKFLOW = ".github/workflows/owner-benchmark.yml"
PREFIX = "8i owner queue v1\n"


def require(ok):
    if not ok:
        raise ValueError("missing or inconsistent benchmark evidence")


def epoch(value):
    instant = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(instant.tzinfo)
    return int(instant.timestamp())


def stamp(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def number(value):
    require(type(value) is int and 0 < value < 2**63)
    return value


def hex_id(value, length=40):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{%d}" % length, value))
    return value


def pages(get, route, **params):
    for page in range(1, 101):
        rows = get(route, page=page, per_page=100, **params)
        require(isinstance(rows, list))
        yield from rows
        if len(rows) < 100:
            return
    raise ValueError("incomplete benchmark pagination")


def start_at(get, configured):
    commits = list(pages(get, "/commits", path=".github/owner/owner_identity.py"))
    require(commits)
    cutover = epoch(commits[-1]["commit"]["committer"]["date"])
    return max(cutover, epoch(configured)) if configured else cutover


MULTI = {
    "8i-multi-v1": "order",
    "8i-solution-v1": "solution",
    "8i-review-v1": "review",
}


def token_count(value):
    require(type(value) is int and 0 <= value < 2**63)
    return value


def multi_event(kind, obj, claim):
    if kind == "order":
        require(obj["revision"] == claim["revision"])
        task = digest(obj["task"])
        require(task == claim.get("task_sha256", task))
        item = dict(kind=kind, task=task)
        if claim.get("round") == 2 and "feedback_sha256" in claim:
            feedback = obj["feedback"]
            require(set(feedback) == {"solution", "notes"})
            checksum = digest(json.dumps(feedback, sort_keys=True))
            require(checksum == hex_id(claim["feedback_sha256"], 64))
            item.update(feedback_sha256=checksum, notes=digest(feedback["notes"]),
                        solution=digest(json.dumps(feedback["solution"], sort_keys=True)))
        return item
    if kind == "solution":
        solution = obj["solution"]
        plan, changes = solution["plan"], solution["changes"]
        require(isinstance(plan, list) and plan and isinstance(changes, list) and (changes or claim.get("decision") == "deferred"))
        return dict(kind=kind, digest=digest(json.dumps(solution, sort_keys=True)),
                    tokens=token_count(solution["tokens"]), plan=[digest(step) for step in plan],
                    changes=[dict(path=digest(c["path"]), before=digest(c["old"]),
                                  after=digest(c["new"])) for c in changes])
    review = obj["review"]
    require(obj["reviewer"] in AGENTS and obj["reviewer"] != claim["agent"]
            and type(review["approved"]) is bool)
    return dict(kind=kind, reviewer=obj["reviewer"], digest=hex_id(obj["digest"], 64),
                approved=review["approved"], notes=digest(review["notes"]),
                tokens=token_count(review["tokens"]))


def multi_events(get, claim):
    events = []
    seen = set()
    for row in pages(get, f'/issues/{number(claim["issue"])}/comments'):
        author = row.get("user") or {}
        body = row.get("body") or ""
        marker, sep, payload = coord_message.decode(body).partition("\n")
        kind = MULTI.get(marker)
        if kind == "order":
            if not identity.matches(author, identity.ACTIONS):
                continue
        elif kind == "solution":
            if not identity.worker(author, claim["agent"]):
                continue
        elif not identity.event_actor(author) or identity.worker(author, claim["agent"]):
            continue
        if not kind or not sep or author.get("type") != "Bot" or row["created_at"] != row["updated_at"]:
            continue
        event = dict(actor=author["login"], actor_id=author["id"], comment=number(row["id"]), time=epoch(row["created_at"]), sha256=digest(body))
        try:
            obj = json.loads(payload)
            if not isinstance(obj, dict) or any(obj.get(k) != claim[k] for k in ("issue", "agent", "fence")):
                continue
            event.update(multi_event(kind, obj, claim))
        except (AttributeError, TypeError, ValueError, KeyError, RecursionError):
            # Never echo private data, including malformed reply contents.
            event.update(kind="invalid")
        # Pagination can repeat one comment. A new comment with identical
        # content is a distinct delivery and must still raise an alert.
        key = (event["comment"], event["sha256"])
        if key not in seen:
            seen.add(key)
            events.append(event)
    return sorted(events, key=lambda item: (item["time"], item["comment"]))


def summarize_multi(row):
    alerts = row["alerts"]
    unique = {}
    for event in row["events"]:
        kind = event["kind"]
        if kind == "invalid":
            if "invalid_receipt" not in alerts:
                alerts.append("invalid_receipt")
            continue
        if kind in unique:
            if "duplicate_dispatch_or_reply" not in alerts:
                alerts.append("duplicate_dispatch_or_reply")
            continue
        unique[kind] = event
    # Retain every observation for audit, count at most one turn per role.
    row["tokens"] = sum(e.get("tokens", 0) for e in unique.values())
    order, solution, review = (unique.get(k) for k in ("order", "solution", "review"))
    if (solution or review) and not order:
        alerts.append("missing_order")
    if solution:
        if any(c["before"] == c["after"] for c in solution["changes"]):
            alerts.append("unchanged_result")
        if order and order["time"] <= solution["time"]:
            row["seconds_to_solution"] = solution["time"] - order["time"]
    if review:
        if not solution or review["digest"] != solution["digest"]:
            alerts.append("review_digest_mismatch")
        elif solution["time"] <= review["time"]:
            row["seconds_to_review"] = review["time"] - solution["time"]
    if any(e["kind"] == "review" and not e["approved"] for e in row["events"]):
        alerts.append("review_rejected")
    if list(unique) != [k for k in ("order", "solution", "review") if k in unique]:
        alerts.append("receipt_out_of_order")
    return bool(order and solution and review and review["approved"] and not alerts)


def collect_events(get, claim):
    if claim.get("multi") is True:
        return multi_events(get, claim)
    issue = number(claim["issue"])
    events = []
    for row in pages(get, f"/issues/{issue}/comments"):
        author = row.get("user") or {}
        if author.get("type") != "Bot" or row["created_at"] != row["updated_at"]:
            continue
        marker = ("8i-order-v1" if identity.matches(author, identity.ACTIONS)
                  else "8i-result-v1" if identity.worker(author, claim["agent"]) else None)
        body = row.get("body") or ""
        if not marker or not body.startswith(marker + "\n"):
            continue
        obj = json.loads(body.split("\n", 1)[1])
        if any(obj.get(k) != claim[k] for k in ("issue", "agent", "fence")):
            continue
        item = dict(comment=number(row["id"]), time=epoch(row["created_at"]), sha256=digest(body))
        if marker == "8i-order-v1":
            item.update(kind="order", task=digest(obj["description"]), path=digest(obj["path"]),
                        first=number(obj["first"]), last=number(obj["last"]))
        else:
            edit = obj["edit"]
            item.update(kind="result", before=digest(edit["old"]), after=digest(edit["new"]),
                        source=hex_id(edit["digest"], 64))
            if obj.get("tokens") is not None:
                item["tokens"] = number(obj["tokens"])
        events.append(item)
    return events


def run_evidence(get, run, agent, multi=False):
    run = number(int(run))
    info = get(f"/actions/runs/{run}")
    require(info["path"] == ".github/workflows/owner-dispatch.yml")
    jobs = get(f"/actions/runs/{run}/jobs", per_page=100)
    require(jobs["total_count"] == len(jobs["jobs"]))
    steps = []
    expected = (("coordinator", "test", "publish") if multi else
                (f"claim_{agent}", f"test_{agent}", f"publish_{agent}"))
    for job in jobs["jobs"]:
        if job["name"] not in expected:
            continue
        conclusion = job["conclusion"]
        require(conclusion in (None, "success", "failure", "cancelled", "skipped", "timed_out",
                               "action_required", "stale", "neutral", "startup_failure"))
        steps.append(dict(job=number(job["id"]), name=job["name"], conclusion=conclusion,
                          started=epoch(job["started_at"]) if job["started_at"] else None,
                          finished=epoch(job["completed_at"]) if job["completed_at"] else None))
    return dict(id=run, attempt=number(info["run_attempt"]), jobs=steps)


def previous_attempt(get, claim):
    """Replay exactly one earlier attempt. Never follow a chain of retries."""
    require(claim.get("multi") is True and claim.get("round") == 2)
    oid = hex_id(claim["previous"])
    commit = get("/git/commits/" + oid)
    require(commit.get("sha", oid) == oid and commit["message"].startswith(PREFIX))
    prior = json.loads(commit["message"][len(PREFIX):])
    require(prior.get("multi") is True and prior.get("round", 1) == 1 and "previous" not in prior and "failover" not in prior
            and number(prior["issue"]) == claim["issue"] and prior["agent"] == claim["agent"]
            and hex_id(prior["fence"], 32) != claim["fence"])
    start = number(prior["expires"]) - 300
    require(start <= number(claim["expires"]) - 300)
    attempt = dict(round=1, claim_commit=oid, claimed=start, revision=hex_id(prior["revision"]),
                   fence=digest(prior["fence"]), events=multi_events(get, prior), alerts=[])
    summarize_multi(attempt)
    reviews = [e for e in attempt["events"] if e["kind"] == "review"]
    if reviews and reviews[0]["time"] >= start:
        attempt["seconds_to_verdict"] = reviews[0]["time"] - start
    return attempt


def idle_transfer(commit, rebound, original, tree):
    """A rebind may only replace one unconsumed transfer directly above the first solver."""
    require(commit["message"].startswith(PREFIX) and commit["tree"]["sha"] == tree
            and len(commit["parents"]) == 1 and commit["parents"][0]["sha"] == original)
    idle = json.loads(commit["message"][len(PREFIX):])
    require(set(idle) == {"agent", "approval", "expires", "failover", "fence", "history_sha256",
                          "issue", "multi", "previous", "project", "revision", "state",
                          "task_sha256", "transition", "url"})
    require(idle["multi"] is True and idle["state"] == "unconfirmed"
            and hex_id(idle["transition"], 32) != hex_id(rebound["transition"], 32)
            and hex_id(idle["revision"]) != rebound["revision"]
            and number(idle["expires"]) < number(rebound["expires"])
            and hex_id(idle["history_sha256"], 64) == rebound["history_sha256"])
    require(rebound == dict(idle, resumed_from=commit["sha"], revision=rebound["revision"],
                            expires=rebound["expires"], transition=rebound["transition"]))
    return idle


def timed_out_attempt(get, repo, claim, tip):
    """Bind one solver timeout to the actual ancestry, not a free-form previous pointer."""
    require(claim["failover"] == "solver_timeout" and claim.get("multi") is True
            and claim.get("round", 1) == 1 and "feedback_sha256" not in claim)
    oid = hex_id(claim["previous"])
    issue = number(claim["issue"])
    if tip is None:
        ref = get(f"/git/ref/heads/8i-claims/issue-{issue}")
        tip = get("/git/commits/" + hex_id(ref["object"]["sha"]))
    resume = hex_id(claim["resumed_from"]) if "resumed_from" in claim else None
    idle = None
    # Transfer, consumption, handoff, optional reconfirmation and completion.
    seen = set()
    tree = hex_id(tip["tree"]["sha"])
    for _ in range(5):
        sha = hex_id(tip["sha"])
        require(sha not in seen and sha != oid and len(tip["parents"]) == 1
                and tip["tree"]["sha"] == tree and tip["message"].startswith(PREFIX))
        step = json.loads(tip["message"][len(PREFIX):])
        require(step.get("multi") is True and step.get("round", 1) == 1
                and "feedback_sha256" not in step and all(step[k] == claim[k] for k in (
                    "issue", "agent", "revision", "expires", "url", "project",
                    "task_sha256", "approval", "fence", "previous", "failover")))
        if resume is None:
            require("resumed_from" not in step)
        else:
            require(step.get("resumed_from") == resume and step["history_sha256"] == claim["history_sha256"])
        seen.add(sha)
        parent = hex_id(tip["parents"][0]["sha"])
        tip = get("/git/commits/" + parent)
        require(tip["sha"] == parent)
        if resume is not None and parent == resume:
            require(parent not in seen and parent != oid)
            idle = idle_transfer(tip, step, oid, tree)
            tip = get("/git/commits/" + oid)
            require(tip["sha"] == oid)
            parent = oid
        if parent == oid:
            require(step["state"] == "unconfirmed" and
                    not set(step).intersection({"run", "consumed", "consumed_at", "receipt", "handoff"}))
            break
    require(resume is None or idle is not None)
    require(parent == oid and tip["message"].startswith(PREFIX)
            and tip["tree"]["sha"] == tree and len(tip["parents"]) == 1)
    prior = json.loads(tip["message"][len(PREFIX):])
    require(prior.get("multi") is True and prior["state"] == "unconfirmed"
            and prior.get("round", 1) == 1 and prior["agent"] in AGENTS
            and prior["agent"] != claim["agent"] and hex_id(prior["fence"], 32) != claim["fence"]
            and not set(prior).intersection({"previous", "failover", "resumed_from", "feedback_sha256",
                                             "run", "consumed", "consumed_at", "receipt", "handoff"})
            and all(prior[k] == claim[k] for k in ("approval", "url", "issue", "project", "task_sha256"))
            and prior["url"] == f"https://github.com/{repo}/issues/{issue}"
            and prior.get("history_sha256") == claim.get("history_sha256"))
    revision = hex_id(prior["revision"])
    require(tip["parents"][0]["sha"] == revision)
    if revision != claim["revision"]:
        comparison = get("/compare/" + revision + "..." + hex_id(claim["revision"]))
        files = comparison["files"]
        require(comparison["status"] == "ahead" and len(files) == 1
                and files[0]["filename"] == ".github/workflows/owner-dispatch.yml"
                and files[0]["status"] == "modified" and not files[0].get("previous_filename"))
    start = number(prior["expires"]) - 300
    transfer = number(claim["expires"]) - 300
    require(1500 <= transfer - prior["expires"] < 86400)
    if idle is not None:
        # The original transfer used the first solver's revision. The one-file
        # comparison above therefore also covers the rebind itself.
        require(idle["revision"] == revision)
        transfer = idle["expires"] - 300
        require(1500 <= transfer - prior["expires"] < 86400)
    events = multi_events(get, prior)
    require(len(events) == 1 and events[0]["kind"] == "order"
            and start <= events[0]["time"] <= transfer)
    return dict(round=1, agent=prior["agent"], claim_commit=oid, claimed=start,
                revision=revision, fence=digest(prior["fence"]), events=events,
                alerts=[], outcome="solver_timeout", tokens=None, tokens_missing=True)


def evidence_attempt(get, repo, claim, tip):
    """Bind a fresh peer reply to the preceding deferred claim and its receipts."""
    resume = hex_id(claim["resumed_from"])
    proof = hex_id(claim["evidence_sha256"], 64)
    issue = number(claim["issue"])
    require(tip and claim["url"] == f"https://github.com/{repo}/issues/{issue}"
            and claim.get("round", 1) == 1 and "previous" not in claim)
    keys = ("issue", "agent", "task_sha256", "approval", "url", "project")
    seen = set()
    tree = hex_id(tip["tree"]["sha"])
    while True:
        sha = hex_id(tip["sha"])
        require(sha not in seen and len(tip["parents"]) == 1 and tip["tree"]["sha"] == tree
                and tip["message"].startswith(PREFIX))
        seen.add(sha)
        step = json.loads(tip["message"][len(PREFIX):])
        require(step.get("multi") is True and all(step[k] == claim[k] for k in keys))
        if sha == resume:
            break
        require(all(step[k] == claim[k] for k in (
            "revision", "expires", "fence", "resumed_from", "evidence_sha256"))
            and not {"failover", "previous"}.intersection(step))
        parent = hex_id(tip["parents"][0]["sha"])
        if parent == resume:
            require(step["state"] == "unconfirmed"
                    and not {"decision", "run", "consumed", "receipt", "handoff"}.intersection(step))
        tip = get("/git/commits/" + parent)
        require(tip["sha"] == parent)
    require(step.get("decision") == "deferred" and step["state"] == "unconfirmed"
            and hex_id(step["fence"], 32) != claim["fence"] and number(step["expires"]) < claim["expires"])
    attempt = dict(claim_commit=resume, agent=step["agent"], claimed=step["expires"] - 300,
                   outcome="deferred", revision=hex_id(step["revision"]), fence=digest(step["fence"]),
                   alerts=[], events=multi_events(get, step))
    summarize_multi(attempt)
    require(not attempt["alerts"] and [e["kind"] for e in attempt["events"]] == ["order", "solution"])
    decision = attempt["events"][-1]
    require(not decision["changes"] and decision["digest"] == step["consumed"])
    for comment in pages(get, f"/issues/{issue}/comments"):
        if (not identity.worker(comment.get("user"), identity.peer_for(claim["agent"]))
                or comment["created_at"] != comment["updated_at"]):
            continue
        body = coord_message.decode(comment.get("body") or "")
        if not body.startswith("8i-evidence-reply-v1\n") or digest(claim["url"] + "\n" + body) != proof:
            continue
        payload = json.loads(body.split("\n", 1)[1])
        require(number(payload["issue"]) == issue and payload["fence"] == step["fence"]
                and isinstance(payload["evidence"], str) and payload["evidence"].strip()
                and decision["time"] <= epoch(comment["created_at"]) <= claim["expires"] - 300)
        attempt["evidence_comment"] = number(comment["id"])
        return attempt
    raise ValueError("missing verified peer evidence")


def report_claim(get, repo, claim, now, tip=None):
    n = number(claim["issue"])
    agent = claim["agent"]
    state = claim["state"]
    require(agent in AGENTS and state in ("leased", "unconfirmed", "complete"))
    issue = get(f"/issues/{n}")
    events = collect_events(get, claim)
    orders = [e for e in events if e["kind"] == "order"]
    results = [e for e in events if e["kind"] == "result"]
    start = number(claim["expires"]) - 300
    row = dict(issue=n, issue_sha256=digest(issue.get("body") or ""), agent=agent,
               approval=number(int(claim["approval"])), fence=digest(hex_id(claim["fence"], 32)),
               revision=hex_id(claim["revision"]), status=state, claimed=start,
               events=events, alerts=[])
    alerts = row["alerts"]
    multi = claim.get("multi") is True
    require("failover" not in claim or multi)
    if "evidence_sha256" in claim:
        require(multi and "resumed_from" in claim and "failover" not in claim)
    else:
        require("resumed_from" not in claim or "failover" in claim)
    if "previous" in claim:
        require(multi and ("failover" in claim or claim.get("round") == 2))
    if multi:
        row["multi"] = True
        delivered = summarize_multi(row)
        row["round"] = claim.get("round", 1)
        require(type(row["round"]) is int and row["round"] in (1, 2))
        if "failover" in claim:
            prior = timed_out_attempt(get, repo, claim, tip)
            require(not orders or orders[0]["time"] >= start)
            if "resumed_from" in claim:
                require(all(e["time"] >= start for e in events))
                row["resumed_from"] = claim["resumed_from"]
            # Keep the measured subtotal for v1 readers. The first turn has
            # no usage receipt, so the whole-task total is unknown.
            if not any("tokens" in event for event in events):
                row["tokens"] = None
            row.update(failover="solver_timeout", previous_attempt=prior,
                       first_agent=prior["agent"], first_claimed=prior["claimed"],
                       seconds_to_retry=start - prior["claimed"], tokens_missing=True,
                       total_tokens=None, attempt_tokens=row["tokens"])
        elif "evidence_sha256" in claim:
            prior = evidence_attempt(get, repo, claim, tip)
            row.update(previous_attempt=prior, resumed_from=claim["resumed_from"],
                       evidence_sha256=claim["evidence_sha256"], attempt_tokens=row["tokens"],
                       seconds_to_retry=start - prior["claimed"])
            row["tokens"] += prior["tokens"]
        elif row["round"] == 2:
            prior = previous_attempt(get, claim)
            row["previous_attempt"] = prior
            row["attempt_tokens"] = row["tokens"]
            row["tokens"] += prior["tokens"]
            row["seconds_to_retry"] = start - prior["claimed"]
            # Preserve the first rejection as history. Only a complete,
            # digest-bound review can explain a second attempt.
            if prior["alerts"] == ["review_rejected"] and "seconds_to_verdict" in prior:
                prior["outcome"] = "review_rejected"
                prior["alerts"].clear()
                review = next(e for e in prior["events"] if e["kind"] == "review")
                if orders and "feedback_sha256" in claim and (
                        orders[0]["solution"] != review["digest"] or orders[0]["notes"] != review["notes"]):
                    alerts.append("feedback_mismatch")
            else:
                alerts.append("invalid_previous_attempt")
    else:
        delivered = bool(orders and results)
        if len(orders) > 1 or len(results) > 1:
            alerts.append("duplicate_dispatch_or_reply")
        if results and not orders:
            alerts.append("missing_order")
        if any(e["before"] == e["after"] for e in results):
            alerts.append("unchanged_result")
    if claim.get("decision") == "deferred":
        require(multi and state == "unconfirmed" and not delivered and not alerts)
        require([event["kind"] for event in events] == ["order", "solution"])
        decision = events[-1]
        require(not decision["changes"] and decision["digest"] == claim["consumed"])
        row.update(status="deferred", outcome="deferred", prs=[], issue_state=issue["state"],
                   decision_url=f"https://github.com/{repo}/issues/{n}#issuecomment-{decision['comment']}")
        return row
    if state != "complete" and now - start >= PENDING:
        alerts.append("no_progress_30m")
    if "consumed" in claim:
        row["consumed"] = hex_id(claim["consumed"], 64)
        row["run"] = run_evidence(get, claim["run"], agent, multi)
        if any(j["conclusion"] not in (None, "success", "skipped") for j in row["run"]["jobs"]):
            if "review_rejected" not in alerts:
                alerts.append("delivery_failed")
    if "no_progress_30m" in alerts and ({"review_rejected", "delivery_failed"} & set(alerts)):
        alerts.remove("no_progress_30m")
    prs = []
    for pr in pages(get, "/pulls", state="all", head=repo.split("/")[0] + f":8i/repair-{n}"):
        central = claim.get("handoff")
        if (not central or not identity.worker(pr["user"], agent)
                or pr["head"]["sha"] != central["head"] or pr["head"]["ref"] != f"8i/repair-{n}"):
            continue
        if pr["head"]["repo"]["full_name"] != repo:
            continue
        prs.append(dict(actor=pr["user"]["login"], actor_id=pr["user"]["id"],
                        number=number(pr["number"]), created=epoch(pr["created_at"]),
                        head=hex_id(pr["head"]["sha"]), draft=bool(pr["draft"]),
                        merged=bool(pr["merged_at"]), closed=bool(pr["closed_at"])))
    row["prs"] = prs
    current = get(f"/issues/{n}")
    row["issue_state"] = current.get("state")
    row["issue_reason"] = current.get("state_reason")
    row["outcome"] = "pending"
    if len(prs) == 1 and state == "complete" and delivered:
        pr = prs[0]
        if pr["merged"]:
            row["outcome"] = ("resolved" if row["issue_state"] == "closed" and
                              row["issue_reason"] == "completed" else "merged_unresolved")
        else:
            row["outcome"] = "closed_unmerged" if pr["closed"] else "awaiting_merge"
    if state == "complete":
        row["patch"] = hex_id(claim["receipt"], 64)
        if not delivered or not prs:
            alerts.append("incomplete_delivery_evidence")
        if prs:
            row["seconds_to_pr"] = min(p["created"] for p in prs) - start
            if "previous_attempt" in row:
                require(row["seconds_to_pr"] >= 0)
                row["attempt_seconds_to_pr"] = row["seconds_to_pr"]
                row["seconds_to_pr"] += row["seconds_to_retry"]
    if 'hold' in claim:
        hold = claim['hold']
        reviews = [e for e in events if e['kind'] == 'review' and e['approved'] is False]
        require(state == 'unconfirmed' and claim.get('round') == 2 and not prs
                and 'consumed' not in claim and hold['reason'] == 'revision_rejected'
                and hold['category'] == 'changes_requested'
                and len(reviews) == 1 and reviews[0]['comment'] == hold['review']
                and reviews[0]['notes'] == hold['notes'] and 'review_rejected' in alerts)
        names = {x['name'] for x in current['labels']}
        if 'agent:blocked' in names and 'agent:working' not in names:
            row.update(status='blocked', outcome='revision_rejected', reason=hold['category'],
                       review_url=f"https://github.com/{repo}/issues/{n}#issuecomment-{hold['review']}")
            alerts.remove('review_rejected')
        else:
            alerts.append('incomplete_hold')
    if len(prs) > 1:
        alerts.append("duplicate_pr")
    if (alerts == ["review_rejected"] and not prs and issue.get("state") == "closed"
            and issue.get("state_reason") == "completed" and issue.get("closed_at")):
        try:
            resolution = merged_resolution(get.closure(n), issue, repo, row)
        except (OSError, ValueError, KeyError, TypeError):
            # Optional closure evidence must never erase the original failure.
            resolution = None
            row["resolution_unverified"] = True
        if resolution:
            row["resolution"] = resolution
            row["historical_alerts"] = alerts.copy()
            alerts.clear()
    return row


def merged_resolution(current, issue, repo, row):
    """Only the latest actual closing event counts. A linked PR alone is insufficient."""
    reviews = [e for e in row["events"] if e["kind"] == "review" and e["approved"] is False]
    if (not current or not issue.get("node_id") or current["id"] != issue["node_id"]
            or current["number"] != row["issue"] or current["state"] != "CLOSED"
            or current["stateReason"] != "COMPLETED" or current["closedAt"] != issue["closed_at"]
            or len(reviews) != 1):
        return None
    events = current["timelineItems"]["nodes"]
    if len(events) != 1 or events[0]["createdAt"] != current["closedAt"]:
        return None
    pr = events[0]["closer"]
    if (not pr or pr["__typename"] != "PullRequest" or not pr["mergedAt"]
            or pr["repository"]["nameWithOwner"].lower() != repo.lower()
            or pr["baseRefName"] != pr["repository"]["defaultBranchRef"]["name"]
            or not row["claimed"] <= reviews[0]["time"] < epoch(pr["mergedAt"]) <= epoch(current["closedAt"])):
        return None
    return dict(reason="closed_by_later_merge", pr=number(pr["number"]),
                merged=epoch(pr["mergedAt"]), closed=epoch(current["closedAt"]))


def approval_runs(get, pr):
    """An Actions gate on the delivered head is separate from delivery health."""
    ids = set()
    for page in range(1, 11):
        result = get("/actions/runs", event="pull_request", head_sha=pr["head"],
                     status="action_required", per_page=100, page=page)
        runs = result["workflow_runs"]
        require(isinstance(runs, list))
        for run in runs:
            if (run["head_sha"] == pr["head"] and run["event"] == "pull_request"
                    and run["conclusion"] == "action_required"
                    and any(link["number"] == pr["number"] for link in run["pull_requests"])):
                ids.add(number(run["id"]))
        if page * 100 >= result["total_count"]:
            return sorted(ids)
    raise ValueError("incomplete approval pagination")


def snapshot(get, repo, start, now):
    cutoff = start + WINDOW
    # Export a terminal snapshot for the first day after the window, then retire.
    if now < start or now >= cutoff + 86400:
        return None
    report = dict(schema="8i-owner-benchmark/v1", repository=repo, start=stamp(start),
                  until=stamp(cutoff), observed=stamp(now), terminal=now >= cutoff,
                  tasks=[], alerts=[], waiting=[])
    checked_prs = set()
    for ref in pages(get, "/git/matching-refs/heads/8i-claims/"):
        match = re.fullmatch("refs/heads/8i-claims/issue-([1-9][0-9]*)", ref["ref"])
        if not match:
            continue
        oid = hex_id(ref["object"]["sha"])
        commit = get("/git/commits/" + oid)
        require(commit["message"].startswith(PREFIX))
        claim = json.loads(commit["message"][len(PREFIX):])
        require(number(claim["issue"]) == int(match[1]))
        if not start <= number(claim["expires"]) - 300 < cutoff:
            continue
        row = report_claim(get, repo, claim, now, tip=commit)
        row["claim_commit"] = oid
        report["tasks"].append(row)
        if row["status"] == "blocked":
            report["waiting"].append(dict(issue=row["issue"], reason=row["reason"],
                                          review_url=row["review_url"]))
        if row["status"] == "complete":
            for pr in row["prs"]:
                if pr["closed"] or pr["merged"] or pr["number"] in checked_prs:
                    continue
                checked_prs.add(pr["number"])
                runs = approval_runs(get, pr)
                if runs:
                    report["waiting"].append(dict(issue=row["issue"], pr=pr["number"],
                                                  head=pr["head"], reason="ci_approval_required",
                                                  runs=runs))
        report["alerts"].extend(dict(issue=claim["issue"], reason=r) for r in row["alerts"])
    return report


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def reader(repo, token):
    require(re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repo))
    opener = build_opener(NoRedirect())

    def get(route, **query):
        request = Request("https://api.github.com/repos/" + repo + route + "?" + urlencode(query),
                          headers={"Authorization": "Bearer " + token,
                                   "Accept": "application/vnd.github+json"})
        with opener.open(request, timeout=20) as response:
            return json.load(response)

    def closure(n):
        owner, name = repo.split("/")
        query = """query($owner:String!,$name:String!,$number:Int!){
          repository(owner:$owner,name:$name){issue(number:$number){
            id number state stateReason closedAt
            timelineItems(last:1,itemTypes:[CLOSED_EVENT]){nodes{... on ClosedEvent{
              createdAt closer{__typename ... on PullRequest{
                number mergedAt baseRefName repository{nameWithOwner defaultBranchRef{name}}
              }}
            }}}
          }}
        }"""
        data = dict(query=query, variables=dict(owner=owner, name=name, number=number(n)))
        request = Request("https://api.github.com/graphql", data=json.dumps(data).encode(),
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with opener.open(request, timeout=20) as response:
            result = json.load(response)
        require(not result.get("errors"))
        return result["data"]["repository"]["issue"]

    get.closure = closure
    return get


def verify_collector(get, run):
    # GitHub assigns the collector ID only after this workflow reaches main.
    path = ".github/workflows/owner-collect.yml"
    if run["path"] == path:
        trusted = get("/actions/workflows/owner-collect.yml")
        require(trusted["path"] == path and number(trusted["id"]) == number(run["workflow_id"]))


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    get = reader(repo, os.environ.pop("GH_TOKEN"))
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_run":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        verify_collector(get, event["workflow_run"])
    start = start_at(get, os.getenv("OWNER_BENCHMARK_START"))
    report = snapshot(get, repo, start, int(dt.datetime.now(dt.timezone.utc).timestamp()))
    if report is None:
        print("Outside seven-day observation and final export window")
        return 0
    path = Path(os.environ["RUNNER_TEMP"]) / "benchmark.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(report, file, sort_keys=True)
    print("Claims:", len(report["tasks"]), "alerts:", len(report["alerts"]))
    for wait in report["waiting"]:
        if 'review_url' in wait:
            print(f'::notice::Issue #{wait["issue"]} blocked: {wait["reason"]} {wait["review_url"]}')
            continue
        print(f'::notice::PR #{wait["pr"]} awaiting Actions approval ({len(wait["runs"])} runs)')
    for alert in report["alerts"]:
        print(f'::error::Issue #{alert["issue"]} {alert["reason"]}')
    return int(bool(report["alerts"]))


if __name__ == "__main__":
    sys.exit(main())
