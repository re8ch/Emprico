"""Reconcile Emprico labels from GitHub facts. No PR checkout or label replacement."""
import json
import os
import subprocess
from pathlib import Path

REPO = "re8ch/Emprico"
STATUS = {"status:done", "status:verifying", "status:in-progress"}
QUERY = """
query($n:Int!) {
  repository(owner:"re8ch",name:"Emprico") {
    issue(number:$n) {
      number id createdAt state stateReason
      timelineItems(first:100,itemTypes:[CLOSED_EVENT,REOPENED_EVENT]) {
        pageInfo {hasNextPage}
        nodes {
          __typename
          ...on ClosedEvent {id createdAt closer {__typename ...on PullRequest {id}}}
          ...on ReopenedEvent {id createdAt}
        }
      }
      closedByPullRequestsReferences(first:100,includeClosedPrs:true) {
        totalCount nodes {
          id number state createdAt mergedAt
          repository {nameWithOwner}
          timelineItems(first:2,itemTypes:[MERGED_EVENT]) {
            pageInfo {hasNextPage}
            nodes {...on MergedEvent {id createdAt commit {oid}}}
          }
        }
      }
    }
  }
}
"""


def require(condition):
    if not condition:
        raise ValueError("Incomplete or inconsistent event stream")


def gh(*args):
    return subprocess.check_output(["gh", "api", *args], text=True, timeout=40)


def observe(number):
    issue = json.loads(gh("graphql", "-f", "query=" + QUERY, "-F", f"n={number}"))["data"]["repository"]["issue"]
    require(issue["number"] == number)
    return issue


def project(issue):
    timeline = issue["timelineItems"]
    refs = issue["closedByPullRequestsReferences"]
    require(not timeline["pageInfo"]["hasNextPage"] and len(refs["nodes"]) == refs["totalCount"])
    events = {}
    def add(event, kind, **extra):
        key = event["id"]
        entry = dict(id=key, at=event["createdAt"], kind=kind, **extra)
        require(key and entry["at"] and events.get(key, entry) == entry)
        events[key] = entry

    add(issue, "issue_opened")
    last, reopened = "OPEN", None
    # GitHub timeline order breaks equal timestamp ties within one Issue.
    for index, event in enumerate(timeline["nodes"]):
        kind = event["__typename"]
        require(kind in ("ClosedEvent", "ReopenedEvent"))
        if kind == "ClosedEvent":
            last = "CLOSED"
            add(event, "issue_closed", closer=event["closer"], order=index)
        else:
            last, reopened = "OPEN", event["createdAt"]
            add(event, "issue_reopened", order=index)
    require(last == issue["state"])
    merged = False
    for pr in refs["nodes"]:
        if pr["repository"]["nameWithOwner"] != REPO:
            continue
        add(pr, "pr_opened", number=pr["number"])
        collection = pr["timelineItems"]
        require(not collection["pageInfo"]["hasNextPage"])
        if pr["state"] == "MERGED":
            event, = collection["nodes"]
            require(pr["mergedAt"] and event["commit"]["oid"])
            add(event, "pr_merged", number=pr["number"], merged_at=pr["mergedAt"], sha=event["commit"]["oid"])
            if not reopened or pr["mergedAt"] > reopened:
                merged = True
        else:
            require(not collection["nodes"] and pr["mergedAt"] is None)
    # Closing an Issue never proves deployment. Only completed closures get done.
    if last == "CLOSED":
        target = "status:done" if issue["stateReason"] == "COMPLETED" else None
    else:
        target = "status:verifying" if merged else "status:in-progress"
    return dict(number=issue["number"], state=last, reason=issue["stateReason"], target=target,
                runtime_verified=None, events=sorted(events.values(), key=lambda e: (e["at"], e.get("order", -1), e["id"])))


def reconcile(number, apply):
    record = project(observe(number))
    route = f"repos/{REPO}/issues/{number}"
    def labels():
        item = json.loads(gh(route))
        require("pull_request" not in item and item["state"].upper() == record["state"])
        return {label["name"] for label in item["labels"]} & STATUS
    before = labels()
    target = {record["target"]} if record["target"] else set()
    if apply and before != target:
        require(project(observe(number)) == record)
        if target - before:
            gh("--method", "POST", route + "/labels", "-f", "labels[]=" + record["target"])
        for name in sorted(before - target):
            gh("--method", "DELETE", route + "/labels/" + name)
        require(labels() == target and project(observe(number)) == record)
    return dict(record, before=sorted(before), changed=apply and before != target)


def candidates(event, payload):
    if event == "issues":
        return {payload["issue"]["number"]}
    if event == "pull_request":
        n = payload["pull_request"]["number"]
        query = """query($n:Int!){repository(owner:"re8ch",name:"Emprico"){pullRequest(number:$n){
          closingIssuesReferences(first:100){totalCount nodes{number repository{nameWithOwner}}}
        }}}"""
        result = json.loads(gh("graphql", "-f", "query=" + query, "-F", f"n={n}"))
        refs = result["data"]["repository"]["pullRequest"]["closingIssuesReferences"]
        require(refs["totalCount"] == len(refs["nodes"]))
        return {i["number"] for i in refs["nodes"] if i["repository"]["nameWithOwner"] == REPO}
    require(event in ("workflow_dispatch", "schedule"))
    # Sweep only previously managed Issues, including those with conflicting labels.
    pages = json.loads(gh("--paginate", "--slurp", f"repos/{REPO}/issues?state=all&per_page=100"))
    return {i["number"] for page in pages for i in page if "pull_request" not in i
            and any(label["name"] in STATUS for label in i["labels"])}


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO)
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    ids = candidates(os.environ["GITHUB_EVENT_NAME"], payload)
    errors = []
    with (Path(os.environ["RUNNER_TEMP"]) / "events.jsonl").open("x") as out:
        for n in sorted(ids):
            try:
                row = reconcile(n, True)
            except (ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                row = dict(number=n, error=type(error).__name__)
                errors.append(n)
            print(json.dumps(row, sort_keys=True), file=out, flush=True)
    print("Observed", len(ids), "held", errors)
    require(not errors)
