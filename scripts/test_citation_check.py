#!/usr/bin/env python3
"""Offline tests for the report-only citation check and its optional enforcement."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda/query"))
from citation_check import check_citations, repair_citations, withheld_answer  # noqa: E402
import test_korean_search as legacy_tests  # noqa: E402
service = legacy_tests.query_service

SERMONS = [
    {"sermon_id": "grace", "title": "은혜의 복음", "date": "2026-01-04", "matched_chunks": [{"text": "은혜", "score": 0.7}]},
    {"sermon_id": "hope", "title": "Living Hope", "date": "2026-02-01", "matched_chunks": [{"text": "hope", "score": 0.6}]},
]
UNCITED = "Grace is a gift, as the pastor taught."


def answer_with(answer, enforce=None, invoke=None):
    env = {"PULPIT_CITATION_ENFORCE": enforce} if enforce else {}
    with patch.dict(os.environ, env), patch.multiple(service,
            get_retrieval_config=Mock(return_value={}), get_index_cache_marker=Mock(return_value="snapshot"),
            check_cache=Mock(return_value=None), analyze_question=Mock(return_value={}),
            find_relevant_sermons=Mock(return_value=SERMONS),
            invoke_bedrock=invoke or Mock(return_value=answer), cache_answer=Mock(), log_query=Mock(),
            log_retrieval_eval=Mock()):
        result = service.answer_question("What did the pastor teach about grace?")
        logged = service.log_retrieval_eval.call_args.args
    return result, logged


class CitationCheckTests(unittest.TestCase):
    def test_citing_a_sermon_that_was_not_retrieved_fails(self):
        result = check_citations("Grace [Living Hope — 2026-02-01] and [Other Sermon — 2025-05-05].", SERMONS)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["unresolved"], ["Other Sermon — 2025-05-05"])
        # A real title with another sermon's date, or an ordinal past the count, is not a retrieved source.
        self.assertEqual(check_citations("[Living Hope — 2026-01-04]", SERMONS)["status"], "fail")
        self.assertEqual(check_citations("[Sermon 3]", SERMONS)["unresolved"], ["Sermon 3"])

    def test_answer_without_citation_fails(self):
        result = check_citations(UNCITED, SERMONS)
        self.assertEqual((result["status"], result["citations"]), ("fail", []))
        self.assertEqual(check_citations("See [the notes](https://example.com).", SERMONS)["status"], "fail")

    def test_english_and_korean_citations_by_title_date_and_ordinal_pass(self):
        english = ('#### Sermon 1: "Living Hope" [2026-02-01]\n- Hope endures [Living Hope — 2026-02-01]\n'
                   "- Grace is free [Sermon 1] [“LIVING  HOPE”]\n[Context truncated to stay under the answer model limit.]")
        korean = ('#### 설교 1: "은혜의 복음" [2026-01-04]\n- 은혜는 선물입니다 [은혜의 복음 — 2026-01-04]\n'
                  "- 소망 [설교 2] [２０２６-０２-０１] [링크](https://example.com)")
        for answer, cited in ((english, 4), (korean, 4)):
            result = check_citations(answer, SERMONS)
            self.assertEqual(result["status"], "pass", result)
            self.assertEqual((len(result["citations"]), result["unresolved"]), (cited, []))

    def test_shortened_titles_resolve_while_bible_references_and_quotes_are_not_sources(self):
        sermons = [{"title": "#8 “결혼에 관하여” 창세기 2장 18-25절ㅣ이혜진 목사", "date": "2025-10-12",
                    "matched_chunks": [{"text": "고요, 평온, 평화가 창조되었다"}]}]
        answer = "[결혼에 관하여 - 창세기 — 2025-10-12] [1 Kings 14] [창세기 2:24] [고요 평온 평화가 창조되었다] [He]"
        result = check_citations(answer, sermons)
        self.assertEqual((result["status"], result["citations"]), ("pass", ["결혼에 관하여 - 창세기 — 2025-10-12"]))
        # A title piece with another date, a made-up title, or a note is still an unknown source.
        self.assertEqual(check_citations('[Sermon 1 — "결혼에 관하여"]', sermons)["status"], "pass")
        for span in ("[결혼에 관하여 — 2024-01-01]", "[Other Sermon]", "[Same sermon]", '[Sermon 2 — "결혼에 관하여"]'):
            self.assertEqual(check_citations(f"[결혼에 관하여] {span}", sermons)["status"], "fail", span)
        # Only bracketed references and quotes is an answer that cites no sermon.
        self.assertEqual(check_citations("[1 Kings 14]", sermons)["reason"], "answer cites no retrieved sermon")

    def test_one_syllable_title_slips_are_repaired_only_toward_a_retrieved_sermon(self):
        sermons = [{"title": "금요저녁예배ㅣThen How? 누가복음 11장", "date": "2026-01-10"},
                   {"title": '신년예배ㅣ“복이 있나니” | 온라인', "date": "2023-01-02"}]
        answer = '[금요저녕예배ㅣThen How? — 2026-01-10] [신년예배ㅣ"복이 애나니"] [Sermon 1]'
        repaired = repair_citations(answer, sermons)
        self.assertEqual(repaired, '[금요저녁예배ㅣThen How? — 2026-01-10] [신년예배ㅣ“복이 있나니”] [Sermon 1]')
        self.assertEqual(check_citations(repaired, sermons)["status"], "pass")
        # Two slips, an English slip, or the right title with another sermon's date stay unresolved.
        for span in ("[금요저녕예뱌ㅣThen How?]", "[금요저녁예배ㅣThen Hew?]", "[금요저녕예배ㅣThen How? — 2023-01-02]"):
            self.assertEqual(check_citations(repair_citations(span, sermons), sermons)["status"], "fail", span)
        result, _ = answer_with("Hope [Living Hpoe — 2026-02-01] [은혜의 복윽]")
        self.assertEqual(result["answer"], "Hope [Living Hpoe — 2026-02-01] [은혜의 복음]")

    def test_messages_that_are_not_generated_answers_are_skipped(self):
        for language in ("en", "ko"):
            for message in (service.no_results_answer(language), service.crisis_redirect_answer(language)):
                self.assertEqual(check_citations(message, SERMONS)["status"], "skipped")
        error = ClientError({"Error": {"Code": "ServiceUnavailableException"}}, "Converse")
        result, _ = answer_with(None, invoke=Mock(side_effect=error))
        self.assertTrue(result["answer_generation_unavailable"])
        self.assertEqual(result["citation_check"]["status"], "skipped")
        with patch.object(service, "answer_language_for_question", return_value="ko"):
            result, _ = answer_with(None, invoke=Mock(side_effect=error))
        self.assertEqual(result["citation_check"]["status"], "skipped")

    def test_report_only_by_default(self):
        result, logged = answer_with(UNCITED)
        self.assertEqual(result["answer"], UNCITED)
        self.assertFalse(result["answer_generation_unavailable"])
        self.assertNotIn("answer_withheld_reason", result)
        self.assertEqual(result["citation_check"]["status"], "fail")
        self.assertEqual(logged[-1], result["citation_check"])

    def test_enforcement_withholds_a_failing_answer_and_keeps_sources(self):
        result, _ = answer_with(UNCITED, enforce="1")
        self.assertEqual(result["answer"], withheld_answer("en"))
        self.assertTrue(result["answer_generation_unavailable"])
        self.assertEqual(result["answer_withheld_reason"], "answer cites no retrieved sermon")
        self.assertEqual(len(result["sources"]), 2)
        cited, _ = answer_with("Hope [Living Hope — 2026-02-01]", enforce="1")
        self.assertEqual(cited["answer"], "Hope [Living Hope — 2026-02-01]")
        self.assertNotIn("answer_withheld_reason", cited)

    def test_withheld_answer_survives_the_short_cache_round_trip(self):
        result, _ = answer_with(UNCITED, enforce="1")
        table = Mock()
        with patch.object(service.dynamodb, "Table", return_value=table):
            service.cache_answer("question", result, index_marker="snapshot")
            item = table.put_item.call_args.kwargs["Item"]
            cached_at = service.datetime.fromisoformat(item["cachedAt"]).timestamp()
            self.assertLessEqual(item["expiresAt"] - cached_at, 60)
            stored = {key: TypeDeserializer().deserialize(TypeSerializer().serialize(value))
                      for key, value in item.items()}
            table.get_item.return_value = {"Item": stored}
            cached = service.check_cache("question", index_marker="snapshot")
        self.assertEqual(cached["citation_check"], result["citation_check"])
        self.assertEqual(cached["answer_withheld_reason"], result["answer_withheld_reason"])
        self.assertTrue(cached["answer_generation_unavailable"])


class ClaudeAnswerTests(unittest.TestCase):
    """A "claude-" answer model goes to the Claude API, screened by the Bedrock guardrail on both sides."""

    def invoke(self, blocks, stop="end_turn", input_action="NONE", output_action="NONE"):
        reply = SimpleNamespace(content=blocks, stop_reason=stop, _request_id="req_test")
        client = Mock()
        client.messages.create.return_value = reply
        guard = Mock(side_effect=[{"action": input_action, "outputs": [{"text": "input blocked"}]},
                                  {"action": output_action, "outputs": [{"text": "output blocked"}]}])
        with patch.multiple(service, ANSWER_MODEL_ID="claude-haiku-5-5", claude_client=Mock(return_value=client)), \
                patch.object(service.bedrock, "apply_guardrail", guard):
            try:
                return service.invoke_bedrock("prompt", "en"), client, guard
            except service.AnswerUnavailable as error:
                return error, client, guard

    def test_reads_the_text_after_a_thinking_block_and_screens_both_sides(self):
        answer, client, guard = self.invoke([SimpleNamespace(type="thinking", thinking=""),
                                             SimpleNamespace(type="text", text=UNCITED)])
        self.assertEqual(answer, UNCITED)
        self.assertEqual([call.kwargs["source"] for call in guard.call_args_list], ["INPUT", "OUTPUT"])
        sent = client.messages.create.call_args.kwargs
        self.assertEqual(sent["model"], "claude-haiku-5-5")
        self.assertFalse({"temperature", "top_p", "top_k"} & set(sent))  # Haiku 5.5 rejects sampling parameters

    def test_guardrail_interventions_replace_the_answer(self):
        answer, client, _ = self.invoke([], input_action="GUARDRAIL_INTERVENED")
        self.assertEqual(answer, "input blocked")
        client.messages.create.assert_not_called()
        answer, _, _ = self.invoke([SimpleNamespace(type="text", text=UNCITED)], output_action="GUARDRAIL_INTERVENED")
        self.assertEqual(answer, "output blocked")

    def test_a_refusal_or_empty_reply_shows_sources_instead(self):
        for blocks, stop in (([], "refusal"), ([SimpleNamespace(type="thinking", thinking="")], "max_tokens")):
            error, _, guard = self.invoke(blocks, stop)
            self.assertIsInstance(error, service.AnswerUnavailable)
            self.assertEqual(guard.call_count, 1)  # nothing to screen on the way out
        result, _ = answer_with(None, invoke=Mock(side_effect=error))
        self.assertTrue(result["answer_generation_unavailable"])
        self.assertEqual(result["citation_check"]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
