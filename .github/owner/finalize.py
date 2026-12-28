"""Close only intact leaf fixes backed by a verified, merged 8i delivery."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import build_opener, Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark as b


def leaf(issue):
    text = issue["title"] + "\n\n" + (issue["body"] or "")
    return (issue["state"] == "open" and not issue["locked"] and not issue["assignees"]
            and "pull_request" not in issue and issue.get("sub_issues_summary", {}).get("total") == 0
            and not {label["name"].lower() for label in issue["labels"]}.intersection(
                {"agent:blocked", "do not automate", "epic", "parent", "tracking", "agent:working"})
            and not re.search(r"(?i)\b(epic|roadmap|tracking|parent|keep open|do not close)\b|"
                              r"\[[ xX]\]|任务池|父任务|跟踪|不要关闭|暂不关闭", text))


def eligible(get, repo, issue, claim):
    n = issue["number"]
    if (not leaf(issue) or claim.get("multi") is not True or claim.get("state") != "complete"
            or claim["issue"] != n or str(issue["id"]) != claim["approval"]
            or claim["url"] != issue["html_url"] or issue["html_url"] != f"https://github.com/{repo}/issues/{n}"
            or b.digest(issue["title"] + "\n\n" + (issue["body"] or "")) != claim["task_sha256"]):
        return False
    head = b.hex_id(claim["handoff"]["head"])
    digest = b.hex_id(claim["receipt"], 64)
    branch = f"8i/repair-{n}"
    rows = list(b.pages(get, "/pulls", state="all", head=repo.split("/")[0]+":"+branch))
    if len(rows) != 1 or not rows[0].get("merged_at"):
        return False
    pr = get("/pulls/" + str(b.number(rows[0]["number"])))
    if not (pr["merged"] is True and pr["commits"] == 1 and pr["base"]["ref"] == "main"
            and pr["head"]["ref"] == branch and pr["head"]["sha"] == head
            and all(pr[side]["repo"]["full_name"] == repo for side in ("head", "base"))
            and b.identity.worker(pr["user"], claim["agent"]) and claim["handoff"]["digest"] == digest):
        return False
    commit = get("/commits/" + head)
    message = f"8i {claim['agent']} repair for #{n}\n\nReviewed patch SHA256 {digest}"
    if not (commit["sha"] == head and b.identity.matches(commit["author"], b.identity.ACTIONS)
            and commit["commit"]["verification"]["verified"] is True
            and commit["commit"]["message"].strip() == message
            and [p["sha"] for p in commit["parents"]] == [claim["revision"]]):
        return False
    if any(e["event"] in ("reopened", "transferred") for e in b.pages(get, f"/issues/{n}/events")):
        return False
    if any(c["user"]["type"] == "User" and c["created_at"] >= pr["created_at"]
           for c in b.pages(get, f"/issues/{n}/comments")):
        return False
    current = get(f"/issues/{n}")
    return (current["id"] == issue["id"] and current["updated_at"] == issue["updated_at"] and leaf(current))


def reconcile(repo, get, close):
    refs = {r["ref"]: r["object"]["sha"] for r in b.pages(get, "/git/matching-refs/heads/8i-claims/")}
    for issue in list(b.pages(get, "/issues", state="open")):
        n = b.number(issue["number"])
        oid = refs.get(f"refs/heads/8i-claims/issue-{n}")
        if not oid or not leaf(issue):
            continue
        record = get("/git/commits/" + b.hex_id(oid))
        if not record["message"].startswith(b.PREFIX):
            continue
        claim = json.loads(record["message"][len(b.PREFIX):])
        if eligible(get, repo, issue, claim):
            close(n)
            result = get(f"/issues/{n}")
            b.require(result["state"] == "closed" and result["state_reason"] == "completed")
            print("Verified completed issue", n)


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ.pop("GH_TOKEN")
    get = b.reader(repo, token)
    b.require(os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["GITHUB_REF_PROTECTED"] == "true"
              and get("")["default_branch"] == "main")

    def close(n):
        req = Request(f"https://api.github.com/repos/{repo}/issues/{n}", method="PATCH",
                      data=b'{"state":"closed","state_reason":"completed"}',
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with build_opener(b.NoRedirect()).open(req, timeout=20) as response:
            b.require(json.load(response)["state"] == "closed")

    reconcile(repo, get, close)


if __name__ == "__main__":
    main()
