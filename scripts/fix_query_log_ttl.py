#!/usr/bin/env python3
"""One-time fix: rewrite string expiresAt values in the query log as numbers so DynamoDB TTL deletes them.

Usage: python3 scripts/fix_query_log_ttl.py pulpit-queries-dev [--apply]
Without --apply it only counts the rows it would change.
"""

import sys

import boto3

table_name, apply = sys.argv[1], "--apply" in sys.argv
table = boto3.resource("dynamodb").Table(table_name)
key_names = [k["AttributeName"] for k in table.key_schema]
scan = {"ProjectionExpression": ", ".join(f"#{i}" for i in range(len(key_names) + 1)),
        "ExpressionAttributeNames": {f"#{i}": name for i, name in enumerate(key_names + ["expiresAt"])}}
changed = 0
while True:
    page = table.scan(**scan)
    for item in page["Items"]:
        if isinstance(item.get("expiresAt"), str):
            changed += 1
            if apply:
                table.update_item(Key={k: item[k] for k in key_names}, UpdateExpression="SET expiresAt = :e",
                                  ExpressionAttributeValues={":e": int(item["expiresAt"])})
    if "LastEvaluatedKey" not in page:
        break
    scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]
print(f"{'Updated' if apply else 'Would update'} {changed} rows")
