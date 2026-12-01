# georadar-feed

Public market-data feed for a private research dashboard (GEORADAR).

- `feed` branch → `latest.json`: delayed public quotes (Yahoo Finance via yfinance, cross-checked with Finnhub), indices, sector ETFs, USD/ILS (Bank of Israel). Updated every 30 min on US trading days.
- `feed` branch → `map.json`: public hazard layers (USGS, GDACS, NASA EONET, GDELT). Updated every 4 h.

Contains only public market and open-data information. No personal data, no positions, no keys (API keys live in GitHub Actions secrets).
Not investment advice.
