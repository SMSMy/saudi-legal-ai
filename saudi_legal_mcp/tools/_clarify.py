"""
_clarify.py — JSON-backed, quote-bound clarifying-question selector (v0.9.0).

Assembles clarifying questions programmatically from structured
`sub_questions` inside `data/catalog/clarifying_templates.json`, skipping
facts already stated in the scenario with zero fragile `str.replace` calls.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools._query_parser import (
    _ARABIC_WORD_RE,
    ParsedScenario,
    _normalized_token_key,
    _scenario_has_explicit_amount,
    _scenario_mentions_commercial_parties,
)
from saudi_legal_mcp.tools.arabic import normalize_arabic

_ARTICLE_MENTION_RE = re.compile(r"الماد(?:ة|ه)\s*\(?\s*([0-9]+|[٠-٩]+)\s*\)?")
_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_FALLBACK_TEMPLATES_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "catalog" / "clarifying_templates.json"
)


@dataclass(frozen=True)
class ClarifyingSubQuestion:
    text_ar: str
    skip_if_facts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClarifyingTemplate:
    domain: str
    required_article_id: str
    cues: tuple[str, ...]
    prefix_ar: str
    joiner_ar: str
    suffix_ar: str
    sub_questions: tuple[ClarifyingSubQuestion, ...]


def _templates_path() -> Path:
    repo_candidate = get_repo_path() / "catalog" / "clarifying_templates.json"
    return repo_candidate if repo_candidate.is_file() else _FALLBACK_TEMPLATES_PATH


def _render_clarifying_template(
    spec: ClarifyingTemplate,
    *,
    active_facts: frozenset[str],
) -> Optional[str]:
    """Assemble a clarifying question from remaining sub-questions."""
    parts = [
        sq.text_ar
        for sq in spec.sub_questions
        if not (active_facts and (active_facts & set(sq.skip_if_facts)))
    ]
    if not parts:
        return None
    assembled = f"{spec.prefix_ar}{spec.joiner_ar.join(parts)}{spec.suffix_ar}".strip()
    return assembled or None


@lru_cache(maxsize=4)
def _load_templates_bundle(path_str: str) -> tuple[
    str,
    dict[str, str],
    tuple[ClarifyingTemplate, ...],
    tuple[tuple[str, str, tuple[str, ...], str], ...],
]:
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    oos_q = str(data["out_of_scope_question_ar"])
    aliases = {str(k): str(v) for k, v in (data.get("domain_aliases") or {}).items()}
    specs: list[ClarifyingTemplate] = []
    tuple_rows: list[tuple[str, str, tuple[str, ...], str]] = []
    for raw in data.get("templates") or []:
        sub_qs = tuple(
            ClarifyingSubQuestion(
                text_ar=str(sq["text_ar"]),
                skip_if_facts=tuple(str(f) for f in (sq.get("skip_if_facts") or ())),
            )
            for sq in (raw.get("sub_questions") or [])
        )
        spec = ClarifyingTemplate(
            domain=str(raw["domain"]),
            required_article_id=str(raw["required_article_id"]),
            cues=tuple(str(c) for c in (raw.get("cues") or ())),
            prefix_ar=str(raw.get("prefix_ar") or ""),
            joiner_ar=str(raw.get("joiner_ar") or " "),
            suffix_ar=str(raw.get("suffix_ar") or ""),
            sub_questions=sub_qs,
        )
        specs.append(spec)
        default_text = _render_clarifying_template(spec, active_facts=frozenset()) or ""
        tuple_rows.append((spec.domain, spec.required_article_id, spec.cues, default_text))
    return oos_q, aliases, tuple(specs), tuple(tuple_rows)


(
    _OUT_OF_SCOPE_CLARIFYING_QUESTION,
    _CLARIFYING_DOMAIN_ALIASES,
    _CLARIFYING_TEMPLATE_SPECS,
    _CLARIFYING_TEMPLATES,
) = _load_templates_bundle(str(_templates_path()))


def _scenario_matches_cues(scenario: str, cues: tuple[str, ...]) -> bool:
    """Return True when at least one normalized cue matches the scenario."""
    norm_scenario = normalize_arabic((scenario or "").lower())
    if not norm_scenario:
        return False
    token_keys = {_normalized_token_key(tok) for tok in _ARABIC_WORD_RE.findall(norm_scenario)}
    token_keys.discard("")
    for cue in cues:
        cue_key = _normalized_token_key(cue)
        if not cue_key:
            continue
        if cue_key in token_keys or (len(cue_key) >= 4 and any(t.startswith(cue_key) for t in token_keys)):
            return True
    return False


def _clarifying_cues_match(
    required_article_id: str,
    scenario: str,
    norm_scenario: str,
    token_keys: set[str] | frozenset[str],
    cues: tuple[str, ...],
) -> bool:
    """Compound intent-cue matching for clarifying templates."""
    _ = norm_scenario
    if required_article_id == "commercial-courts/art-16":
        if token_keys & {"اختصاص", "اختصاصات", "تختص", "مختصه"}:
            return True
        if {"شخصيه", "عامه"} <= token_keys:
            return True
        return (
            "شروط" in token_keys
            and "تجاريه" in token_keys
            and bool(token_keys & {"قضايا", "قضيه", "دعاوي", "دعوي"})
        )
    if required_article_id == "commercial-courts-exec-reg/art-6":
        if token_keys & {"نصاب", "احتساب"}:
            return True
        if "صحيفه" in token_keys and bool(token_keys & {"دعوي", "دعاوي", "قضيه"}):
            return True
        return "مطالبه" in token_keys and bool(token_keys & {"قيمه", "اصليه"})
    return _scenario_matches_cues(scenario, cues)


def _question_mentions_only_quoted_articles(
    question: str,
    quote_ids: set[str],
    required_article_id: str,
) -> bool:
    """Every «المادة N» mention must bind to a quoted article in the same instrument."""
    required_prefix = required_article_id.rsplit("/art-", 1)[0] if "/art-" in required_article_id else ""
    for match in _ARTICLE_MENTION_RE.finditer(question):
        num = match.group(1).translate(_ARABIC_INDIC_DIGITS)
        if required_prefix:
            if f"{required_prefix}/art-{num}" not in quote_ids:
                return False
        elif not any(qid.endswith(f"/art-{num}") or qid == f"art-{num}" for qid in quote_ids):
            return False
    return True


def _select_clarifying_questions(
    domain: str,
    scenario: str,
    quotes: list[dict],
    *,
    is_multi_question: bool = False,
    quote_scores: Optional[dict[str, float]] = None,
    parsed: Optional[ParsedScenario] = None,
) -> list[str]:
    """Select bounded, fact-aware procedural clarifying questions."""
    if not quotes:
        return []
    canonical_domain = _CLARIFYING_DOMAIN_ALIASES.get(domain, domain)
    quote_ids = {str(q.get("id") or "") for q in quotes if q.get("id")}
    if parsed is not None:
        norm_scenario = parsed.norm_scenario
        token_keys: set[str] | frozenset[str] = parsed.token_keys
        has_amount = parsed.has_explicit_amount
        has_parties = parsed.has_commercial_parties
    else:
        norm_scenario = normalize_arabic((scenario or "").lower())
        tk = {_normalized_token_key(tok) for tok in _ARABIC_WORD_RE.findall(norm_scenario)}
        tk.discard("")
        token_keys = tk
        has_amount = _scenario_has_explicit_amount(norm_scenario)
        has_parties = _scenario_mentions_commercial_parties(scenario)

    facts: set[str] = set()
    if has_amount:
        facts.add("has_amount")
    if has_parties:
        facts.add("has_parties")
    active_facts = frozenset(facts)

    ordered_quotes = list(quotes)
    if quote_scores:
        ordered_quotes.sort(key=lambda q: -float(quote_scores.get(str(q.get("id") or ""), 0.0)))
        top_score = max((float(quote_scores.get(str(q.get("id") or ""), 0.0)) for q in quotes), default=0.0)
        if is_multi_question:
            eligible_ids = set(quote_ids)
        elif top_score > 0:
            eligible_ids = {
                qid for qid in quote_ids if float(quote_scores.get(qid, 0.0)) >= top_score * 0.75
            }
        else:
            eligible_ids = {str(ordered_quotes[0].get("id") or "")}
    else:
        eligible_ids = set(quote_ids)

    max_questions = 2 if is_multi_question else 1
    selected: list[str] = []
    emitted_articles: set[str] = set()
    for qobj in ordered_quotes:
        if len(selected) >= max_questions:
            break
        qid = str(qobj.get("id") or "")
        if not qid or qid not in quote_ids or qid not in eligible_ids or qid in emitted_articles:
            continue
        for spec in _CLARIFYING_TEMPLATE_SPECS:
            if spec.domain != canonical_domain or spec.required_article_id != qid:
                continue
            if not _clarifying_cues_match(spec.required_article_id, scenario, norm_scenario, token_keys, spec.cues):
                continue
            rendered = _render_clarifying_template(spec, active_facts=active_facts)
            if not rendered or not _question_mentions_only_quoted_articles(rendered, quote_ids, qid):
                continue
            if rendered not in selected:
                selected.append(rendered)
                emitted_articles.add(qid)
                break
    return selected
