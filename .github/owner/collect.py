"""Acknowledge exactly one signed app delivery. Never run a coordinator or PR code."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".owner-control"))
from product.github_apps import owner_queue as q
from product.github_apps.installer import github_api
from product.github_apps import owner_identity as identity
from product.github_apps.owner_reconcile import BOT, LABEL, delivery

REPOSITORY = "re8ch/Emprico"
RID = 1461281689
ACTIONS_USER = 41898282


def trusted_bot(user, env):
    return (identity.event_actor(user) and env["GITHUB_ACTOR"] == user["login"]
            and env["GITHUB_ACTOR_ID"] == str(user["id"]))


def check_pr(pr, number, branch, head, base, actor):
    # The App's immutable bot ID is present even when performed_via_github_app is null.
    app = pr.get("performed_via_github_app")
    q.require((app is None or app["id"] == identity.app_id(pr["user"]))
              and identity.event_actor(pr["user"]) and pr["user"]["login"] == actor
              and pr["number"] == number and pr["state"] == "open"
              and type(pr["draft"]) is bool
              and pr["head"]["ref"] == branch and pr["head"]["sha"] == head
              and pr["base"]["ref"] == "main" and pr["base"]["sha"] == base
              and all(pr[k]["repo"]["id"] == RID and pr[k]["repo"]["full_name"] == REPOSITORY
                      for k in ("head", "base")))


def context(api, event, env):
    q.require(env["GITHUB_ACTIONS"] == "true" and env["GITHUB_EVENT_NAME"] == "workflow_run"
              and env["GITHUB_REF"] == "refs/heads/main" and env["GITHUB_REF_PROTECTED"] == "true"
              and env["GITHUB_REPOSITORY"] == q.REPO == REPOSITORY
              and env["GITHUB_REPOSITORY_ID"] == str(RID) and q.SCOPE == f"re8ch/id-{RID}"
              and event["action"] == "completed" and event["repository"]["full_name"] == REPOSITORY
              and event["repository"]["id"] == RID and event["repository"]["default_branch"] == "main")
    # A workflow_run payload may have no pull_requests. Bind to the actual
    # upstream attempt and its signed handoff, never artifacts or PR code.
    run, base = event["workflow_run"], env["GITHUB_SHA"]
    run_id, attempt = run["id"], run["run_attempt"]
    branch, head = run["head_branch"], run["head_sha"]
    match = re.fullmatch(r"8i/repair-([1-9][0-9]{0,9})", branch)
    q.require(match and type(run_id) is int and run_id > 0 and type(attempt) is int and attempt > 0
              and re.fullmatch(q.HEX40, head) and re.fullmatch(q.HEX40, base))
    live = api("GET", q.ROOT + f"/actions/runs/{run_id}", None)
    for row in (run, live):
        q.require(row["id"] == run_id and row["run_attempt"] == attempt
                  and row["workflow_id"] == 421231381 and row["path"] == ".github/workflows/validate.yml"
                  and row["event"] == "pull_request" and row["status"] == "completed"
                  and row["conclusion"] == "success" and trusted_bot(row["actor"], env)
                  and row["head_branch"] == branch and row["head_sha"] == head
                  and row["head_repository"]["id"] == RID
                  and row["head_repository"]["full_name"] == REPOSITORY)
    q.require(live["repository"]["id"] == RID and live["repository"]["full_name"] == REPOSITORY
              and trusted_bot(live["triggering_actor"], env))
    jobs = api("GET", q.ROOT + f"/actions/runs/{run_id}/attempts/{attempt}/jobs", None)
    q.require(jobs["total_count"] == len(jobs["jobs"]) == 1)
    job, = jobs["jobs"]
    q.require(job["name"] == "validate" and job["run_id"] == run_id and job["run_attempt"] == attempt
              and job["head_sha"] == head and job["conclusion"] == "success")
    return int(match[1]), branch, head, base


def acknowledge(api, state, expected):
    # A stale ref read may follow a successful fast-forward. Re-read only,
    # never re-submit a write, and refuse any unrelated claim or handoff.
    saved = q.advance(api, state, expected)
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        live = q.status(api, state["issue"])
        if live == state:
            continue
        q.require(live and live["oid"] != state["oid"] and live["transition"] != state["transition"]
                  and live == dict(expected, oid=live["oid"], transition=live["transition"])
                  and (saved is None or live == saved))
        commit = api("GET", q.ROOT + "/git/commits/" + live["oid"], None)
        q.require([p["sha"] for p in commit["parents"]] == [state["oid"]]
                  and commit["tree"]["sha"] == api("GET", q.ROOT + "/git/commits/" + state["oid"], None)["tree"]["sha"])
        return live
    raise ValueError("Completion not yet confirmed; keep the working label")


def single_defect(item):
    from product.github_apps.multi_queue import REPAIR
    text = item["title"] + "\n\n" + (item["body"] or "")
    return (item.get("sub_issues_summary", {}).get("total") == 0
            and item["state"] == "open" and not item["assignees"] and not item["locked"]
            and "pull_request" not in item and not item["labels"]
            and REPAIR.search(item["title"]) is not None
            and not re.search(r"(?im)\[[ xX]\]|\b(epic|roadmap|milestone|umbrella|partial|phase|"
                              r"follow.up|do not close|keep open|out of scope)\b|任务池|暂不关闭|分阶段", text))


def link_verified(api, state, pr):
    """Only propose closure on merge. Never close or merge here."""
    import owner_peer as peer
    n = state["issue"]
    route = q.ROOT + f"/issues/{n}"
    item = api("GET", route, None)
    if not pr["draft"] or not single_defect(item):
        return
    q.require(state["state"] == "complete" and state["receipt"] == state["handoff"]["digest"]
              and item["number"] == n and item["html_url"] == state["url"]
              and str(item["id"]) == state["approval"])
    comments = list(q.pages(api, f"/issues/{n}/comments"))
    if any(row["user"]["type"] != "Bot" for row in comments):
        return
    order, solution, verdict = peer.read(comments, state)
    q.require(order and solution and verdict and order["task"] == item["title"] + "\n\n" + item["body"])
    peer.validate_review(order, solution, verdict)
    result = dict(order=order, solution=solution, verdict=verdict)
    q.require(hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() == state["consumed"])
    target = q.ROOT + f"/pulls/{pr['number']}"
    current = api("GET", target, None)
    check_pr(current, pr["number"], f"8i/repair-{n}", state["handoff"]["head"], state["revision"],
             identity.account(state["agent"])[0])
    q.require(current["draft"] and current["body"] == pr["body"] and current["title"] == pr["title"]
              and q.head(api, n) == state["oid"] and api("GET", route, None) == item)
    body = pr["body"] + f"\n\nCloses #{n}"
    api("PATCH", target, {"body": body})
    saved = api("GET", target, None)
    q.require(saved["head"]["sha"] == state["handoff"]["head"] and saved["body"] == body)
    print("Verified leaf repair linked for merge", n)


def link_after_collection(api, event, env):
    n, branch, head, base = context(api, event, env)
    state = q.status(api, n)
    q.require(state and state["state"] == "complete" and state.get("multi") is True
              and state["revision"] == base and state["handoff"]["head"] == head)
    q.require(env["GITHUB_ACTOR"] == identity.account(state["agent"])[0])
    pr = delivery(api, state)
    if not pr:  # Already edited or no longer the exact signed receipt. No write.
        return
    check_pr(pr, pr["number"], branch, head, base, env["GITHUB_ACTOR"])
    link_verified(api, state, pr)


def collect(api, event, env):
    n, branch, head, base = context(api, event, env)
    state = q.status(api, n)
    q.require(state and state["state"] in ("unconfirmed", "complete") and state.get("multi") is True
              and state["revision"] == base and state["handoff"]["head"] == head
              and re.fullmatch("[1-9][0-9]*", state["run"])
              and re.fullmatch("[1-9][0-9]*", state["handoff"]["attempt"])
              and re.fullmatch("[a-f0-9]{64}", state["consumed"]))
    digest = state["handoff"]["digest"]
    q.require(re.fullmatch("[a-f0-9]{64}", digest) and state.get("receipt", digest) == digest)
    expected = dict(state, state="complete", receipt=digest)
    q.require(env["GITHUB_ACTOR"] == identity.account(state["agent"])[0])
    pr = delivery(api, expected)
    q.require(pr)
    number = pr["number"]
    q.require(type(number) is int and number > 0)
    links = event["workflow_run"].get("pull_requests", [])
    q.require(links == [] or (len(links) == 1 and links[0]["number"] == number
                             and links[0]["head"]["sha"] == head and links[0]["base"]["ref"] == "main"))
    check_pr(pr, number, branch, head, base, env["GITHUB_ACTOR"])
    route = f"/issues/{n}"

    def owned(oid):
        labels = [e for e in q.pages(api, route + "/events")
                  if e["event"] in ("labeled", "unlabeled") and e["label"]["name"] == LABEL]
        item = api("GET", q.ROOT + route, None)
        names = {x["name"] for x in item["labels"]}
        if LABEL not in names:
            return False
        text = item["title"] + "\n\n" + (item["body"] or "")
        q.require(item["number"] == n and item["html_url"] == state["url"]
                  and str(item["id"]) == state["approval"] and "pull_request" not in item
                  and item["state"] == "open" and not item["assignees"] and not item["locked"]
                  and not names.intersection({"agent:blocked", "do not automate", "8i:ready"})
                  and hashlib.sha256(text.encode()).hexdigest() == state["task_sha256"]
                  and labels and labels[-1]["event"] == "labeled"
                  and labels[-1]["actor"]["login"] == BOT and labels[-1]["actor"]["id"] == ACTIONS_USER
                  and labels[-1]["created_at"] <= pr["created_at"] and q.head(api, n) == oid)
        return True

    if not owned(state["oid"]):
        return
    if state["state"] == "unconfirmed":
        state = acknowledge(api, state, expected)
    live = delivery(api, state)
    q.require(live)
    check_pr(live, number, branch, head, base, env["GITHUB_ACTOR"])
    if not owned(state["oid"]):
        return
    api("DELETE", q.ROOT + route + "/labels/" + quote(LABEL, safe=""), None)
    after = api("GET", q.ROOT + route, None)
    q.require(LABEL not in {x["name"] for x in after["labels"]})



if __name__ == "__main__":
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as stream:
        api = github_api(os.environ.pop("GH_TOKEN"))
        event = json.load(stream)
        if sys.argv[1:] == ["link"]:
            link_after_collection(api, event, os.environ)
        else:
            q.require(not sys.argv[1:])
            collect(api, event, os.environ)
