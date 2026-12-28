"""Run from an Emprico checkout. Synthetic offline GitHub responses only."""
import runpy
from unittest.mock import patch

collect = runpy.run_path("scripts/collect_github_prs.py")["collect"]
stamp = "2026-12-27T00:00:00Z"
pull = dict(id="PR_fixture", number=12, title="fixture", state="OPEN", mergedAt=None, createdAt=stamp,
            updatedAt=stamp, changedFiles=1, additions=2, deletions=1, url="https://github.com/test/sample/pull/12",
            closingIssuesReferences={"nodes":[], "pageInfo":{"hasNextPage":False, "endCursor":None}}, labels={"nodes":[], "pageInfo":{"hasNextPage":False, "endCursor":None}}, reviews={"totalCount":0})
payload = {"data":{"repository":{"id":"R_fixture","pullRequests":{"nodes":[pull]}}}}
for license_reply, expected in [({"license":None}, None), ({}, None), ({"license":{"spdx_id":"MIT"}}, "MIT"), (None, None)]:
    replies = [{"visibility":"public","license":{"spdx_id":"NOASSERTION"} if license_reply is not None else None}]
    if license_reply is not None:
        replies.append(license_reply)
    replies.append(payload)
    with patch.dict(collect.__globals__, gh=lambda *args: replies.pop(0)):
        record, = collect("test/sample", 1, stamp)
    assert not replies
    assert record["license"] == {"spdx":expected, "training_eligible":False, "review_status":"pending"}
    assert record["record_id"] == "github:test/sample#pr-12"
print("Emprico: 4 offline license regression cases passed")
