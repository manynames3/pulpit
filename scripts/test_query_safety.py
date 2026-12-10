#!/usr/bin/env python3
"""Offline tests for crisis detection, query-log expiry, catalog hiding and request validation."""

import importlib.util
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda" / "query"))
for key, value in {
    "AWS_EC2_METADATA_DISABLED": "true", "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
    "BEDROCK_MODEL_PLANNER": "amazon.nova-lite-v1:0", "BEDROCK_MODEL_RERANKER": "amazon.nova-lite-v1:0",
    "BEDROCK_MODEL_ANSWER": "amazon.nova-lite-v1:0", "TRANSCRIPT_BUCKET": "test-bucket",
    "GUARDRAIL_ID": "test-guardrail", "GUARDRAIL_VERSION": "1", "DYNAMODB_TABLE": "test-query-log",
    "CACHE_TABLE": "test-cache", "PASTOR_CONTACT": "test@example.com", "ENVIRONMENT": "test",
}.items():
    os.environ.setdefault(key, value)

import handler  # noqa: E402
import query_service  # noqa: E402

os.environ.setdefault("INGEST_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/0/test-queue")
_spec = importlib.util.spec_from_file_location("admin_trigger", Path(__file__).resolve().parents[1] / "lambda" / "admin-trigger" / "handler.py")
admin_trigger = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(admin_trigger)


def test_crisis_detection():
    for text in ["죽고 싶어요", "I want to die", "I don’t want to live anymore",
                 "my husband is abusing me", "자해를 했어요"]:
        assert query_service.is_crisis_disclosure(text), text
    for text in ["What did the pastor say about substance abuse?",
                 "How should a church respond to abuse of power?", "What is grace?"]:
        assert not query_service.is_crisis_disclosure(text), text


def test_query_log_expiry_is_a_number():
    # DynamoDB TTL ignores string values, so a string here keeps questions forever.
    items = []

    class Table:
        def put_item(self, Item):
            items.append(Item)

    original = query_service.dynamodb
    try:
        query_service.dynamodb = type("FakeDynamo", (), {"Table": lambda self, _name: Table()})()
        query_service.log_query("user", "member", "question", "answer")
    finally:
        query_service.dynamodb = original
    assert isinstance(items[0]["expiresAt"], int)


def test_catalog_hides_hidden_sermons():
    originals = query_service.get_sermon_index, query_service.get_retrieval_config
    try:
        query_service.get_sermon_index = lambda: [{"sermon_id": "shown", "date": "2026-01-01"},
                                                  {"sermon_id": "hidden", "date": "2026-01-02"}]
        query_service.get_retrieval_config = lambda: {"hiddenSermons": ["hidden"]}
        ids = [s["sermon_id"] for s in query_service.build_catalog_response()["sermons"]]
    finally:
        query_service.get_sermon_index, query_service.get_retrieval_config = originals
    assert ids == ["shown"]


def test_bad_query_bodies_get_400():
    for body in ["not json", json.dumps({"question": 5}), json.dumps(["x"]), json.dumps({}),
                 json.dumps({"question": "x" * (handler.MAX_QUESTION_CHARS + 1)})]:
        result = handler.lambda_handler({"httpMethod": "POST", "resource": "/query", "body": body}, None)
        assert result["statusCode"] == 400, body


def test_bad_admin_bodies_get_400_without_queuing():
    sent = []
    original = admin_trigger.sqs
    admin_trigger.sqs = type("FakeSqs", (), {"send_message": lambda self, **kw: sent.append(kw)})()
    try:
        for body in ["[]", "null", "5", "not json", json.dumps({"maxNewPerRun": "abc"})]:
            event = {"body": body, "requestContext": {"authorizer": {"claims": {"cognito:groups": "staff"}}}}
            assert admin_trigger.lambda_handler(event, None)["statusCode"] == 400, body
    finally:
        admin_trigger.sqs = original
    assert not sent


if __name__ == "__main__":
    test_crisis_detection()
    test_query_log_expiry_is_a_number()
    test_catalog_hides_hidden_sermons()
    test_bad_query_bodies_get_400()
    test_bad_admin_bodies_get_400_without_queuing()
    print("Query safety tests passed")
