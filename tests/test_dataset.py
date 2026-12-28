import datetime
import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


ROOT = pathlib.Path(__file__).parents[1]


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def connection_page(nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}


class DatasetTest(unittest.TestCase):
    def test_recommendations_are_supported_and_auditable(self):
        path = ROOT / "data" / "recommendations" / "public-gitops-v0.1.jsonl"
        for record in load_jsonl(path):
            self.assertEqual(record["schema_version"], "0.1.0")
            self.assertTrue(record["context"]["facts"])
            for fact in record["context"]["facts"]:
                self.assertTrue(fact["claim"])
                self.assertTrue(fact["evidence"])
                self.assertTrue(all(url.startswith("https://") for url in fact["evidence"]))
            recommendation = record["recommendation"]
            self.assertTrue(recommendation["action"])
            self.assertTrue(recommendation["rationale"])
            self.assertGreaterEqual(recommendation["confidence"], 0)
            self.assertLessEqual(recommendation["confidence"], 1)
            self.assertTrue(record["provenance"]["case_ids"])

    def test_raw_records_default_to_training_ineligible(self):
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect_github_prs.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn('"training_eligible": False', (ROOT / "scripts" / "collect_github_prs.py").read_text())

    def collector_fixture(self, **connections):
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect_github_prs.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        timestamp = "2026-11-17T12:00:00Z"
        pull = {
            "id": "PR_fixture",
            "number": 7,
            "title": "Fixture pull request",
            "state": "OPEN",
            "createdAt": timestamp,
            "updatedAt": timestamp,
            "mergedAt": None,
            "changedFiles": 1,
            "additions": 2,
            "deletions": 0,
            "url": "https://github.com/example/project/pull/7",
            "labels": connection_page([{"name": "bug"}]),
            "reviews": {"totalCount": 0},
            "closingIssuesReferences": connection_page([{"url": "https://github.com/example/project/issues/1"}]),
            **connections,
        }
        payload = {
            "data": {
                "repository": {
                    "id": "R_fixture",
                    "pullRequests": {"nodes": [pull]},
                }
            }
        }
        return module, timestamp, payload

    def test_collector_rejects_invalid_limits_before_fetching(self):
        module, timestamp, payload = self.collector_fixture()
        for limit in (0, -1, 101, True, 1.5, "2"):
            with self.subTest(limit=limit):
                with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]) as gh:
                    with self.assertRaisesRegex(ValueError, "limit"):
                        list(module.collect("example/project", limit, timestamp))
                gh.assert_not_called()

    def test_collector_accepts_limit_boundaries(self):
        module, timestamp, payload = self.collector_fixture()
        for limit in (1, 100):
            with self.subTest(limit=limit):
                with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]) as gh:
                    (record,) = module.collect("example/project", limit, timestamp)
                self.assertEqual(record["pull_request"]["number"], 7)
                self.assertEqual(gh.call_count, 2)
                self.assertEqual(gh.call_args.args[:2], ("api", "graphql"))
                self.assertIn(f"limit={limit}", gh.call_args.args)

    def test_collector_rejects_invalid_timestamps_before_fetching(self):
        module, _, payload = self.collector_fixture()
        for timestamp in (
            "not-a-date",
            "2026-12-27",
            "2026-12-27T00:00:00",
            "2026-02-30T00:00:00Z",
            "2026-12-27T00:00:00+00:60",
            "2016-12-31T23:59:60+01:00",
            "2017-12-31T23:59:60Z",
        ):
            with self.subTest(timestamp=timestamp):
                with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]) as gh:
                    with self.assertRaisesRegex(ValueError, "collected_at"):
                        list(module.collect("example/project", 1, timestamp))
                gh.assert_not_called()

    def test_collector_preserves_valid_timestamps_verbatim(self):
        module, _, payload = self.collector_fixture()
        for timestamp in (
            "2026-12-27T00:00:00Z",
            "2026-12-27T05:30:00+05:30",
            "2016-12-31T23:59:60Z",
            "2017-01-01T05:29:60.25+05:30",
        ):
            with self.subTest(timestamp=timestamp):
                with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]):
                    (record,) = module.collect("example/project", 1, timestamp)
                self.assertEqual(record["provenance"]["collected_at"], timestamp)

    def test_collector_supports_legacy_datetime(self):
        module, _, payload = self.collector_fixture()

        class LegacyDateTime(datetime.datetime):
            @classmethod
            def fromisoformat(cls, value):
                if value.endswith("Z"):
                    raise ValueError("legacy fromisoformat requires a numeric UTC offset")
                # The collector accepts numeric offsets with six characters, including the sign.
                fraction = value[19:-6]
                if fraction.startswith(".") and len(fraction[1:]) not in (3, 6):
                    raise ValueError("legacy fromisoformat requires three or six fractional digits")
                return super().fromisoformat(value)

        legacy_datetime = SimpleNamespace(datetime=LegacyDateTime, timezone=datetime.timezone)
        metadata = {"visibility": "public"}
        with patch.object(module, "datetime", legacy_datetime):
            for timestamp in (
                "2026-12-27T00:00:00Z",
                "2026-12-27t00:00:00.123456789z",
                "2016-12-31T23:59:60Z",
                "2017-01-01T05:29:60.25+05:30",
            ):
                with self.subTest(timestamp=timestamp):
                    with patch.object(module, "gh", side_effect=[metadata, payload]):
                        (record,) = module.collect("example/project", 1, timestamp)
                    self.assertEqual(record["provenance"]["collected_at"], timestamp)

            with self.subTest(entry_point="CLI default"):
                with patch.object(module, "gh", side_effect=[metadata, payload]), patch.object(
                    sys, "argv", ["collect_github_prs.py", "--repo", "example/project", "--limit", "1"]
                ), patch.object(sys, "stdout", new_callable=io.StringIO) as stdout:
                    module.main()
                (line,) = stdout.getvalue().splitlines()
                record = json.loads(line)
                self.assertEqual(record["record_id"], "github:example/project#pr-7")
                self.assertRegex(
                    record["provenance"]["collected_at"],
                    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?Z$",
                )

    def test_cli_rejects_invalid_timestamp_without_fetching(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/collect_github_prs.py"),
             "--repo", "example/project", "--limit", "1", "--collected-at", "not-a-date"],
            env={"PATH": ""}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("collection failed: collected_at", result.stderr)

    def test_collector_rejects_invalid_repository_names_before_fetching(self):
        module, timestamp, payload = self.collector_fixture()
        payload["data"]["repository"]["pullRequests"]["nodes"] = []
        for repository in ("/repo", "owner/", "a/b/c", None, "", "owner"):
            with self.subTest(repository=repository):
                with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]) as gh:
                    with self.assertRaisesRegex(ValueError, "repository.*owner/repository"):
                        list(module.collect(repository, 1, timestamp))
                    gh.assert_not_called()

    def test_collector_accepts_mixed_case_repository_name_with_punctuation(self):
        module, timestamp, payload = self.collector_fixture()
        metadata = {"visibility": "public", "full_name": "Mixed-Owner/Some.Repo_Name"}
        with patch.object(module, "gh", side_effect=[metadata, payload]) as gh:
            (record,) = module.collect("Mixed-Owner/some.Repo_Name", 1, timestamp)

        gh.assert_any_call("api", "repos/Mixed-Owner/some.Repo_Name")
        self.assertIn("owner=Mixed-Owner", gh.call_args.args)
        self.assertIn("repo=some.Repo_Name", gh.call_args.args)
        self.assertEqual(record["source"]["repository"], "Mixed-Owner/Some.Repo_Name")
        self.assertEqual(record["record_id"], "github:Mixed-Owner/Some.Repo_Name#pr-7")

    def test_collector_preserves_github_node_ids(self):
        module, timestamp, payload = self.collector_fixture()
        with patch.object(module, "gh", side_effect=[{"visibility": "public"}, payload]) as gh:
            (record,) = module.collect("example/project", 1, timestamp)

        self.assertEqual(gh.call_count, 2)
        self.assertEqual(record["pull_request"]["labels"], ["bug"])
        self.assertEqual(record["pull_request"]["closing_issues"], ["https://github.com/example/project/issues/1"])
        graphql_args = gh.call_args.args
        self.assertEqual(graphql_args[:2], ("api", "graphql"))
        query = next(arg.removeprefix("query=") for arg in graphql_args if arg.startswith("query="))
        self.assertRegex(query, r"\brepository\s*\([^)]*\)\s*\{\s*id\b")
        self.assertRegex(query, r"\bpullRequests\s*\([^)]*\)\s*\{\s*nodes\s*\{\s*id\b")
        self.assertEqual(record["record_id"], "github:example/project#pr-7")
        self.assertEqual(record["source"]["repository_node_id"], "R_fixture")
        self.assertEqual(record["pull_request"]["node_id"], "PR_fixture")

        schema = json.loads((ROOT / "schemas" / "pr-record.schema.json").read_text())
        for section, id_field in (("source", "repository_node_id"), ("pull_request", "node_id")):
            with self.subTest(section=section):
                section_schema = schema["properties"][section]
                self.assertEqual(section_schema["properties"][id_field], {"type": "string", "minLength": 1})
                current_fields = set(record[section])
                legacy_fields = current_fields - {id_field}
                self.assertLessEqual(set(section_schema["required"]), legacy_fields)
                self.assertLessEqual(current_fields, set(section_schema["properties"]))

    def test_collector_uses_canonical_repository_name(self):
        module, timestamp, payload = self.collector_fixture()
        metadata = {"visibility": "public", "full_name": "example/Project"}
        with patch.object(module, "gh", side_effect=[metadata, payload, metadata, payload]):
            (canonical_record,) = module.collect("example/Project", 1, timestamp)
            (alternate_record,) = module.collect("example/project", 1, timestamp)

        self.assertEqual(canonical_record["record_id"], "github:example/Project#pr-7")
        self.assertEqual(canonical_record["source"]["repository"], "example/Project")
        self.assertEqual(alternate_record, canonical_record)

    def test_collector_paginates_nested_connections_independently(self):
        issue_urls = [f"https://github.com/example/project/issues/{number}" for number in range(1, 22)]
        label_names = [f"label-{number:02d}" for number in range(52)]
        module, timestamp, payload = self.collector_fixture(
            closingIssuesReferences=connection_page([{"url": url} for url in issue_urls[1:]], "issues-1"),
            labels=connection_page([{"name": name} for name in label_names[2:]], "labels-1"),
        )
        followups = {
            "issues-1": ("closingIssuesReferences", connection_page([{"url": issue_urls[0]}])),
            "labels-1": ("labels", connection_page([{"name": label_names[1]}], "labels-2")),
            "labels-2": ("labels", connection_page([{"name": label_names[0]}])),
        }
        page_info = "pageInfo { hasNextPage endCursor }"

        def fake_gh(*args):
            if args == ("api", "repos/example/project"):
                return {"visibility": "public"}
            self.assertEqual(args[:2], ("api", "graphql"))
            query = next(arg.removeprefix("query=") for arg in args if arg.startswith("query="))
            if "limit=1" in args:
                return payload
            self.assertIn("id=PR_fixture", args)
            cursor = next(arg.removeprefix("cursor=") for arg in args if arg.startswith("cursor="))
            field, page = followups.pop(cursor)
            self.assertIn(f"{field}(", query)
            self.assertIn("after:$cursor", query)
            self.assertIn(page_info, query)
            return {"data": {"node": {field: page}}}

        with patch.object(module, "gh", side_effect=fake_gh) as gh:
            (record,) = module.collect("example/project", 1, timestamp)

        self.assertEqual(record["pull_request"]["closing_issues"], sorted(issue_urls))
        self.assertEqual(record["pull_request"]["labels"], label_names)
        self.assertEqual(followups, {})
        self.assertEqual(gh.call_count, 5)
        initial_query = next(arg for arg in gh.call_args_list[1].args if arg.startswith("query="))
        self.assertEqual(initial_query.count(page_info), 2)

    def test_collector_deduplicates_overlapping_pages_per_pull_request(self):
        issue_url = "https://github.com/example/project/issues"
        cases = (
            ("labels", "name", "labels", ("Bug", "bug", "owner")),
            ("closingIssuesReferences", "url", "closing_issues", (f"{issue_url}/1", f"{issue_url}/2", f"{issue_url}/3")),
        )
        for field, node_field, record_field, expected in cases:
            with self.subTest(field=field):
                first, shared, last = expected
                module, timestamp, payload = self.collector_fixture(**{
                    field: connection_page([{node_field: shared}, {node_field: first}], "page-2"),
                })
                pulls = payload["data"]["repository"]["pullRequests"]["nodes"]
                pulls.append({
                    **pulls[0],
                    "id": "PR_second",
                    "number": 8,
                    "url": "https://github.com/example/project/pull/8",
                    field: connection_page([{node_field: shared}]),
                })
                next_page = connection_page([{node_field: last}, {node_field: shared}])
                responses = [{"visibility": "public"}, payload, {"data": {"node": {field: next_page}}}]
                with patch.object(module, "gh", side_effect=responses):
                    first_record, second_record = module.collect("example/project", 2, timestamp)

                self.assertEqual(first_record["pull_request"][record_field], list(expected))
                self.assertEqual(second_record["pull_request"][record_field], [shared])

    def test_collector_rejects_stalled_nested_pagination(self):
        for field in ("closingIssuesReferences", "labels"):
            for stall in ("missing", "repeated"):
                with self.subTest(field=field, stall=stall):
                    first_page = connection_page([], "stalled")
                    if stall == "missing":
                        del first_page["pageInfo"]["endCursor"]
                    module, timestamp, payload = self.collector_fixture(**{field: first_page})
                    responses = [{"visibility": "public"}, payload]
                    if stall == "repeated":
                        responses.append({"data": {"node": {field: connection_page([], "stalled")}}})
                    with patch.object(module, "gh", side_effect=responses) as gh:
                        with self.assertRaisesRegex(ValueError, rf"{field} pagination.*{stall}.*cursor"):
                            next(module.collect("example/project", 1, timestamp))
                    self.assertEqual(gh.call_count, len(responses))

    def test_jsonl_has_unique_ids(self):
        records = []
        for path in (ROOT / "data").rglob("*.jsonl"):
            records.extend(load_jsonl(path))
        ids = [record.get("id", record.get("record_id")) for record in records]
        self.assertEqual(len(ids), len(set(ids)))

    def test_huggingface_publications_are_immutable(self):
        manifest = json.loads((ROOT / "datasets" / "huggingface.json").read_text())
        self.assertEqual(manifest["visibility"], "private")
        for publication in manifest["publications"]:
            self.assertRegex(publication["revision"], r"^[0-9a-f]{40}$")
            self.assertIn(publication["revision"], publication["revisionUrl"])
            for item in publication["files"]:
                self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
