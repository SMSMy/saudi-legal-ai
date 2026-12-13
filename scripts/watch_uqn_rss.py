#!/usr/bin/env python3
"""
watch_uqn_rss.py — Quarantine-only daily monitor for Umm Al-Qura RSS (/rssFeed/21).

Implements D-030 (master-plan.md §7.4 + external review #5):
  - Fetches or parses an offline fixture of https://uqn.gov.sa/rssFeed/21.
  - Extracts <item> title, link, pubDate, and numeric decision ID from
    `/decisions-and-regulations/<id>` (or legacy `details?p=<id>`).
  - Tracks `highest_seen_id` and `seen_ids` in a local state JSON file.
  - Detects sequence gaps when `min(feed_ids) > prev_highest_seen_id + 1`
    (the 50-item rolling RSS window may miss bursts >50 items between checks).
  - Writes newly discovered items ONLY to a quarantine directory — NEVER
    modifies `saudi_legal_mcp/data/corpus/` and NEVER publishes.
  - Fails closed on malformed XML or network errors without erasing prior state.

Usage:
    python scripts/watch_uqn_rss.py --input tests/fixtures/uqn_rss_sample.xml --state tmp/state.json --quarantine-dir tmp/quarantine
    python scripts/watch_uqn_rss.py --state evals/.uqn-rss-state.json --quarantine-dir evals/quarantine/uqn-rss
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DEFAULT_FEED_URL = "https://uqn.gov.sa/rssFeed/21"
ALLOWED_HOSTS = frozenset({"uqn.gov.sa", "www.uqn.gov.sa"})
MAX_FEED_BYTES = 2_000_000
REQUEST_TIMEOUT = 20

_DECISION_ID_RE = re.compile(
    r"(?:/decisions-and-regulations/(\d+)|[?&]p=(\d+))",
    re.IGNORECASE,
)


def extract_decision_id(link: str) -> Optional[int]:
    """Extract numeric UQN decision/gazette ID from an official item link."""
    match = _DECISION_ID_RE.search(link or "")
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    return int(raw) if raw and raw.isdigit() else None


def fetch_rss(url: str = DEFAULT_FEED_URL, *, timeout: int = REQUEST_TIMEOUT) -> bytes:
    """Fetch official UQN RSS feed over HTTPS with strict host/size guards."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"HTTPS required; refusing scheme {parsed.scheme!r}")
    host = parsed.netloc.lower().split(":", 1)[0]
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"Refusing non-allowlisted RSS host: {host}")

    request = Request(
        url,
        headers={
            "User-Agent": "SaudiLegalAI-UqnRssWatch/1.0 (+https://github.com/SMSMy/saudi-legal-ai)",
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - allowlist checked
        final_parsed = urlparse(response.geturl())
        final_host = final_parsed.netloc.lower().split(":", 1)[0]
        if final_parsed.scheme != "https" or final_host not in ALLOWED_HOSTS:
            raise ValueError(f"Redirected outside allowlist: {response.geturl()}")
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("RSS feed exceeds safety byte limit")
    return data


def parse_rss_items(xml_bytes: bytes) -> list[dict]:
    """Parse RSS XML bytes into normalized decision records.

    Fails closed (raises ValueError) if XML is malformed or has no <channel>.
    """
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed RSS XML: {exc}") from exc

    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS XML missing <channel> element — fail closed.")

    items: list[dict] = []
    seen_links: set[str] = set()
    for node in channel.findall("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        pub_date = (node.findtext("pubDate") or "").strip() or None
        guid = (node.findtext("guid") or "").strip() or None
        if not link or link in seen_links:
            continue
        seen_links.add(link)
        decision_id = extract_decision_id(link)
        items.append({
            "decision_id": decision_id,
            "title": title,
            "link": link,
            "pub_date": pub_date,
            "guid": guid,
        })
    return items


def load_state(state_path: Path) -> dict:
    """Load persisted quarantine monitor state; return clean initial state if absent."""
    if not state_path.exists():
        return {
            "schema_version": "1.0",
            "feed_url": DEFAULT_FEED_URL,
            "highest_seen_id": None,
            "seen_ids": [],
            "last_successful_check_at": None,
            "last_feed_sha256": None,
        }
    return json.loads(state_path.read_text(encoding="utf-8"))


def evaluate_feed(
    items: list[dict],
    prior_state: dict,
    *,
    feed_sha256: str,
    checked_at: Optional[str] = None,
) -> tuple[dict, dict]:
    """Compare parsed RSS items against prior state and detect new items & gaps.

    Returns (report, next_state). Does not perform disk or network I/O.
    """
    now = checked_at or datetime.now(timezone.utc).isoformat()
    prev_highest: Optional[int] = prior_state.get("highest_seen_id")
    prev_seen_set: set[int] = {
        int(x) for x in prior_state.get("seen_ids", []) if isinstance(x, int)
    }

    numeric_ids = [
        item["decision_id"] for item in items if isinstance(item.get("decision_id"), int)
    ]
    new_items: list[dict] = []
    unparsed_link_items: list[dict] = []
    for item in items:
        did = item.get("decision_id")
        if did is None:
            unparsed_link_items.append(item)
            continue
        if did not in prev_seen_set and (prev_highest is None or did > prev_highest):
            new_items.append(item)

    # Gap detection (D-030 / review #5): if we previously observed ID N and
    # the oldest/lowest ID visible in the current rolling 50-item feed is > N+1,
    # items between N+1 and min_feed_id-1 may have rolled off unseen.
    sequence_gap_detected = False
    gap_span: Optional[dict] = None
    if prev_highest is not None and numeric_ids:
        min_feed_id = min(numeric_ids)
        if min_feed_id > prev_highest + 1:
            sequence_gap_detected = True
            gap_span = {
                "after_id": prev_highest,
                "before_id": min_feed_id,
                "missing_count_estimate": min_feed_id - prev_highest - 1,
            }

    all_seen = sorted(prev_seen_set | set(numeric_ids))
    # Keep bounded tail of seen IDs while preserving highest_seen_id monotonically.
    bounded_seen = all_seen[-500:]
    next_highest = max(
        [x for x in [prev_highest, *(numeric_ids)] if x is not None],
        default=None,
    )

    next_state = {
        "schema_version": "1.0",
        "feed_url": prior_state.get("feed_url", DEFAULT_FEED_URL),
        "highest_seen_id": next_highest,
        "seen_ids": bounded_seen,
        "last_successful_check_at": now,
        "last_feed_sha256": feed_sha256,
    }
    report = {
        "schema_version": "1.0",
        "checked_at": now,
        "feed_sha256": feed_sha256,
        "total_items": len(items),
        "numeric_id_count": len(numeric_ids),
        "previous_highest_seen_id": prev_highest,
        "highest_seen_id": next_highest,
        "new_items_count": len(new_items),
        "new_items": new_items,
        "unparsed_link_items_count": len(unparsed_link_items),
        "unparsed_link_items": unparsed_link_items,
        "sequence_gap_detected": sequence_gap_detected,
        "gap_span": gap_span,
        "quarantine_only": True,
    }
    return report, next_state


def run_monitor(
    *,
    state_path: Path,
    quarantine_dir: Path,
    input_xml: Optional[Path] = None,
    feed_url: str = DEFAULT_FEED_URL,
    write_state: bool = True,
) -> dict:
    """Execute one quarantine-only monitor cycle.

    On network or XML error, prior state on disk is NEVER modified or erased.
    """
    prior_state = load_state(state_path)
    if input_xml is not None:
        xml_bytes = input_xml.read_bytes()
    else:
        xml_bytes = fetch_rss(feed_url)

    feed_sha = hashlib.sha256(xml_bytes).hexdigest()
    items = parse_rss_items(xml_bytes)
    report, next_state = evaluate_feed(items, prior_state, feed_sha256=feed_sha)

    quarantine_dir.mkdir(parents=True, exist_ok=True)
    if (
        report["new_items"]
        or report["sequence_gap_detected"]
        or report["unparsed_link_items"]
    ):
        stamp = report["checked_at"].replace(":", "-").replace("+", "_")
        q_path = quarantine_dir / f"uqn-rss-{stamp}.json"
        q_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        report["quarantine_file"] = str(q_path)
    else:
        report["quarantine_file"] = None

    if write_state:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps(next_state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Quarantine-only RSS monitor for Umm Al-Qura (/rssFeed/21)."
    )
    parser.add_argument("--input", type=Path, help="Offline RSS XML fixture path.")
    parser.add_argument("--url", default=DEFAULT_FEED_URL, help="Official UQN RSS URL.")
    parser.add_argument(
        "--state",
        type=Path,
        required=True,
        help="Path to monitor state JSON file.",
    )
    parser.add_argument(
        "--quarantine-dir",
        type=Path,
        required=True,
        help="Directory where newly discovered items are quarantined (never corpus/).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not update the state file on disk.",
    )
    args = parser.parse_args()

    try:
        report = run_monitor(
            state_path=args.state,
            quarantine_dir=args.quarantine_dir,
            input_xml=args.input,
            feed_url=args.url,
            write_state=not args.dry_run,
        )
    except (ValueError, URLError, OSError) as exc:
        print(f"[watch_uqn_rss] ERROR (prior state preserved): {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
