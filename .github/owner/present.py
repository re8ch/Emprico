"""Give completed worker PRs a product description without editing the delivery record."""
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".owner-control"))
from product.github_apps import owner_identity as identity, owner_integrate, owner_queue as q
from product.github_apps.installer import github_api
import owner_peer as peer


def describe(solution, link):
    # The public plan was reviewed with the patch. Never add an unrelated auto-close,
    # ping, link or audit field to the PR. Keep the original issue relationship.
    for step in solution["plan"]:
        text = " ".join(step.split())
        if text and not re.search(r"[@#<>]|://|\]\s*\(|\b(?:worker|base|patch sha256|receipt)\s*:|\b[a-f0-9]{40,64}\b", text, re.I):
            return text + "\n\n" + link


def present(api, pr):
    branch = re.fullmatch(r"8i/repair-([1-9][0-9]*)", pr["head"]["ref"])
    if (not branch or not pr.get("merged_at") or pr["state"] != "closed"
            or not identity.event_actor(pr["user"]) or pr["base"]["ref"] != "main"
            or not (pr.get("body") or "").startswith(f"Refs #{branch[1]}\n\nWorker: ")
            or any((pr[k].get("repo") or {}).get("full_name") != q.REPO for k in ("head", "base"))):
        return
    n = int(branch[1])
    state = q.status(api, n)
    if not (state and state["state"] == "complete" and state.get("multi") is True
            and state.get("handoff", {}).get("head") == pr["head"]["sha"]):
        return
    # Reuse integration's exact original body, signed commit, author and receipt checks.
    signed = owner_integrate.receipt(api, state)
    if not signed or signed["number"] != pr["number"] or signed["title"] != pr["title"]:
        return
    suffix = f"Closes #{n}"
    if pr["body"] == signed["body"]:
        link = f"Refs #{n}"
    elif pr["body"] == signed["body"] + "\n\n" + suffix:
        link = suffix
    else:
        return
    order, solution, verdict = peer.read(q.pages(api, f"/issues/{n}/comments"), state)
    if not (order and solution and verdict and
            peer.digest(dict(order=order, solution=solution, verdict=verdict)) == state["consumed"]):
        return
    peer.validate_review(order, solution, verdict)
    body = describe(solution, link)
    if not body or len(body.encode()) > 65000 or q.head(api, n) != state["oid"]:
        return
    route = q.ROOT + f"/pulls/{pr['number']}"
    current = api("GET", route, None)
    if not (current["merged"] and current["commits"] == 1
            and current["head"]["sha"] == state["handoff"]["head"]
            and identity.worker(current["user"], state["agent"])
            and all(current[k] == pr[k] for k in ("body", "title", "updated_at", "merge_commit_sha"))):
        return
    api("PATCH", route, {"body": body})
    saved = api("GET", route, None)
    q.require(saved["merged"] and saved["body"] == body and saved["head"]["sha"] == current["head"]["sha"])
    print("Updated merged pull request", pr["number"])


def main():
    q.require(os.environ["GITHUB_REPOSITORY"] == q.REPO == "re8ch/Emprico"
              and os.environ["GITHUB_REPOSITORY_ID"] == "1461281689"
              and os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["GITHUB_REF_PROTECTED"] == "true")
    api = github_api(os.environ.pop("GH_TOKEN"))
    # Snapshot before edits to keep pagination stable.
    for pr in list(q.pages(api, "/pulls", state="closed", base="main")):
        present(api, pr)


if __name__ == "__main__":
    main()
