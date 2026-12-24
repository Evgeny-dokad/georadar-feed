"""GEORADAR map feed: free public sources for the Global Intelligence map.

Writes feed/map.json with layers quakes, gdacs, eonet, gdelt. Each layer has
status ok|error, fetched_at, source, source_url and items. No personal data.
"""
import json
import os
import time
from datetime import datetime, timezone

import requests

if __package__:
    from .gdelt_contract import admit_gdelt
else:
    from gdelt_contract import admit_gdelt

NOW = datetime.now(timezone.utc)
H = {"User-Agent": "georadar-map-feed/1.0 (private research dashboard)"}


def iso_ms(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def get(url, **kw):
    r = requests.get(url, headers=H, timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def layer(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "error_at": now(), "note": f"{type(e).__name__}: {str(e)[:160]}"}


def quakes():
    items, gen = {}, None
    for u in ("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson",
              "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.geojson"):
        j = get(u)
        gen = gen or iso_ms(j["metadata"]["generated"])
        for f in j["features"]:
            p, c = f["properties"], f["geometry"]["coordinates"]
            items[f["id"]] = {"id": f["id"], "t": iso_ms(p["time"]), "mag": p.get("mag"),
                              "place": p.get("place"), "ll": [c[0], c[1]], "url": p.get("url")}
    return {"status": "ok", "fetched_at": now(), "generated_at": gen,
            "source": "USGS Earthquake Hazards — M4.5+ за 7 суток и значимые за неделю",
            "source_url": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
            "cadence_min": 240, "cls": "per",
            "items": sorted(items.values(), key=lambda x: x["t"], reverse=True)}


def gdacs():
    j = get("https://www.gdacs.org/gdacsapi/api/Events/geteventlist/latest")
    out = []
    for f in j.get("features", []):
        p, c = f["properties"], f["geometry"]["coordinates"]
        out.append({"id": f"{p.get('eventtype')}{p.get('eventid')}", "type": p.get("eventtype"),
                    "name": (p.get("name") or "")[:120], "alert": p.get("alertlevel"),
                    "from": p.get("fromdate"), "to": p.get("todate"), "ll": [c[0], c[1]]})
    return {"status": "ok", "fetched_at": now(), "source": "GDACS — последние оповещения (ООН/ЕК)",
            "source_url": "https://www.gdacs.org/", "cadence_min": 240, "cls": "per", "items": out}


def eonet():
    j = get("https://eonet.gsfc.nasa.gov/api/v3/events", params={"days": 20})
    out = []
    for e in j.get("events", [])[:200]:
        g = (e.get("geometry") or [])[-1:] or [None]
        g = g[0]
        if not g or g.get("type") != "Point":
            continue
        out.append({"id": e["id"], "title": e.get("title"),
                    "cat": (e.get("categories") or [{}])[0].get("id"),
                    "t": g.get("date"), "ll": g["coordinates"][:2]})
    return {"status": "ok", "fetched_at": now(), "source": "NASA EONET — природные события за 20 дней",
            "source_url": "https://eonet.gsfc.nasa.gov/api/v3/events", "cadence_min": 240,
            "cls": "per", "items": out}


def gdelt():
    qs = {"hormuz": '(hormuz OR houthi OR "red sea")',
          "chips": '("taiwan strait" OR "chip export" OR tariffs)'}
    responses, failures = {}, {}
    for n, (k, q) in enumerate(qs.items()):
        if n:
            time.sleep(8)  # Existing request cadence; no extra calls or retries.
        try:
            payload = get("https://api.gdeltproject.org/api/v2/doc/doc",
                          params={"query": q, "mode": "artlist", "maxrecords": 25,
                                  "format": "json", "timespan": "12h"})
            responses[k] = {"payload": payload, "received_at": now()}
        except Exception as e:  # noqa: BLE001
            code = getattr(getattr(e, "response", None), "status_code", None)
            failures[k] = f"http-{code}" if type(code) is int and 100 <= code <= 599 else "transport-error"
    return admit_gdelt(responses, failures, now())


def main():
    feed = {"v": 1, "generated_at": now(),
            "layers": {"quakes": layer(quakes), "gdacs": layer(gdacs),
                       "eonet": layer(eonet), "gdelt": layer(gdelt)}}
    os.makedirs("feed", exist_ok=True)
    with open("feed/map.json", "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False)
    print({k: (v["status"], len(v.get("items", [])), v.get("note", "")[:80]) for k, v in feed["layers"].items()})


if __name__ == "__main__":
    main()
