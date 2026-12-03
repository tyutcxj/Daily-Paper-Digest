import json
import unittest
from unittest.mock import patch

import requests

from src.crawler.zotero_client import ZoteroClient


def collection(key, parent=False):
    return {"data": {"key": key, "name": "fixture", "parentCollection": parent}}


def paper(key, date_added):
    return {
        "data": {
            "key": key, "itemType": "journalArticle", "title": "fixture", "dateAdded": date_added
        }
    }


def response(body, *, status=200, next_page=False):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(body).encode()
    if next_page:
        result.headers["Link"] = '<https://api.zotero.org/users/1/collections?start=2>; rel="next"'
    return result


class ZoteroCollectionScopeTests(unittest.TestCase):
    def test_resolves_paginated_subtrees_and_applies_global_sorted_limit(self):
        requested = []

        def get(url, *, params, **kwargs):
            if url.endswith("/collections"):
                requested.append(params["start"])
                if params["start"] == 0:
                    return response([collection("ROOT"), collection("UNRELATED")], next_page=True)
                return response([collection("CHILD", "ROOT"), collection("GRANDCHILD", "CHILD")])
            key = url.split("/")[-3]
            requested.append(key)
            return response({
                "ROOT": [paper("SHARED", "2026-11-01T15:00:00Z"), paper("OLDER", "2026-09-01T15:00:00Z")],
                "CHILD": [paper("NEWEST", "2026-12-01T15:00:00Z"), paper("SHARED", "2026-11-01T15:00:00Z")],
                "GRANDCHILD": [paper("MIDDLE", "2026-10-01T15:00:00Z")],
            }[key])

        with patch("src.crawler.zotero_client.requests.get", side_effect=get):
            papers, count = ZoteroClient("1", "test").get_scoped_items("ROOT, CHILD", limit=3)

        self.assertEqual(count, 3)
        self.assertEqual(requested, [0, 2, "ROOT", "CHILD", "GRANDCHILD"])
        self.assertEqual([item["id"] for item in papers], ["NEWEST", "SHARED", "MIDDLE"])

    def test_unknown_collection_does_not_read_any_papers(self):
        with patch(
            "src.crawler.zotero_client.requests.get", return_value=response([collection("ROOT")])
        ) as get:
            with self.assertRaises(ValueError) as error:
                ZoteroClient("1", "test").get_scoped_items(["UNKNOWN"])

        self.assertNotIn("UNKNOWN", str(error.exception))
        self.assertEqual(get.call_count, 1)

    def test_scoped_fetch_follows_results_count_after_short_item_page(self):
        first_page = response([paper("NEWEST", "2026-12-01T15:00:00Z")])
        first_page.headers["Total-Results"] = "2"
        with patch("src.crawler.zotero_client.requests.get", side_effect=[
            response([collection("ROOT")]), first_page,
            response([paper("SECOND", "2026-11-01T15:00:00Z")]),
        ]) as get:
            papers, _ = ZoteroClient("1", "test").get_scoped_items("ROOT", limit=2)

        self.assertEqual([item["id"] for item in papers], ["NEWEST", "SECOND"])
        self.assertEqual(get.call_args.kwargs["params"]["start"], 1)

    def test_child_fetch_failure_does_not_return_partial_profile(self):
        with patch("src.crawler.zotero_client.requests.get", side_effect=[
            response([collection("ROOT"), collection("CHILD", "ROOT")]),
            response([paper("PAPER", "2026-12-01T15:00:00Z")]),
            response({}, status=403),
        ]):
            with self.assertRaises(RuntimeError) as error:
                ZoteroClient("1", "test").get_scoped_items("ROOT")

        self.assertNotIn("CHILD", str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_collection_catalog_failure_remains_empty_for_legacy_client(self):
        with patch("src.crawler.zotero_client.requests.get", return_value=response({}, status=503)):
            self.assertEqual(ZoteroClient("1", "test").get_collections(), [])
