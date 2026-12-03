#!/usr/bin/env python3
"""Derive eval/retrieval-heldout.json from an export, using only labels that need no human judgement.

    python3 scripts/build_heldout_set.py --export /path/to/transcripts/index.json

Scripture cases: the passage is in exactly one sermon's scripture_references, that sermon's title names
the same chapter, and no other sermon names it in a title, metadata, or (by its Korean name) transcript.
Negatives: no synonym occurs anywhere in the export. Sermons the golden set already uses are left out.
Each passage or topic is put in a dev or test split by its SHA-256; tune on dev, report test.
The set covers passage lookup and abstention only. It says nothing about topical relevance.
"""

import argparse
import collections
import hashlib
import json
import re
import sys
from pathlib import Path

import evaluate_retrieval as gate

OUT = gate.ROOT / "eval" / "retrieval-heldout.json"
BOOKS = {
    "창세기": "Genesis", "출애굽기": "Exodus", "민수기": "Numbers", "신명기": "Deuteronomy", "룻기": "Ruth",
    "사무엘상": "1 Samuel", "사무엘하": "2 Samuel", "열왕기상": "1 Kings", "열왕기하": "2 Kings",
    "느헤미야": "Nehemiah", "에스라": "Ezra", "시편": "Psalm", "잠언": "Proverbs", "전도서": "Ecclesiastes",
    "이사야": "Isaiah", "에스겔": "Ezekiel", "다니엘": "Daniel", "하박국": "Habakkuk", "마태복음": "Matthew",
    "마가복음": "Mark", "누가복음": "Luke", "요한복음": "John", "사도행전": "Acts", "로마서": "Romans",
    "고린도전서": "1 Corinthians", "고린도후서": "2 Corinthians", "갈라디아서": "Galatians",
    "에베소서": "Ephesians", "빌립보서": "Philippians", "골로새서": "Colossians",
    "데살로니가전서": "1 Thessalonians", "디모데후서": "2 Timothy", "히브리서": "Hebrews",
    "야고보서": "James", "베드로전서": "1 Peter", "베드로후서": "2 Peter", "요한일서": "1 John",
    "요한계시록": "Revelation",
}
ENGLISH = {name.lower(): korean for korean, name in BOOKS.items()} | {"psalms": "시편"}
ABBREVIATIONS = {
    "창": "창세기", "출": "출애굽기", "민": "민수기", "신": "신명기", "룻": "룻기", "삼상": "사무엘상", "삼하": "사무엘하",
    "왕상": "열왕기상", "왕하": "열왕기하", "느": "느헤미야", "스": "에스라", "시": "시편", "잠": "잠언", "전": "전도서",
    "사": "이사야", "겔": "에스겔", "단": "다니엘", "합": "하박국", "마": "마태복음", "막": "마가복음", "눅": "누가복음",
    "요": "요한복음", "행": "사도행전", "롬": "로마서", "고전": "고린도전서", "고후": "고린도후서", "갈": "갈라디아서",
    "엡": "에베소서", "빌": "빌립보서", "골": "골로새서", "살전": "데살로니가전서", "딤후": "디모데후서", "히": "히브리서",
    "약": "야고보서", "벧전": "베드로전서", "벧후": "베드로후서", "요일": "요한일서", "계": "요한계시록",
}
NAMES = {name.lower(): name for name in BOOKS} | ENGLISH | ABBREVIATIONS
# A book name, or a chapter number that belongs to the last book named; "-" before a chapter makes a range.
REF_RE = re.compile(r"(?<![가-힣A-Za-z])(" + "|".join(sorted(map(re.escape, NAMES), key=len, reverse=True))
                    + r")(?=\s*\d)|(?:([-~])\s*)?(\d+)\s*(?:장|편|:)", re.IGNORECASE)
# English question, Korean question, then every synonym that must be absent from the export.
NEGATIVES = [
    ("surrogacy", "대리모", ["대리모", "대리출산", "대리 출산", "surroga"]),
    ("stem cells", "줄기세포", ["줄기세포", "줄기 세포", "stem cell"]),
    ("scientology", "사이언톨로지", ["사이언톨로지", "scientolog"]),
    ("feng shui", "풍수", ["풍수", "feng shui"]),
    ("surfing", "서핑", ["서핑", "파도타기", "파도 타기", "surfing"]),
    ("origami", "종이접기", ["종이접기", "종이 접기", "origami"]),
    ("IVF", "시험관 시술", ["시험관", "인공수정", "인공 수정", "in vitro"]),
    ("ballet", "발레", ["발레", "ballet"]),
    ("archery", "양궁", ["양궁", "archery"]),
    ("sailing", "요트", ["요트", "yacht"]),
    ("volleyball", "배구", ["배구", "volleyball"]),
    ("hypnosis", "최면", ["최면", "hypno"]),
    ("acupuncture", "침술", ["침술", "acupunct"]),
    ("werewolves", "늑대인간", ["늑대인간", "늑대 인간", "werewol"]),
    ("chess openings", "체스 오프닝", ["오프닝", "체스판", "chess"]),
]


def chapters(text):
    book = previous = None
    for name, dash, number in REF_RE.findall(str(text)):
        if name:
            book, previous = NAMES[name.lower()], None
        elif book:
            chapter = int(number)
            start = previous if dash and previous and previous < chapter else chapter
            yield from ((book, n) for n in range(start, chapter + 1))
            previous = chapter


def build(payload, golden):
    sermons = payload["sermons"]
    in_refs, in_title = collections.defaultdict(set), collections.defaultdict(set)
    for sermon in sermons:
        for ref in sermon.get("scripture_references") or []:
            for key in chapters(ref):
                in_refs[key].add(sermon["sermon_id"])
        for key in chapters(sermon["title"]):
            in_title[key].add(sermon["sermon_id"])
    spoken = {sermon["sermon_id"]: " ".join(chunk["text"] for chunk in sermon["chunks"]) for sermon in sermons}
    used = {sermon_id for case in golden for sermon_id in case.get("expected_sermon_ids") or []}
    cases = []
    for (book, chapter), owners in sorted(in_refs.items()):
        if len(owners | in_title[book, chapter]) != 1 or not in_title[book, chapter] or owners & used:
            continue
        mention = re.compile(rf"{book}\s*{chapter}\s*(?:장|편)")
        if any(mention.search(body) for sid, body in spoken.items() if sid not in owners):
            continue
        korean = f"{book} {chapter}{'편' if book == '시편' else '장'}"
        english = f"{BOOKS[book]} {chapter}"
        slug = english.lower().replace(" ", "-")
        question = {"ko": f"{korean} 말씀으로 하신 설교를 찾아주세요", "en": f"Which sermon is based on {english}?"}
        for language in ("ko", "en"):
            cases.append({"id": f"scripture-{language}-{slug}", "question": question[language],
                          "subqueries": [korean, english], "scripture_refs": [english],
                          "expected_sermon_ids": sorted(owners)})
    text = json.dumps([{key: value for key, value in sermon.items() if key != "embedding"}
                       | {"chunks": [{k: v for k, v in chunk.items() if k != "embedding"}
                                     for chunk in sermon["chunks"]]} for sermon in sermons],
                      ensure_ascii=False).lower()
    skipped = []
    for english, korean, synonyms in NEGATIVES:
        if any(synonym.lower() in text for synonym in synonyms):
            skipped.append(english)
            continue
        slug = english.lower().replace(" ", "-")
        for kind, question in (("keyword", english), ("ko-keyword", korean),
                               ("question", f"What has the pastor said about {english}?"),
                               ("ko-question", f"목사님이 {korean}에 대해 설교하신 적이 있나요?")):
            cases.append({"id": f"negative-{kind}-{slug}", "question": question,
                          "subqueries": [english, korean], "expect_empty": True})
    for case in cases:
        # All cases about one passage or topic share a split, so dev never leaks into test.
        topic = case["id"].split("-", 2)[2] if case["id"].startswith("scripture") else case["subqueries"][0]
        case["split"] = "test" if hashlib.sha256(topic.encode()).digest()[0] % 2 else "dev"
    return cases, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export", required=True)
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args()
    payload, _ = gate.read_json(args.export, "export")
    cases, skipped = build(payload, gate.load_golden(gate.DEFAULT_GOLDEN)[0])
    Path(args.out).write_text(json.dumps(cases, ensure_ascii=False, indent=1) + "\n")
    counts = collections.Counter((case["split"], "negative" if case.get("expect_empty") else "scripture")
                                 for case in cases)
    print(f"Wrote {args.out}: {len(cases)} cases {dict(counts)}")
    print(f"Negative topics skipped because a synonym occurs: {', '.join(skipped) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
