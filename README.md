# StockPulse AI

StockPulse AI is an iPhone app that shows which stocks retail investors are talking about right now. It reads public trader discussion and other public sources, measures sentiment, and shows a short AI-written summary per ticker.

This repository contains the iOS app (SwiftUI) and the backend that powers it (Python / FastAPI).

> StockPulse is an information tool, not investment advice. See the in-app disclaimer and `docs/terms.html`.

## How it works

```
 public sources ──► scan worker ──► Claude summaries ──► backend API ──► iOS app
 (StockTwits, Yahoo trending,   (every 15 min)                     (FastAPI)       (SwiftUI, push alerts)
  web news,
  SEC Form 4 filings)
```

1. A scheduled worker (`backend/scan_worker.py`) collects data from public sources.
2. Tickers are extracted and sentiment is scored. Slow-moving sources (SEC filings, and Google Trends when available) are cached for hours.
3. The Claude API writes a short per-ticker summary from the collected data.
4. The worker posts the result to the backend, which serves it to the app and sends push notifications for tickers on a user's watchlist.

## Data sources

StockPulse originally also read Reddit. Reddit has since closed public API access to new applications and directs all new apps to its Devvit platform, which can't feed an external backend and iPhone app, so Reddit is no longer a source.

| Source | What it provides |
|---|---|
| StockTwits public API | Trending tickers, recent messages per ticker, traders' own Bullish/Bearish tags |
| Yahoo Finance trending list | Rank of each ticker on Yahoo's public trending-tickers list |
| Web news | Recent headlines per ticker: Yahoo Finance search first, Google News as fallback |
| Google Trends (best-effort) | Search interest (cached 6 h); Google often blocks this scraper, so it is optional |
| SEC EDGAR Form 4 | Insider filings (cached 12 h) |
| Yahoo Finance | Prices, volume, market cap |

StockTwits use is read-only and small: one trending request plus up to 30 per-ticker streams every 15 minutes (about 124 requests an hour). For each ticker the app shows up to five messages with their like counts and a link back to the original on StockTwits. Aggregated results are sent to the Anthropic API to generate summaries and are not used to train models. Only the latest scan result is kept.

## Repository layout

| Path | What it is |
|---|---|
| `StockPulse/` | iOS app source (SwiftUI, StoreKit, APNs) |
| `StockPulse.xcodeproj/` | Xcode project |
| `backend/` | FastAPI server, scan worker, scrapers, Claude analysis, push notifications |
| `docs/` | Source for the public landing, support, privacy, and terms pages |
| `codemagic.yaml` | CI build and TestFlight upload |
| `railway.toml` | Backend deployment configuration |

## Running it yourself

### Backend
```bash
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in your own keys
uvicorn main:app --reload
```
See `backend/.env.example` for the variables. You need your own Anthropic API key. The app-facing key (`CLIENT_API_KEY`) and the worker-only key (`INGEST_API_KEY`) are separate on purpose.

### iOS app
```bash
cp Secrets.xcconfig.example Secrets.xcconfig   # then set your own CLIENT_API_KEY
```
Open `StockPulse.xcodeproj` in Xcode. `Secrets.xcconfig` is gitignored and is read into `Info.plist` at build time. You will also need to set the backend URL in `StockPulse/Services/APIService.swift` to your own server and use your own signing team and bundle ID.

## Privacy

The app does not collect names, emails, or financial information. See [`docs/privacy.html`](docs/privacy.html).

## License

The source is published for transparency and review. No license is granted for reuse or redistribution.
