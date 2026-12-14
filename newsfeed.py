"""Binance announcement feed -> trade signals (standard library only).

Polls the public CMS endpoint the Binance website itself uses. It is
unofficial and may break; failures degrade to "no news" with a journal
warning, never a crash. Only announcements younger than the max age can
fire, and each one fires once (seen IDs persist on disk).
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

FEED_URL = (
    "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
    "?type=1&pageNo=1&pageSize=20"
)
USER_AGENT = "Mozilla/5.0"

# (keyword substrings, category, side). Order matters: "delist" contains
# "list", so listing stays last. None side = logged, never traded.
RULES: tuple = (
    (("delist", "remov", "suspend"), "delisting", "short"),
    (("hack", "exploit", "breach", "stolen"), "hack", "short"),
    (("lawsuit", "sued", "regulatory", "regulator", " sec ", "investigation"),
     "regulatory", "short"),
    (("partner", "integrat", "collaborat"), "partnership", "long"),
    (("upgrade", "mainnet", "halving", "hard fork"), "upgrade", "long"),
    (("list",), "listing", None),
)

STOP_TICKERS = frozenset({
    "BINANCE", "USDT", "USDC", "FDUSD", "TUSD", "BUSD", "USD", "EUR",
    "FUTURES", "SPOT", "MARGIN", "OPTIONS", "API", "APP", "WEB", "VIP",
    "OTC", "NFT", "EARN", "STAKING", "CARD", "PAY", "BLOG", "SUPPORT",
    "NOTICE", "UPDATE", "UPDATES", "NEW", "LISTING", "DELISTING",
    "TRADING", "MARKET", "NETWORK", "MAINNET", "AIRDROP", "BATTLE",
})

_PAREN = re.compile(r"\(([A-Z0-9]{2,10})\)")
_BARE = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\b")


def classify(title: str, *, trade_listing: bool = False) -> tuple[str | None, str | None]:
    """(category, side) for a headline. (None, None) = ignore.

    Listing headlines never trade unless trade_listing is on (off by
    default: listing effects are excluded by choice).
    """
    text = f" {title.lower()} "
    for keywords, category, side in RULES:
        if any(k in text for k in keywords):
            if category == "listing":
                return ("listing", "long" if trade_listing else None)
            return (category, side)
    return (None, None)


def extract_tickers(title: str) -> list[str]:
    """Probable tickers: (XXX) first, then bare CAPS words, de-duped."""
    found: list[str] = []
    for tok in _PAREN.findall(title) + _BARE.findall(title):
        if tok not in STOP_TICKERS and tok not in found:
            found.append(tok)
    return found


def fetch_latest(timeout: int = 10, urlopen=None) -> list[dict]:
    """Newest announcements as [{id, title, ts}]. Raises RuntimeError."""
    req = urllib.request.Request(
        FEED_URL, headers={"User-Agent": USER_AGENT, "clienttype": "web"})
    opener = urlopen or urllib.request.urlopen
    try:
        with opener(req, timeout=timeout) as res:
            data = json.loads(res.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"announcement feed failed: {exc}") from exc
    payload = data.get("data") or {}
    articles = payload.get("articles") or []
    if not articles:
        # list/query nests per catalog: data.catalogs[].articles[].
        for cat in payload.get("catalogs") or []:
            articles.extend(cat.get("articles") or [])
    out = []
    for a in articles:
        title = (a.get("title") or "").strip()
        if not title:
            continue
        aid = str(a.get("id") or a.get("code") or title)
        try:
            ts = int(a.get("releaseDate") or 0)
        except (TypeError, ValueError):
            ts = 0
        out.append({"id": aid, "title": title, "ts": ts})
    out.sort(key=lambda a: a["ts"], reverse=True)
    return out


class NewsState:
    """Seen announcement IDs, persisted as {id: ts} JSON."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.seen: dict[str, int] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.seen = {str(k): int(v) for k, v in raw.items()}
        except (OSError, ValueError):
            self.seen = {}

    def __contains__(self, aid: str) -> bool:
        return aid in self.seen

    def mark(self, aid: str, ts: int = 0) -> None:
        self.seen[aid] = ts or int(time.time() * 1000)
        self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            cutoff = int(time.time() * 1000) - 7 * 86_400_000
            items = [(k, v) for k, v in self.seen.items() if v >= cutoff]
            items.sort(key=lambda kv: kv[1])
            self.seen = dict(items[-1000:])
            self.path.write_text(json.dumps(self.seen), encoding="utf-8")
        except OSError:
            pass


def fresh(items: list[dict], state: NewsState, max_age_min: float, now_ms: int) -> list[dict]:
    """Unseen items younger than max_age_min."""
    if max_age_min <= 0:
        return []
    window = max_age_min * 60_000
    return [
        it for it in items
        if it["ts"] > 0 and 0 <= now_ms - it["ts"] <= window and it["id"] not in state
    ]


def resolve_symbols(tickers: list[str], universe) -> list[str]:
    """Tickers -> universe symbols matched by base asset.

    Leading digits are stripped for the match, so a PEPE headline finds
    1000PEPE/USDT:USDT (Binance futures denomination).
    """
    want = {t.upper() for t in tickers}
    out = []
    for s in universe:
        base = s.split("/", 1)[0].upper()
        if base in want or base.lstrip("0123456789") in want:
            out.append(s)
    return out
