"""Report-only check that every source an answer cites was actually retrieved.

It does not judge whether each claim is supported: an English answer written from Korean
transcripts shares almost no words with them, so sentence overlap would reject correct answers.
Pure functions; no AWS or model calls.
"""

import re
import unicodedata

import scripture

# A bracketed span; "[text](url)" is a markdown link, not a citation.
CITATION_RE = re.compile(r"\[([^\[\]\n]+)\](?!\()")
# Characters allowed between a title, date and ordinal inside one citation, e.g. "[Title — 2026-01-04]".
SEPARATORS = " \t—–-,;:|·/()"
QUOTES = "\"'“”‘’「」『』"
# Opening sentences of the answers that are not generated from sources (query_service no-results,
# crisis-redirect and answer-unavailable messages); test_citation_check.py keeps them in step.
SKIPPED_PREFIXES = (
    "I could not find a sermon in the archive that clearly addresses that topic.",
    "해당 주제를 분명하게 다루는 설교를 아카이브에서 찾지 못했습니다.",
    "It sounds like you may be going through something difficult.",
    "지금 많이 어려운 시간을 지나고 계실 수 있습니다.",
    "Relevant sermons were found, but answer generation is temporarily unavailable.",
    "설교 검색은 완료되었지만 답변 생성 서비스가 일시적으로 응답하지 않습니다.",
)


def normalize(text):
    # NFKC folds full-width and compatibility characters; casefold and single spaces absorb
    # case and spacing differences; quotes are dropped because the model may quote titles.
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"[\"'“”‘’「」『』]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def resolves(citation, sermons):
    for number, sermon in enumerate(sermons, 1):
        rest = citation
        # Remove longest pieces first so a date inside a title cannot break the title match.
        for piece in sorted(filter(None, [normalize(sermon.get("title")), normalize(sermon.get("date"))]),
                            key=len, reverse=True):
            rest = rest.replace(piece, " ")
        # Ordinals name the numbered SERMON blocks in the prompt, so they resolve only within the count.
        ordinal = rf"(?:sermon|설교)\s*{number}(?!\d)"
        rest = re.sub(ordinal, " ", rest)
        # Matched pieces may be combined; anything left beyond separators is an unknown source.
        if rest != citation and not rest.strip(SEPARATORS):
            return True
        # Models shorten long titles; a piece of this sermon's title, with at most its own date and ordinal, is this sermon.
        date = normalize(sermon.get("date"))
        core = loose(re.sub(ordinal, " ", citation.replace(date, " ") if date else citation))
        if len(core) >= 4 and core in loose(sermon.get("title")):
            return True
    return False


def loose(text):
    # Dash and bar variants differ between a title and its citation, so separator runs compare as one space.
    return re.sub(rf"[{re.escape(SEPARATORS)}]+", " ", normalize(text)).strip()


def reference_only(span):
    # A bracketed Bible reference such as [1 Kings 14] points at scripture, not at a source sermon,
    # even with a short note such as [전도서 3:11 의도] or [John 3:16 NIV]. A year means a dated sermon citation.
    rest = re.sub(r"[\s\d:;,.\-~–—절장편]", "", scripture.REFERENCE_RE.sub(" ", span))
    return bool(scripture.references(span)) and len(rest) <= 3 and not re.search(r"\d{4}", span)


def squash(text):
    return re.sub(r"[\s.,!?·…]", "", normalize(text))


def quoted(span, sermons):
    # Models also bracket quotes and editorial insertions such as [He]; neither names a source.
    needle = squash(span)
    if len(needle) <= 3 and not re.search(r"\d", needle):
        return True
    return len(needle) >= 4 and any(needle in squash(chunk.get("text"))
                                    for sermon in sermons for chunk in sermon.get("matched_chunks") or [])


def hangul(char):
    return "가" <= char <= "힣"


def repair_citations(answer, sermons):
    """Fix a one-syllable slip in a copied Korean title (e.g. 저녁 -> 저녕), only toward a retrieved sermon's title.

    The check stays the authority: a repaired span that still names an unretrieved sermon or date fails it.
    """
    def fix(match):
        span = match.group(1)
        if resolves(normalize(span), sermons):
            return match.group(0)
        for sermon in sermons:
            title, date = str(sermon.get("title") or ""), str(sermon.get("date") or "")
            core = (span.replace(date, " ") if date else span).strip(SEPARATORS)
            if len(core) < 6 or core not in span:
                continue
            for start in range(len(title) - len(core) + 1):
                window = title[start:start + len(core)]
                # Quote marks differ freely between title and citation; exactly one Hangul syllable may differ.
                diffs = [(a, b) for a, b in zip(core, window) if a != b and not (a in QUOTES and b in QUOTES)]
                if len(diffs) == 1 and hangul(diffs[0][0]) and hangul(diffs[0][1]):
                    return match.group(0).replace(core, window)
        return match.group(0)
    return CITATION_RE.sub(fix, str(answer or ""))


def check_citations(answer, sermons):
    """Return status pass/fail/skipped, the citations found, the unresolved ones, and a reason."""
    answer = str(answer or "").strip()
    if answer.startswith(SKIPPED_PREFIXES):
        return {"status": "skipped", "citations": [], "unresolved": [], "reason": "not a generated answer"}
    if not sermons:
        return {"status": "skipped", "citations": [], "unresolved": [], "reason": "no retrieved sermons"}
    spans = dict.fromkeys(span.strip() for span in CITATION_RE.findall(answer))
    # The truncation marker belongs to the prompt context; the model sometimes echoes it.
    citations = [span for span in spans if normalize(span) and not normalize(span).startswith("context truncated")
                 and not reference_only(span) and not quoted(span, sermons)]
    unresolved = [span for span in citations if not resolves(normalize(span), sermons)]
    if unresolved:
        status, reason = "fail", f"{len(unresolved)} citation(s) do not match a retrieved sermon"
    elif not citations:
        status, reason = "fail", "answer cites no retrieved sermon"
    else:
        status, reason = "pass", f"{len(citations)} citation(s) match retrieved sermons"
    return {"status": status, "citations": citations, "unresolved": unresolved, "reason": reason}


def withheld_answer(language):
    if language == "ko":
        return "답변의 인용을 검색된 설교와 확인할 수 없어 답변을 보류했습니다. 아래 설교와 발췌문을 직접 확인해 주세요."
    return ("The answer was withheld because its citations could not be matched to the retrieved sermons. "
            "Review the sermons and excerpts below.")
