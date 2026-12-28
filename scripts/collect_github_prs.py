#!/usr/bin/env python3
import argparse
import datetime
import json
import subprocess
import sys


QUERY = r"""
query($owner:String!,$repo:String!,$limit:Int!) {
  repository(owner:$owner,name:$repo) {
    id
    pullRequests(first:$limit,orderBy:{field:CREATED_AT,direction:DESC}) {
      nodes {
        id number title state createdAt updatedAt mergedAt changedFiles additions deletions url
        labels(first:50) {
          nodes { name }
          pageInfo { hasNextPage endCursor }
        }
        reviews { totalCount }
        closingIssuesReferences(first:20) {
          nodes { url }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}
"""


def gh(*args):
    result = subprocess.run(["gh", *args], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def collect_connection(pull, field, node_field, page_size):
    query = f"""
query($id:ID!,$cursor:String!) {{
  node(id:$id) {{
    ... on PullRequest {{
      {field}(first:{page_size},after:$cursor) {{
        nodes {{ {node_field} }}
        pageInfo {{ hasNextPage endCursor }}
      }}
    }}
  }}
}}
"""
    page = pull[field]
    values = [node[node_field] for node in page["nodes"]]
    seen_cursors = set()
    while page["pageInfo"]["hasNextPage"]:
        cursor = page["pageInfo"].get("endCursor")
        if not cursor or cursor in seen_cursors:
            raise ValueError(f"PR #{pull['number']} {field} pagination has a missing or repeated cursor")
        seen_cursors.add(cursor)
        payload = gh(
            "api", "graphql",
            "-f", f"query={query}",
            "-f", f"id={pull['id']}",
            "-f", f"cursor={cursor}",
        )
        page = payload["data"]["node"][field]
        values.extend(node[node_field] for node in page["nodes"])
    return sorted(values)


def collect(repository, limit, collected_at):
    owner, repo = repository.split("/", 1)
    metadata = gh("api", f"repos/{repository}")
    canonical_repository = metadata.get("full_name", repository)
    license_data = gh("api", f"repos/{repository}/license") if metadata.get("license") else {}
    payload = gh(
        "api", "graphql",
        "-f", f"query={QUERY}",
        "-f", f"owner={owner}",
        "-f", f"repo={repo}",
        "-F", f"limit={limit}",
    )
    repository_data = payload["data"]["repository"]
    pulls = repository_data["pullRequests"]["nodes"]
    for pull in sorted(pulls, key=lambda item: item["number"]):
        state = "MERGED" if pull["mergedAt"] else pull["state"]
        yield {
            "schema_version": "0.1.0",
            "record_id": f"github:{canonical_repository}#pr-{pull['number']}",
            "source": {
                "provider": "github",
                "repository": canonical_repository,
                "repository_node_id": repository_data["id"],
                "visibility": metadata["visibility"].upper(),
                "url": pull["url"],
            },
            "pull_request": {
                "number": pull["number"],
                "node_id": pull["id"],
                "title": pull["title"],
                "state": state,
                "created_at": pull["createdAt"],
                "updated_at": pull["updatedAt"],
                "merged_at": pull["mergedAt"],
                "changed_files": pull["changedFiles"],
                "additions": pull["additions"],
                "deletions": pull["deletions"],
                "closing_issues": collect_connection(pull, "closingIssuesReferences", "url", 20),
                "labels": collect_connection(pull, "labels", "name", 50),
                "review_count": pull["reviews"]["totalCount"],
            },
            "license": {
                "spdx": (license_data.get("license") or {}).get("spdx_id"),
                "training_eligible": False,
                "review_status": "pending",
            },
            "provenance": {
                "collected_at": collected_at,
                "collector": "scripts/collect_github_prs.py@0.1.0",
                "source_api": "GitHub GraphQL and REST",
            },
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, help="owner/repository")
    parser.add_argument("--limit", type=int, default=20, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--collected-at", default=datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z"))
    args = parser.parse_args()
    for record in collect(args.repo, args.limit, args.collected_at):
        print(json.dumps(record, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, KeyError, ValueError) as error:
        print(f"collection failed: {error}", file=sys.stderr)
        raise SystemExit(1)
