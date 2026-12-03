"""
news_rss_scraper.py
Fetch recent financial news headlines for stock tickers from the web.

Primary: Yahoo Finance's public search endpoint (direct finance.yahoo.com links).
(yfinance's own Ticker.news call fails with "Yahoo! Finance is currently down" from
some IPs even while this endpoint works, so we call the endpoint directly.)
Fallback: Google News RSS.

Yahoo throttles bursts of requests, so this module:
  * spaces requests out,
  * retries a throttled ticker with exponential backoff,
  * gives up after consecutive failures and stays away from Yahoo for COOLDOWN
    (so a throttled run ends quickly instead of hammering Yahoo),
  * falls back to Google News RSS (public, no key) while Yahoo is unavailable,
  * keeps a small on-disk cache: tickers fetched within FRESH_TTL are not
    requested again, and if Yahoo is down we serve older headlines (up to
    STALE_TTL) rather than none.
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

YAHOO_SEARCH_URL = "https://query1.finance.yahoo.com/v1/finance/search"
MAX_ITEMS_PER_TICKER = 5
REQUEST_SPACING = 0.4            # seconds between ticker requests
RETRY_DELAYS = (3, 10)           # backoff before each retry of a throttled ticker
MAX_CONSECUTIVE_FAILURES = 2     # tickers that fail all retries in a row -> stop this run
COOLDOWN = 30 * 60               # after giving up, don't ask Yahoo again for this long
FRESH_TTL = 30 * 60              # reuse cached news this long without refetching
STALE_TTL = 24 * 3600            # fall back to cached news this old if Yahoo is down

# Quote pages / options chains that Google News indexes alongside real articles.
_JUNK_TITLE = re.compile(
    r"Historical Prices|Stock Price & Data|Options Chain|[A-Z]{1,5}\d{6}[CP]\d{8}",
    re.IGNORECASE,
)

_CACHE_FILE = Path(__file__).parent / ".news_cache.json"


# ── cache ─────────────────────────────────────────────────────────────────────
def _load_cache() -> dict:
    try:
        if _CACHE_FILE.exists():
            return json.loads(_CACHE_FILE.read_text())
    except Exception as e:
        logger.warning("Could not load news cache: %s", e)
    return {}


def _save_cache(cache: dict) -> None:
    try:
        _CACHE_FILE.write_text(json.dumps(cache))
    except Exception as e:
        logger.warning("Could not save news cache: %s", e)


def _age(entry: dict) -> float:
    try:
        return time.time() - float(entry["fetched_at"])
    except Exception:
        return float("inf")


# ── fetching ──────────────────────────────────────────────────────────────────
def _parse_articles(raw_news: list) -> list[dict]:
    items = []
    for article in raw_news[:MAX_ITEMS_PER_TICKER]:
        # yfinance 1.x wraps everything under article["content"]
        content = article.get("content") or article  # fall back to flat for older builds

        headline = (content.get("title") or "").strip()
        if not headline:
            continue

        # pubDate is already ISO 8601 in 1.x; older builds used providerPublishTime (Unix)
        pub_date = content.get("pubDate") or content.get("displayTime") or ""
        if not pub_date:
            pub_ts = article.get("providerPublishTime") or 0
            if pub_ts:
                pub_date = datetime.fromtimestamp(pub_ts, tz=timezone.utc).isoformat()

        provider = content.get("provider") or {}
        source = provider.get("displayName") or article.get("publisher") or "Yahoo Finance"

        click_url = content.get("clickThroughUrl") or content.get("canonicalUrl") or {}
        url = click_url.get("url") or article.get("link") or article.get("url", "")

        items.append(
            {
                "headline": headline,
                "source": source,
                "url": url,
                "publishedAt": pub_date,
            }
        )
    return items


def _fetch_with_backoff(client, ticker: str) -> list[dict] | None:
    """Returns articles ([] if the ticker simply has none), or None if Yahoo kept failing."""
    last_err: Exception | None = None
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            resp = client.get(
                YAHOO_SEARCH_URL,
                params={"q": ticker, "newsCount": MAX_ITEMS_PER_TICKER, "quotesCount": 0},
            )
            resp.raise_for_status()
            return _parse_articles(resp.json().get("news") or [])
        except Exception as e:
            last_err = e
            if attempt < len(RETRY_DELAYS):
                delay = RETRY_DELAYS[attempt]
                logger.info("News for %s throttled (%s) — retrying in %ds", ticker, e, delay)
                time.sleep(delay)
    logger.warning("News fetch failed for %s after retries: %s", ticker, last_err)
    return None


def _fetch_google_news(ticker: str) -> list[dict] | None:
    """Fallback: Google News RSS search for the ticker. None on failure."""
    try:
        import feedparser
        import httpx
        resp = httpx.get(
            "https://news.google.com/rss/search",
            params={"q": f"{ticker} stock when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
            timeout=10.0,
            follow_redirects=True,
        )
        resp.raise_for_status()
        feed = feedparser.parse(resp.text)
    except Exception as e:
        logger.warning("Google News fallback failed for %s: %s", ticker, e)
        return None

    items = []
    for entry in feed.entries[:MAX_ITEMS_PER_TICKER * 3]:
        if len(items) >= MAX_ITEMS_PER_TICKER:
            break
        title = (entry.get("title") or "").strip()
        source = ((entry.get("source") or {}).get("title") or "Google News").strip()
        # Google appends " - Publisher" to titles; strip it since we show the source separately.
        title = re.sub(r"\s+-\s+" + re.escape(source) + r"$", "", title)
        if not title or _JUNK_TITLE.search(title):
            continue
        published = ""
        if entry.get("published_parsed"):
            published = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc).isoformat()
        items.append({
            "headline": title,
            "source": source,
            "url": entry.get("link", ""),
            "publishedAt": published,
        })
    return items


def fetch_news_for_tickers(tickers: list[str]) -> dict[str, list[dict]]:
    """
    Returns {TICKER: [news_items]} where each item is:
      {headline: str, source: str, url: str, publishedAt: str (ISO 8601)}
    Falls back to cached (then empty) lists when Yahoo is unavailable.
    """
    import httpx
    client = httpx.Client(
        headers={"User-Agent": "Mozilla/5.0 (compatible; StockPulse)"},
        timeout=10.0,
        follow_redirects=True,
    )

    cache = _load_cache()
    results: dict[str, list[dict]] = {}
    fetched = from_cache = stale = fallback = 0
    consecutive_failures = 0
    # Yahoo recently failed hard — don't ask again until the cooldown ends.
    gave_up = time.time() < float(cache.get("_cooldown_until", 0))
    if gave_up:
        logger.info("News: Yahoo in cooldown — using Google News fallback / cache")

    for ticker in tickers:
        entry = cache.get(ticker, {})

        # Fresh enough — no request needed.
        if entry and _age(entry) < FRESH_TTL:
            results[ticker] = entry.get("items", [])
            from_cache += 1
            continue

        if not gave_up:
            items = _fetch_with_backoff(client, ticker)
            if items is not None:
                consecutive_failures = 0
                results[ticker] = items
                cache[ticker] = {"fetched_at": time.time(), "items": items}
                fetched += 1
                time.sleep(REQUEST_SPACING)
                continue
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                gave_up = True
                cache["_cooldown_until"] = time.time() + COOLDOWN
                logger.warning(
                    "News: %d tickers in a row failed — skipping Yahoo for %d min",
                    consecutive_failures, COOLDOWN // 60,
                )

        # Yahoo unavailable: try Google News, then older cached headlines.
        gnews = _fetch_google_news(ticker)
        if gnews:
            results[ticker] = gnews
            cache[ticker] = {"fetched_at": time.time(), "items": gnews}
            fallback += 1
            time.sleep(REQUEST_SPACING)
        elif entry and _age(entry) < STALE_TTL:
            results[ticker] = entry.get("items", [])
            stale += 1
        else:
            results[ticker] = []

    client.close()

    # Drop cache entries nobody asked about for a day, so the file stays small.
    cooldown = cache.get("_cooldown_until", 0)
    cache = {t: e for t, e in cache.items() if t != "_cooldown_until" and _age(e) < STALE_TTL}
    if cooldown > time.time():
        cache["_cooldown_until"] = cooldown
    _save_cache(cache)

    total = sum(len(v) for v in results.values())
    logger.info(
        "News: %d articles across %d tickers (yahoo %d, cached %d, google-news %d, stale-cache %d%s)",
        total, len(tickers), fetched, from_cache, fallback, stale, ", Yahoo throttled" if gave_up else "",
    )
    return results
