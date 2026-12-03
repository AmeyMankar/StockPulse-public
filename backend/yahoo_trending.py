"""
yahoo_trending.py
-----------------
Rank on Yahoo Finance's public "trending tickers" list (US).

One request per scan. Returns {SYMBOL: rank}, where rank 1 is the most
trending. Crypto pairs (BTC-USD) and other non-stock symbols are dropped.
Never raises: on any failure it returns {} so the scan carries on without it.
"""

import logging
import re
import time

import httpx

logger = logging.getLogger(__name__)

TRENDING_URL = "https://query1.finance.yahoo.com/v1/finance/trending/US"
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StockPulse)"}
_TICKER_OK = re.compile(r"^[A-Z]{1,5}$")
_RETRY_DELAY = 3


def fetch_yahoo_trending(count: int = 25) -> dict[str, int]:
    for attempt in range(2):
        try:
            resp = httpx.get(
                TRENDING_URL,
                params={"count": count},
                headers=_HEADERS,
                timeout=10.0,
                follow_redirects=True,
            )
            resp.raise_for_status()
            quotes = resp.json()["finance"]["result"][0]["quotes"]
            ranks: dict[str, int] = {}
            for q in quotes:
                sym = (q.get("symbol") or "").upper()
                if _TICKER_OK.match(sym) and sym not in ranks:
                    ranks[sym] = len(ranks) + 1
            logger.info("Yahoo Trending: %d symbols", len(ranks))
            return ranks
        except Exception as e:
            if attempt == 0:
                logger.info("Yahoo Trending fetch failed (%s) — retrying once", e)
                time.sleep(_RETRY_DELAY)
            else:
                logger.warning("Yahoo Trending unavailable: %s", e)
    return {}
