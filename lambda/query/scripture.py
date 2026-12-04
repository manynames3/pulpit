"""Parse Bible references in Korean or English and match them at chapter and verse level."""

import re

# Korean name, Korean abbreviation, English name; "|" separates spellings.
BOOKS = [line.split() for line in """
창세기 창 Genesis
출애굽기 출 Exodus
레위기 레 Leviticus
민수기 민 Numbers
신명기 신 Deuteronomy
여호수아 수 Joshua
사사기 삿 Judges
룻기|루트기 룻 Ruth
사무엘상 삼상 1_Samuel
사무엘하 삼하 2_Samuel
열왕기상 왕상 1_Kings
열왕기하 왕하 2_Kings
역대상|역대지상 대상 1_Chronicles
역대하|역대지하 대하 2_Chronicles
에스라 스 Ezra
느헤미야 느 Nehemiah
에스더 에 Esther
욥기 욥 Job
시편 시 Psalm|Psalms
잠언 잠 Proverbs
전도서 전 Ecclesiastes
아가 아 Song_of_Songs|Song_of_Solomon
이사야|이사야서 사 Isaiah
예레미야|예레미야서 렘 Jeremiah
예레미야애가|예레미야_애가 애 Lamentations
에스겔|에스겔서 겔 Ezekiel
다니엘|다니엘서 단 Daniel
호세아 호 Hosea
요엘 욜 Joel
아모스 암 Amos
오바댜 옵 Obadiah
요나|요나서 욘 Jonah
미가 미 Micah
나훔 나 Nahum
하박국 합 Habakkuk
스바냐 습 Zephaniah
학개 학 Haggai
스가랴 슥 Zechariah
말라기 말 Malachi
마태복음 마 Matthew
마가복음 막 Mark
누가복음 눅 Luke
요한복음 요 John
사도행전 행 Acts
로마서 롬 Romans
고린도전서 고전 1_Corinthians
고린도후서 고후 2_Corinthians
갈라디아서 갈 Galatians
에베소서 엡 Ephesians
빌립보서 빌 Philippians
골로새서 골 Colossians
데살로니가전서 살전 1_Thessalonians
데살로니가후서 살후 2_Thessalonians
디모데전서 딤전 1_Timothy
디모데후서 딤후 2_Timothy
디도서 딛 Titus
빌레몬서 몬 Philemon
히브리서 히 Hebrews
야고보서 약 James
베드로전서 벧전 1_Peter
베드로후서 벧후 2_Peter
요한일서|요한1서 요일 1_John
요한이서|요한2서 요이 2_John
요한삼서|요한3서 요삼 3_John
유다서 유 Jude
요한계시록 계 Revelation
""".strip().splitlines()]

FULL, SHORT = {}, {}
for number, (korean, abbreviation, english) in enumerate(BOOKS):
    SHORT[abbreviation] = number
    for name in (korean + "|" + english).split("|"):
        FULL[name.replace("_", " ").lower()] = number


def _names(names):
    return "|".join(sorted(map(re.escape, names), key=len, reverse=True))


# A one-syllable abbreviation needs a chapter marker (장, 편 or :), because 시, 전 and 사 are also ordinary words.
REFERENCE_RE = re.compile(
    rf"(?<![가-힣A-Za-z0-9])(?:(?P<full>{_names(FULL)})\s*(?P<bare>\d+)(?!\d)(?:\s*(?:장|편|:))?"
    rf"|(?P<short>{_names(SHORT)})\s*(?P<marked>\d+)\s*(?:장|편|:))"
    r"|(?:(?P<dash>[-~])\s*)?(?<!\d)(?P<next>\d+)\s*(?:장|편|:)", re.IGNORECASE)
VERSE_RE = re.compile(r"\s*(\d+)(?:\s*절)?(?:\s*[-~]\s*(\d+)(?!\d|\s*(?:장|편|:)))?")


def references(text):
    """Return [(book, chapter, first verse, last verse)]; verses are None when unspecified or in a chapter range."""
    found, book = [], None
    text = str(text or "")
    for match in REFERENCE_RE.finditer(text):
        name = match["full"] or match["short"]
        if name:
            book = FULL.get(name.lower(), SHORT.get(name))
        if book is None:
            continue
        chapter = int(match["bare"] or match["marked"] or match["next"])
        if match["dash"] and found and found[-1][0] == book and found[-1][1] < chapter:
            start = found.pop()[1]
            found.extend((book, number, None, None) for number in range(start, chapter + 1))
            continue
        marked = match.group().rstrip()[-1] in "장편:"
        verse = VERSE_RE.match(text, match.end()) if marked else None
        first = int(verse[1]) if verse else None
        found.append((book, chapter, first, int(verse[2] or verse[1]) if verse else None))
    return found


def match_level(wanted, available):
    """0: no shared chapter, 1: shared chapter, 2: shared chapter with overlapping verses."""
    level = 0
    for book, chapter, first, last in wanted:
        for other_book, other_chapter, other_first, other_last in available:
            if (book, chapter) == (other_book, other_chapter):
                overlap = first and other_first and first <= other_last and other_first <= last
                level = max(level, 2 if overlap else 1)
    return level
