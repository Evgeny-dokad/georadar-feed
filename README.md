# georadar-feed

Public market-data feed for a private research dashboard (GEORADAR).

- `feed` → `latest.json`: the whole US stock market (~7,000 listed stocks, Nasdaq public screener, delayed — not real-time), indices and sector ETFs (Yahoo Finance), USD/ILS (Bank of Israel). Every 30 min on US trading days.
- `feed` → `market_hist.json`: rolling 30-day daily close/volume for every listed stock (for relative volume).
- `feed` → `map.json`: public hazard layers (USGS, GDACS, NASA EONET, GDELT). Every 4 h.

Only public market and open data. No personal data, no ticker lists, no positions, no keys.
Not investment advice.
