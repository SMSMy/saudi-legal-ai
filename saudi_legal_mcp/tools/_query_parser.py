"""
_query_parser.py — Single-pass scenario parser for legal briefs (v0.9.0).

Handles Arabic clause splitting (interrogative and declarative multi-intent),
fact extraction (explicit monetary amount, commercial parties), unsupported
practice-area screening, and query term profiling.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from saudi_legal_mcp.tools.arabic import (
    STATUTORY_FRAME_ONLY_WORDS,
    UNSUPPORTED_PRACTICE_AREAS,
    find_unsupported_practice_area_terms,
    has_supported_domain_anchor,
    normalize_arabic,
    tokenize_query,
)
from saudi_legal_mcp.tools.fts import (
    _PROCLITIC_CHARS,
    _SAFE_PREFIXES,
    _is_non_substantive_query_term,
)

_ARABIC_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}")
_CLAUSE_SPLIT_WITH_DELIM_RE = re.compile(r"([.؟?!؛\n]+)")
_CLAUSE_TRIM_CHARS = " \t\r\n،,;؛:.-"
_INTERROGATIVE_CLAUSE_MARKERS = frozenset({"هل", "متي", "كيف", "كم", "اين", "لماذا", "اي", "ماذا", "وش"})
_OUT_OF_SCOPE_PRACTICE_AREAS = UNSUPPORTED_PRACTICE_AREAS

_AMOUNT_NUMBER_RE = r"[0-9٠-٩]+(?:[,\u066B\u066C][0-9٠-٩]{3})*(?:\.[0-9٠-٩]+)?"
_CURRENCY_TOKEN = r"(?:[وفبلك]?(?:ال)?(?:ريالات|ريالا|ريال)|ر\s*\.?\s*س|sar)"
_PLURAL_SCALE_TOKEN = r"(?:[وفبلك]?(?:ال)?(?:الاف|ملايين|مليارات))"
_SINGLE_SCALE_TOKEN = r"(?:[وفبلك]?(?:ال)?(?:الفين|الفان|الف|مليونين|مليونان|مليون|مليارين|ملياران|مليار))"
_NUMERAL_WORD_TOKEN = (
    r"[وفبلك]?(?:واحد(?:ه)?|احد(?:ي)?|اثن(?:ان|ين|تان|تين)|"
    r"عشرون|عشرين|ثلاثون|ثلاثين|اربعون|اربعين|خمسون|خمسين|ستون|ستين|سبعون|سبعين|ثمانون|ثمانين|تسعون|تسعين|"
    r"ثلاثمائه|اربعمائه|خمسمائه|ستمائه|سبعمائه|ثمانمائه|تسعمائه|مائه|مئه|مايه|مئتان|مئتين|مائتان|مائتين|مئتي|مائتي|"
    r"ثلاثه|اربعه|خمسه|سته|سبعه|ثمانيه|تسعه|عشره|ثلاث|اربع|خمس|ست|سبع|ثمان|تسع|عشر|"
    r"الفين|الفان|الف|مليونين|مليونان|مليون|مليارين|ملياران|مليار)"
)
_AMOUNT_RE = re.compile(
    rf"(?<![\u0621-\u064A0-9٠-٩])(?:"
    rf"{_AMOUNT_NUMBER_RE}\s*(?:{_CURRENCY_TOKEN}|{_PLURAL_SCALE_TOKEN}|{_SINGLE_SCALE_TOKEN})"
    rf"|{_SINGLE_SCALE_TOKEN}\s*{_CURRENCY_TOKEN}"
    rf"|{_NUMERAL_WORD_TOKEN}(?:\s+{_NUMERAL_WORD_TOKEN}){{0,2}}\s*{_PLURAL_SCALE_TOKEN}\s*{_CURRENCY_TOKEN}"
    rf"|{_NUMERAL_WORD_TOKEN}(?:\s+{_NUMERAL_WORD_TOKEN}){{0,2}}\s*{_CURRENCY_TOKEN}"
    rf"|{_CURRENCY_TOKEN}\s*{_AMOUNT_NUMBER_RE}"
    rf")(?![\u0621-\u064A0-9٠-٩])"
)

_CONSUMER_MARKERS = frozenset({"مستهلك", "مستهلكه", "مستهلكون", "مستهلكين", "زبون", "زبونه", "زبائن", "فرد", "افراد"})
_QUESTION_CLAUSE_TOKENS = frozenset({"هل", "وش", "ماذا", "كيف", "كم", "متي", "اين", "لماذا", "اي"})
_QUESTION_PROCLITICS = ("و", "ف")
_MA_DETERMINERS = frozenset({
    "هو", "هي", "هما", "هم", "هن", "هذا", "هذه", "هذان", "هاتان",
    "ذلك", "تلك", "الذي", "التي", "الذين", "اللاتي", "اي", "متي", "كيف", "لماذا", "اين",
})
_MA_QUESTION_NOUN_CUES = frozenset({
    "حكم", "نصاب", "قيمه", "شروط", "مده", "عقوبه", "اجراء", "اجراءات", "حق", "حقوق", "تعويض",
    "راتب", "اجر", "مكافاه", "سن", "حد", "جزاء", "التزام", "التزامات", "تعريف", "موعد", "طريقه",
    "اثر", "فرق", "اختصاص", "اختصاصات", "قضيه", "دعوي", "مطالبه", "مبلغ",
})
_NEGATIVE_MA_FOLLOWERS = frozenset({
    "زال", "زالت", "يزال", "تزال", "اعرف", "اعلم", "نعرف", "نعلم", "دفع", "دفعت", "دفعنا", "دفعوا",
    "سدد", "سددت", "حصل", "حصلت", "حصلنا", "تم", "تتم", "يتم", "يوجد", "توجد", "في", "من",
    "عندي", "عندنا", "عندك", "عنده", "عندها", "لدي", "لدينا", "يمكن", "يستطيع", "نستطيع", "استطيع",
    "اقدر", "نقدر", "بقي", "بقيت", "كفى", "زاد", "نقص", "يشمل", "شمل", "يذكر", "ذكر",
    "يثبت", "ثبت", "ينطبق", "تنطبق", "يعد", "تعد", "يعتبر", "تعتبر",
})
_INDIRECT_QUESTION_LEADERS = frozenset({"اعرف", "اعلم", "ادري", "نعرف", "نعلم", "تعرف", "تعلم", "يعرف", "يعلم", "يدري"})
_QUESTION_REQUEST_LEADERS = frozenset({"اريد", "اود", "اطلب", "ارجو", "يرجي", "احتاج", "استفسار", "معرفه", "توضيح", "اشرح", "اذكر"})
_DECLARATIVE_SPLIT_STARTERS = frozenset({
    "شروط", "ضوابط", "اختصاص", "اختصاصات", "اعتبار", "اعتبارها", "معرفه", "مطالبه", "مطالبات",
    "اتعاب", "مصاريف", "تعويض", "تقاضي", "طلب", "طلبات",
})
_DECLARATIVE_INTENT_AXES: tuple[frozenset[str], ...] = (
    frozenset({"اعتبار", "اعتبارها", "اختصاص", "اختصاصات", "تختص", "مختصه", "نوعيه", "تعريف", "مفهوم", "اركان", "موانع"}),
    frozenset({"اتعاب", "مصاريف", "تقاضي", "تعويض", "محاماه", "محامي", "مطالبه", "مطالبات", "طلب", "طلبات"}),
    frozenset({"مكافاه", "اجر", "راتب", "رواتب", "انهاء", "فصل", "استقاله", "انذار", "اخطار", "احتساب", "استحقاق", "تضمين"}),
    frozenset({"بيانات", "تسرب", "تسريب", "اختراق", "افصاح", "اتلاف", "حفظ"}),
    frozenset({"تقادم", "سماع", "نصاب", "فسخ", "بطلان", "جزاء", "جزاءات", "عقوبه", "غرامه"}),
)
_DECLARATIVE_SCOPE_PREFIX_CUES = frozenset({"شروط", "ضوابط"})
_DECLARATIVE_SCOPE_QUALIFIERS = frozenset({"تجاريه", "تجاري", "قضيه", "دعوي"})


def _normalized_token_key(term: str) -> str:
    """Normalize an Arabic query term and strip safe/proclitic prefixes."""
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return ""
    for pref in _SAFE_PREFIXES:
        if norm.startswith(pref) and len(norm) > len(pref) + 1:
            norm = norm[len(pref):]
            break
    if len(norm) >= 4 and norm[0] in _PROCLITIC_CHARS:
        stem = norm[1:]
        for pref in _SAFE_PREFIXES:
            if stem.startswith(pref) and len(stem) > len(pref) + 1:
                stem = stem[len(pref):]
                break
        norm = stem
    return norm


def _scenario_has_explicit_amount(norm_scenario: str) -> bool:
    """True when the scenario states an explicit monetary amount."""
    return bool(_AMOUNT_RE.search(normalize_arabic((norm_scenario or "").lower())))


def _classify_commercial_party(key: str) -> tuple[str, bool]:
    """Return `(kind, is_dual_or_plural_pair)` for a normalized party noun."""
    if key == "شركه" or key.startswith("شركت") or key in {"شركات", "شركاتين"}:
        return "company", key.endswith(("ين", "ان")) or key == "شركاتين"
    if key == "مؤسسه" or key.startswith("مؤسست") or key in {"مؤسسات", "مؤسساتين"}:
        return "institution", key.endswith(("ين", "ان")) or key == "مؤسساتين"
    if key == "تاجر" or key.startswith("تاجر") or key == "تجار":
        return "merchant", key != "تاجر" and (key.endswith(("ين", "ان")) or key == "تجارتين")
    if key in {"منشاه", "منشات", "منشاتين", "منشاتان"}:
        return "business", key in {"منشاتين", "منشاتان"}
    return "", False


def _scenario_mentions_commercial_parties(scenario: str) -> bool:
    """True when commercial parties are explicitly named on both sides."""
    norm = normalize_arabic((scenario or "").lower())
    keys = [_normalized_token_key(tok) for tok in _ARABIC_WORD_RE.findall(norm)]
    key_set = {k for k in keys if k}
    if key_set & _CONSUMER_MARKERS or ("شخص" in key_set and bool(key_set & {"طبيعي", "طبيعيه"})):
        return False
    counts: dict[str, int] = {}
    for key in keys:
        if not key:
            continue
        kind, dual = _classify_commercial_party(key)
        if not kind:
            continue
        if dual:
            return True
        counts[kind] = counts.get(kind, 0) + 1
    return len(counts) >= 2 or sum(counts.values()) >= 2


def _strip_question_proclitic(token: str) -> str:
    return token[1:] if len(token) >= 3 and token[0] in _QUESTION_PROCLITICS else token


def _is_interrogative_ma(tokens: list[str], next_idx: int) -> bool:
    """Disambiguate interrogative «ما» from negative or relative «ما»."""
    if next_idx >= len(tokens):
        return False
    nxt = tokens[next_idx]
    if nxt in _NEGATIVE_MA_FOLLOWERS:
        return False
    return nxt in _MA_DETERMINERS or (len(nxt) > 2 and nxt.startswith("ال")) or nxt in _MA_QUESTION_NOUN_CUES


def _count_question_markers(text: str) -> int:
    """Count interrogative markers including attached و/ف forms."""
    tokens = _ARABIC_WORD_RE.findall(normalize_arabic((text or "").lower()))
    count = 0
    for idx, tok in enumerate(tokens):
        base = _strip_question_proclitic(tok)
        if base == "ما":
            count += 1 if _is_interrogative_ma(tokens, idx + 1) else 0
        elif base in _QUESTION_CLAUSE_TOKENS:
            count += 1
    return count


def _has_any_token_in(text: str, vocab: frozenset[str]) -> bool:
    tokens = _ARABIC_WORD_RE.findall(normalize_arabic((text or "").lower()))
    return any(tok in vocab or _strip_question_proclitic(tok) in vocab for tok in tokens)


def _has_indirect_question_leader(text: str) -> bool:
    return _has_any_token_in(text, _INDIRECT_QUESTION_LEADERS)


def _has_question_request_clause(text: str) -> bool:
    return _has_any_token_in(text, _QUESTION_REQUEST_LEADERS)


def _has_direct_question_marker(text: str) -> bool:
    """True when `text` carries a direct (non-embedded) interrogative marker."""
    tokens = _ARABIC_WORD_RE.findall(normalize_arabic((text or "").lower()))
    for idx, tok in enumerate(tokens):
        base = _strip_question_proclitic(tok)
        if base == "ما":
            if _is_interrogative_ma(tokens, idx + 1):
                return True
        elif base in _QUESTION_CLAUSE_TOKENS:
            if base == "هل" and idx > 0 and tokens[idx - 1] in _INDIRECT_QUESTION_LEADERS:
                continue
            return True
    return False


def _is_question_like_clause(clause: str) -> bool:
    return _count_question_markers(clause) > 0 or (
        _has_question_request_clause(clause) and not _has_indirect_question_leader(clause)
    )


def _is_multi_question_scenario(clauses: list[str], scenario: str = "") -> bool:
    text = scenario if scenario else " ".join(clauses or [])
    return _count_question_markers(text) >= 2 or (
        len(clauses) >= 2 and sum(1 for c in clauses if _is_question_like_clause(c)) >= 2
    )


def _clause_token_keys(clause: str) -> set[str]:
    keys = {_normalized_token_key(t) for t in _ARABIC_WORD_RE.findall(normalize_arabic((clause or "").lower()))}
    keys.discard("")
    return keys


def _declarative_clause_axes(clause: str) -> list[int]:
    keys = _clause_token_keys(clause)
    if not keys:
        return []
    axes = [idx for idx, cues in enumerate(_DECLARATIVE_INTENT_AXES) if keys & cues]
    if 0 not in axes and (keys & _DECLARATIVE_SCOPE_PREFIX_CUES) and (keys & _DECLARATIVE_SCOPE_QUALIFIERS):
        axes.insert(0, 0)
    return axes


def _is_declarative_intent_clause(clause: str) -> bool:
    return bool(clause and clause.strip()) and not _is_question_like_clause(clause) and not _has_indirect_question_leader(clause) and bool(_declarative_clause_axes(clause))


def _clause_is_multi_axis(clause: str) -> bool:
    return bool(clause) and not _has_indirect_question_leader(clause) and len(_declarative_clause_axes(clause)) >= 2


def _scenario_has_multi_axis_clauses(scenario: str, clauses: list[str]) -> bool:
    candidates = list(clauses) or ([scenario] if _is_declarative_intent_clause(scenario) else [])
    return any(_clause_is_multi_axis(c) for c in candidates)


def _can_split_after_prefix(prefix: str) -> bool:
    return True if _has_direct_question_marker(prefix) else (False if _has_indirect_question_leader(prefix) else _has_question_request_clause(prefix))


def _interrogative_split_breaks(segment: str) -> list[tuple[int, int]]:
    tokens = list(_ARABIC_WORD_RE.finditer(segment))
    if not tokens:
        return []
    norm_tokens = [normalize_arabic(tok.group(0).lower()) for tok in tokens]
    breaks: list[tuple[int, int]] = []
    for idx, match in enumerate(tokens):
        token = norm_tokens[idx]
        gap = segment[tokens[idx - 1].end() if idx > 0 else 0: match.start()]
        if not _can_split_after_prefix(segment[: match.start()]):
            continue
        is_attached = len(token) >= 3 and token[0] in ("و", "ف")
        base = token[1:] if is_attached else token
        is_marker = base in _INTERROGATIVE_CLAUSE_MARKERS or (base == "ما" and _is_interrogative_ma(norm_tokens, idx + 1))
        if not is_marker or (not is_attached and not any(sep in gap for sep in ("،", ",", ":"))):
            continue
        end_prev, start_next = match.start(), match.start() + (1 if is_attached else 0)
        if end_prev > 0 and (not breaks or start_next > breaks[-1][1]):
            breaks.append((end_prev, start_next))
    return breaks


def _declarative_split_breaks(segment: str) -> list[tuple[int, int]]:
    tokens = list(_ARABIC_WORD_RE.finditer(segment))
    if len(tokens) < 4:
        return []
    breaks: list[tuple[int, int]] = []
    for idx, match in enumerate(tokens):
        if idx == 0:
            continue
        raw_tok = match.group(0)
        token = normalize_arabic(raw_tok.lower())
        if _normalized_token_key(raw_tok) not in _DECLARATIVE_SPLIT_STARTERS:
            continue
        gap = segment[tokens[idx - 1].end(): match.start()]
        attached = len(token) >= 3 and token[0] in ("و", "ف")
        if not (attached or any(sep in gap for sep in ("،", ",", ":", "—", "–"))):
            continue
        prefix = segment[: match.start()]
        if _has_indirect_question_leader(prefix) or _declarative_clause_axes(prefix) or len(_ARABIC_WORD_RE.findall(prefix)) < 3:
            continue
        end_prev, start_next = match.start(), match.start() + (1 if attached else 0)
        if end_prev > 0 and (not breaks or start_next > breaks[-1][1]):
            breaks.append((end_prev, start_next))
    return breaks


def _split_segment_at_interrogatives(segment: str) -> list[str]:
    breaks = _interrogative_split_breaks(segment)
    decl_breaks = _declarative_split_breaks(segment)
    if decl_breaks:
        merged: list[tuple[int, int]] = []
        for b in sorted(set(breaks) | set(decl_breaks)):
            if not merged or b[0] >= merged[-1][1]:
                merged.append(b)
        breaks = merged
    if not breaks:
        return [segment]
    out: list[str] = []
    prev = 0
    for end_prev, start_next in breaks:
        chunk = segment[prev:end_prev].strip(_CLAUSE_TRIM_CHARS)
        if chunk:
            out.append(chunk)
        prev = start_next
    tail = segment[prev:].strip(_CLAUSE_TRIM_CHARS)
    if tail:
        out.append(tail)
    return out


def _extract_scenario_clauses(scenario: str, max_clauses: int = 4) -> list[str]:
    """Split a multi-sentence or multi-question scenario into focused sub-clauses."""
    full = (scenario or "").strip()
    if not full:
        return []
    parts = _CLAUSE_SPLIT_WITH_DELIM_RE.split(full)
    segments: list[tuple[str, str]] = []
    for i in range(0, len(parts), 2):
        delim = parts[i + 1] if i + 1 < len(parts) else ""
        subparts = _split_segment_at_interrogatives(parts[i])
        for j, sub in enumerate(subparts):
            segments.append((sub, delim if j == len(subparts) - 1 else ""))
    clauses: list[str] = []
    seen: set[str] = {full}
    for raw_part, delim in segments:
        part = raw_part.strip()
        if not part or part in seen:
            continue
        is_q = ("؟" in delim) or ("?" in delim) or _is_question_like_clause(part)
        tok_count = len(tokenize_query(part))
        if tok_count >= 4 or (is_q and tok_count >= 3):
            seen.add(part)
            clauses.append(part)
            if len(clauses) >= max_clauses:
                break
    return clauses


def _is_out_of_scope_practice_query(scenario: str) -> bool:
    """True when dominated by an unsupported practice area without domain anchor."""
    terms = tokenize_query(scenario)
    return bool(terms and find_unsupported_practice_area_terms(terms) and not has_supported_domain_anchor(terms))


def _required_substantive_hits_for_query(query: str) -> int:
    terms = tokenize_query(query)
    if not terms:
        return 999
    n_sub = sum(1 for t in terms if not _is_non_substantive_query_term(t))
    return 999 if n_sub <= 0 else min(2, n_sub)


def _query_term_profile(query: str) -> tuple[int, int]:
    """Return `(n_substantive_terms, n_statutory_frame_terms)` for a query."""
    n_sub = n_frame = 0
    for t in tokenize_query(query):
        if _is_non_substantive_query_term(t):
            n_frame += 1 if _normalized_token_key(t) in STATUTORY_FRAME_ONLY_WORDS else 0
        else:
            n_sub += 1
    return n_sub, n_frame


_BM25_CROSS_SOURCE_CAP = 32.0


def _cross_source_score(article: dict) -> float:
    bm25 = min(float(article.get("_bm25_score", 0.0)), _BM25_CROSS_SOURCE_CAP)
    raw_cov = float(article.get("_term_coverage", 0.0))
    idf_cov = float(article.get("_idf_coverage", raw_cov))
    return bm25 * (0.50 + raw_cov + idf_cov) + float(article.get("_substantive_hits", 0.0) or 0.0) + 0.5 * float(article.get("_base_score", 0.0) or 0.0)


def _passes_cross_source_floor(
    article: dict, *, min_substantive: int = 2, n_substantive_query: int = 0, n_frame_query: int = 0,
) -> bool:
    """Cross-source relevance floor requiring substantive hits, vocab, and BM25/coverage."""
    subs_raw = article.get("_substantive_hits")
    bm25, tcov = float(article.get("_bm25_score", 0.0)), float(article.get("_term_coverage", 0.0))
    iv_raw = article.get("_in_vocab_frac")
    if subs_raw is not None:
        subs = int(subs_raw)
        if subs < min_substantive or (n_frame_query >= 2 and n_substantive_query > 0 and (subs / float(n_substantive_query)) < 0.75):
            return False
        if iv_raw is not None and n_substantive_query >= 4 and float(iv_raw) < 0.50 and subs < 4:
            return False
        if n_substantive_query >= 6 and subs < 4 and ((subs / float(n_substantive_query)) < 0.40 or tcov < 0.40):
            return False
    return bm25 >= 4.0 or (tcov >= 0.40 and bm25 >= 2.0)


@dataclass(frozen=True)
class ParsedScenario:
    """Pre-parsed scenario facts and clause decomposition computed once per brief."""

    scenario: str
    norm_scenario: str
    token_keys: frozenset[str]
    clauses: tuple[str, ...]
    winning_clauses: tuple[str, ...]
    is_multi_question: bool
    has_explicit_amount: bool
    has_commercial_parties: bool
    is_oos_practice: bool


def parse_scenario(scenario: str) -> ParsedScenario:
    """Parse a brief scenario once into normalized facts, clauses, and flags."""
    norm = normalize_arabic((scenario or "").lower())
    token_keys = frozenset(k for k in (_normalized_token_key(t) for t in _ARABIC_WORD_RE.findall(norm)) if k)
    clauses = _extract_scenario_clauses(scenario)
    winning = clauses if clauses else ([scenario] if _is_declarative_intent_clause(scenario) else [])
    is_multi = _is_multi_question_scenario(clauses, scenario=scenario) or _scenario_has_multi_axis_clauses(scenario, clauses)
    return ParsedScenario(
        scenario=scenario, norm_scenario=norm, token_keys=token_keys, clauses=tuple(clauses),
        winning_clauses=tuple(winning), is_multi_question=is_multi,
        has_explicit_amount=_scenario_has_explicit_amount(norm),
        has_commercial_parties=_scenario_mentions_commercial_parties(scenario),
        is_oos_practice=_is_out_of_scope_practice_query(scenario),
    )
