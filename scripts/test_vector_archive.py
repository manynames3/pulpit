#!/usr/bin/env python3
"""Offline regression checks for snapshot consistency and bounded retrieval."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda/query"))
from archive_store import ArchiveStore, ArchiveUnavailable, MANIFEST_KEY, publish_snapshot
import scripture
import test_korean_search as legacy_tests
service = legacy_tests.query_service


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.reads = []

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        self.reads.append(Key)
        return {"Body": io.BytesIO(self.objects[Key])}


class FakeVectors:
    def __init__(self):
        self.items = {}
        self.incomplete = False
        self.filters = []

    def get_index(self, **kwargs):
        return {"index": {"dimension": 256, "distanceMetric": "cosine"}}

    def put_vectors(self, vectors, **kwargs):
        self.items.update({v["key"]: v for v in vectors})

    def get_vectors(self, keys, **kwargs):
        return {"vectors": [] if self.incomplete else [self.items[k] for k in keys]}

    def query_vectors(self, filter, **kwargs):
        self.filters.append(filter)
        return {"vectors": [{**v, "distance": 0.1} for v in self.items.values()
                            if v["metadata"]["snapshot"] == filter["snapshot"]]}


def fixture():
    return {"generated_at": "2026-10-07", "sermons": [
        {"sermon_id": "ark", "title": "Noah", "date": "2026-01-01", "chunks": [
            {"chunk_id": "ark:0", "chunk_index": 0, "text": "노아의 방주를 지으라. 고고학자들이 발굴한 유적. failures",
             "embedding": [0.1] * 256},
            {"chunk_id": "ark:1", "chunk_index": 1, "text": "하나님의 인도하심", "embedding": [0.2] * 256}]},
        {"sermon_id": "money", "title": "돈", "date": "2026-02-01", "chunks": [
            {"chunk_id": "money:0", "chunk_index": 0, "text": "돈을 사랑하지 말라", "embedding": [0.3] * 256}]}]}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.s3, self.vectors = FakeS3(), FakeVectors()
        self.aliases = service.ENGLISH_LEXICAL_ALIASES
        self.manifest = publish_snapshot(self.s3, self.vectors, "bucket", fixture(), "index", self.aliases)
        self.store = ArchiveStore(self.s3, self.vectors, "bucket")

    def test_catalog_never_reads_vectors_or_legacy_index(self):
        manifest = self.store.load_manifest()
        self.assertEqual(len(manifest["sermons"]), 2)
        self.assertNotIn("chunks", manifest["sermons"][0])
        self.assertNotIn("embedding", manifest["sermons"][0])
        self.assertEqual(self.s3.reads, [MANIFEST_KEY])

    def test_korean_morphology_and_english_forms(self):
        for query, expected in [("방주", "ark"), ("고고학", "ark"), ("돈", "money"), ("fail", "ark")]:
            hits = self.store.lexical_candidates(self.manifest, [query], self.aliases, service.term_count)
            self.assertTrue(hits, query)
            self.assertEqual(hits[0][1], expected)
        self.assertTrue(all("/lexical/" in k for k in self.s3.reads))

    def test_failed_import_preserves_active_snapshot(self):
        before = self.s3.objects[MANIFEST_KEY]
        changed = fixture()
        changed["generated_at"] = "next"
        self.vectors.incomplete = True
        with self.assertRaises(ArchiveUnavailable):
            publish_snapshot(self.s3, self.vectors, "bucket", changed, "index", self.aliases)
        self.assertEqual(self.s3.objects[MANIFEST_KEY], before)

    def test_snapshot_filter_excludes_old_chunks(self):
        changed = fixture()
        changed["sermons"] = changed["sermons"][:1]
        manifest = publish_snapshot(self.s3, self.vectors, "bucket", changed, "index", self.aliases)
        hits = self.store.semantic_candidates(manifest, [0.1] * 256)
        self.assertEqual({h[1] for h in hits}, {"ark"})
        self.assertEqual(self.vectors.filters[-1], {"snapshot": manifest["snapshot"]})

    def test_runtime_union_hides_sermons_and_keeps_neighbors(self):
        with patch.object(service, "archive_store", self.store), patch.object(service, "_archive_manifest", self.manifest), \
             patch.object(service, "embed_text", return_value=[0.1] * 256), \
             patch.object(self.store, "semantic_candidates", return_value=[]), \
             patch.object(service, "rerank_evidence_chunks", side_effect=lambda q, a, hits: hits):
            index = [s for s in self.manifest["sermons"] if s["sermon_id"] == "ark"]
            result = service.find_relevant_sermons_from_vectors(index, "고고학", {}, {})
        self.assertEqual([s["sermon_id"] for s in result], ["ark"])
        self.assertTrue(any(c["neighbor"] for c in result[0]["matched_chunks"]))
        self.assertTrue(all("transcripts/index.json" != k for k in self.s3.reads))

    def test_korean_compound_matches_spaced_halves_but_not_one_half(self):
        def found(text):
            payload = fixture()
            payload["sermons"][0]["chunks"][0]["text"] = text
            manifest = publish_snapshot(self.s3, self.vectors, "bucket", payload, "index", self.aliases)
            hits = self.store.lexical_candidates(manifest, ["인구조사"], self.aliases, service.term_count)
            return [cid for cid, _, _ in hits]
        self.assertEqual(found("다윗이 인구조사를 명했다"), ["ark:0"])
        self.assertEqual(found("다윗이 인구 조사를 명했다"), ["ark:0"])
        self.assertEqual(found("인구가 많았다"), [])

    def test_abstains_only_when_a_korean_term_was_searched_and_nothing_is_close(self):
        def retrieve(question, similarity):
            with patch.multiple(service, archive_store=self.store, _archive_manifest=self.manifest,
                                embed_text=Mock(return_value=[0.1] * 256),
                                rerank_evidence_chunks=lambda q, a, hits: hits), \
                 patch.object(self.store, "semantic_candidates", return_value=[("ark:1", "ark", similarity)]):
                return service.find_relevant_sermons_from_vectors(self.manifest["sermons"], question, {}, {})
        self.assertEqual(retrieve("목사님이 안락사에 대해 설교하신 적이 있나요?", 0.56), [])
        self.assertTrue(retrieve("목사님이 안락사에 대해 설교하신 적이 있나요?", 0.65))
        self.assertTrue(retrieve("What has the pastor said about euthanasia?", 0.56))

    def test_references_parse_korean_english_ranges_and_ordinary_words(self):
        def parsed(text):
            return [(scripture.BOOKS[b][2], c, v, w) for b, c, v, w in scripture.references(text)]
        self.assertEqual(parsed("갈 6:9"), [("Galatians", 6, 9, 9)])
        self.assertEqual(parsed("갈라디아서 6장 9절을 본문으로"), [("Galatians", 6, 9, 9)])
        self.assertEqual(parsed("Which sermon is based on 1 Corinthians 7:5?"), [("1_Corinthians", 7, 5, 5)])
        self.assertEqual(parsed("Psalm 67"), [("Psalm|Psalms", 67, None, None)])
        self.assertEqual(parsed("신 3:23-28/눅 22:39-44"), [("Deuteronomy", 3, 23, 28), ("Luke", 22, 39, 44)])
        self.assertEqual([c for _, c, _, _ in parsed("열왕기하 6장 24절 - 8장 6절")], [6, 7, 8])
        self.assertEqual(parsed("오전 10시 30분, 전 3번, 시 5개"), [])
        self.assertEqual([scripture.match_level(scripture.references("갈 6:9"), scripture.references(t))
                          for t in ("갈 6:7-10", "갈 6:1-5", "갈 5:9")], [2, 1, 0])

    def test_named_passage_is_found_through_abbreviated_metadata(self):
        payload = fixture()
        payload["sermons"][1]["scripture_references"] = ["갈 6:9"]
        manifest = publish_snapshot(self.s3, self.vectors, "bucket", payload, "index", self.aliases)
        with patch.multiple(service, archive_store=self.store, _archive_manifest=manifest, embed_text=Mock(return_value=None),
                            rerank_evidence_chunks=lambda q, a, hits: hits):
            result = service.find_relevant_sermons_from_vectors(
                manifest["sermons"], "갈라디아서 6장 9절을 본문으로 한 설교가 있나요?", {}, {})
        self.assertEqual(result[0]["sermon_id"], "money")

    def test_a_named_date_finds_that_sermon_but_verse_ranges_are_not_dates(self):
        self.assertEqual(service.question_dates("2026년 11월 29일, 12/6/2026, Nov 1st, 2026-02-01 설교"),
                         {(2026, 11, 29), (2026, 12, 6), (None, 11, 1), (2026, 2, 1)})
        self.assertEqual(service.question_dates("창세기 20장 1-18절, 갈 6:9, 13월 40일, 3.5 years"), set())
        manifest = publish_snapshot(self.s3, self.vectors, "bucket", fixture(), "index", self.aliases)
        for question in ("2월 1일 설교에서 무엇을 말씀하셨나요?", "What was the February 1 sermon about?"):
            with patch.multiple(service, archive_store=self.store, _archive_manifest=manifest, embed_text=Mock(return_value=None),
                                rerank_evidence_chunks=lambda q, a, hits: list(reversed(hits))):
                result = service.find_relevant_sermons_from_vectors(manifest["sermons"], question, {}, {})
            self.assertEqual(result[0]["sermon_id"], "money")

    def test_reranker_order_ranks_sermons_but_a_named_passage_stays_first(self):
        def top(question, rerank, ark_refs=()):
            payload = fixture()
            payload["sermons"][0]["scripture_references"] = list(ark_refs)
            manifest = publish_snapshot(self.s3, self.vectors, "bucket", payload, "index", self.aliases)
            with patch.multiple(service, archive_store=self.store, _archive_manifest=manifest,
                                embed_text=Mock(return_value=[0.1] * 256), rerank_evidence_chunks=rerank):
                return [s["sermon_id"] for s in service.find_relevant_sermons_from_vectors(manifest["sermons"], question, {}, {})]
        keep = lambda q, a, hits: hits
        flip = lambda q, a, hits: list(reversed(hits))  # a reranker that disagrees with the retrieval scores
        self.assertEqual(top("노아의 방주에 대해 어떤 설교를 하셨나요?", keep), ["ark", "money"])
        self.assertEqual(top("노아의 방주에 대해 어떤 설교를 하셨나요?", flip), ["money", "ark"])
        self.assertEqual(top("노아의 방주와 갈 6:9에 대해 어떤 설교를 하셨나요?", flip, ["갈 6:9"]), ["ark", "money"])

    def test_invalid_embeddings_do_not_publish(self):
        before = self.s3.objects[MANIFEST_KEY]
        payload = fixture()
        payload["sermons"][0]["chunks"][0]["embedding"] = [float("nan")] * 256
        with self.assertRaises(ValueError):
            publish_snapshot(self.s3, self.vectors, "bucket", payload, "index", self.aliases)
        self.assertEqual(self.s3.objects[MANIFEST_KEY], before)

    def test_answer_cache_scores_round_trip_through_dynamodb(self):
        table = Mock()
        result = {"answer": "Answer", "sources": [{"snippets": [{"score": 0.65}]}]}
        with patch.object(service.dynamodb, "Table", return_value=table):
            service.cache_answer("question", result, index_marker="snapshot")
            item = table.put_item.call_args.kwargs["Item"]
            TypeSerializer().serialize(item)
            table.get_item.return_value = {"Item": item}
            cached = service.check_cache("question", index_marker="snapshot")
        self.assertEqual(cached["sources"][0]["snippets"][0]["score"], 0.65)
        self.assertEqual(json.loads(service.response(200, cached)["body"])["answer"], "Answer")

    def test_numeric_rerank_ids_are_validated_and_deduplicated(self):
        entry = fixture()["sermons"][0]
        hits = [service.build_chunk_hit(entry, chunk, 0.5, 1, 0.8) for chunk in entry["chunks"]]
        reply = {"output": {"message": {"content": [{"reasoningContent": {"reasoningText": {"text": "..."}}},
                                                    {"text": '{"candidate_ids":[2,2,0,99,true]}' }]}}}
        with patch.object(service, "get_intermediate_cache", return_value=None), \
             patch.object(service, "put_intermediate_cache"), \
             patch.object(service.bedrock, "converse", return_value=reply):
            result = service.rerank_evidence_chunks("question", {}, hits)
        self.assertEqual([hit["chunk_id"] for hit in result], ["ark:1", "ark:0"])

    def test_cache_poll_never_starts_model_work(self):
        with patch.object(service, "get_retrieval_config", return_value={}), \
             patch.object(service, "get_index_cache_marker", return_value="snapshot"), \
             patch.object(service, "check_cache", return_value=None), \
             patch.object(service, "analyze_question") as planner:
            result = service.answer_question("question", cache_only=True)
        self.assertEqual(result, {"processing": True})
        planner.assert_not_called()

    def test_bedrock_outage_keeps_sources_and_uses_short_cache(self):
        error = ClientError({"Error": {"Code": "ServiceUnavailableException"}}, "Converse")
        with patch.multiple(service,
            get_retrieval_config=Mock(return_value={}), get_index_cache_marker=Mock(return_value="snapshot"),
            check_cache=Mock(return_value=None), analyze_question=Mock(return_value={}),
            find_relevant_sermons=Mock(return_value=fixture()["sermons"]),
            invoke_bedrock=Mock(side_effect=error), cache_answer=Mock(), log_query=Mock(), log_retrieval_eval=Mock()):
            result = service.answer_question("cloud column")
        self.assertTrue(result["answer_generation_unavailable"])
        self.assertEqual(len(result["sources"]), 2)
        table = Mock()
        with patch.object(service.dynamodb, "Table", return_value=table):
            service.cache_answer("cloud column", result, index_marker="snapshot")
            item = table.put_item.call_args.kwargs["Item"]
            cached_at = service.datetime.fromisoformat(item["cachedAt"]).timestamp()
            self.assertLessEqual(item["expiresAt"] - cached_at, 60)
            item["expiresAt"] = 1
            table.get_item.return_value = {"Item": item}
            self.assertIsNone(service.check_cache("cloud column", index_marker="snapshot"))


if __name__ == "__main__":
    unittest.main()
