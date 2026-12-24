"""GI-08 article-evidence admission for the existing GDELT DOC 2.0 layer.

Pure and bounded: no network, no event/impact/location inference, no writer.
The legacy map reads layer status=="ok" as fresh; partial/error coverage must
therefore use status=="error", retaining only admitted article references.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import ipaddress
import re
import unicodedata
from urllib.parse import unquote_plus, urlsplit, urlunsplit

SOURCE_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
TOPICS = ("hormuz", "chips")  # Existing approved query labels; not event locations.
MAX_RECORDS = 25
WINDOW_HOURS = 12
_TRACK = frozenset(("fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid"))
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_ABSOLUTE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z\Z")
_SEEN = re.compile(r"\d{8}T\d{6}Z\Z")
_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _stamp(value):
    if type(value) is not str or not _ABSOLUTE.fullmatch(value):
        raise ValueError("absolute-clock-required")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _seen(value):
    if type(value) is not str or not _SEEN.fullmatch(value):
        raise ValueError("invalid-seendate")
    return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _text(value, limit):
    if type(value) is not str or len(value) > limit or any(
        unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in value
    ):
        raise ValueError("invalid-text")
    out = " ".join(unicodedata.normalize("NFKC", value).split())
    if not out or len(out) > limit or "<" in out or ">" in out:
        raise ValueError("invalid-text")
    return out


def _domain(value):
    if type(value) is not str or not value or len(value) > 253 or value != value.strip():
        raise ValueError("invalid-domain")
    try:
        host = value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("invalid-domain") from None
    if not _HOST.fullmatch(host):
        raise ValueError("invalid-domain")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host[4:] if host.startswith("www.") else host
    raise ValueError("ip-address-not-publisher")


def _article_url(value, publisher):
    if type(value) is not str or not value or len(value) > 2048 or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value
    ) or "\\" in value or _PERCENT.search(value):
        raise ValueError("invalid-url")
    try:
        u = urlsplit(value)
        if u.scheme not in ("https", "http") or not u.hostname or u.username is not None or u.password is not None:
            raise ValueError("invalid-url")
        if u.port is not None and u.port != (443 if u.scheme == "https" else 80):
            raise ValueError("unexpected-port")
        host = _domain(u.hostname)
        reported = _domain(publisher)
        # Allow publisher domain or a genuine subdomain, not an arbitrary
        # unrelated host with a GDELT-reported publisher label.
        if host != reported and not host.endswith("." + reported):
            raise ValueError("publisher-host-mismatch")
        rawhost = u.hostname.encode("idna").decode("ascii").lower()
        # Strip only recognizable tracking arguments; do not sort, decode,
        # or discard semantic URL parameters. Never follow redirects.
        q = []
        for part in u.query.split("&") if u.query else ():
            key = unquote_plus(part.split("=", 1)[0]).lower()
            if key.startswith("utm_") or key in _TRACK:
                continue
            q.append(part)
        canonical = urlunsplit((u.scheme, rawhost, u.path or "/", "&".join(q), ""))
        return canonical, host, reported
    except (UnicodeError, ValueError):
        raise ValueError("invalid-url-or-publisher") from None


def _admit(row, topic, received):
    if type(row) is not dict:
        raise ValueError("invalid-row")
    seen = _seen(row.get("seendate"))
    if not received - timedelta(hours=WINDOW_HOURS) <= seen <= received:
        raise ValueError("seendate-outside-query-window")
    title = _text(row.get("title"), 400)
    url, domain, reported = _article_url(row.get("url"), row.get("domain"))
    country = row.get("sourcecountry")
    if country is not None and country != "":
        try:
            country = _text(country, 100)
        except ValueError:
            country = None
    else:
        country = None
    return {"q": topic, "url": url, "domain": domain, "reported_domain": reported,
            "title": title, "source_country": country, "seen_at": _iso(seen),
            "received_at": _iso(received)}


def _headline_key(title):
    # Exact, substantial headline match only; never use fuzzy similarity or
    # outlet counts as evidence that independent reporting corroborates a fact.
    key = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
    if len(key) < 28 or len(key.split()) < 5:
        return None
    return key


def admit_gdelt(responses, failures, fetched_at):
    """Build the existing map GDELT layer with truthful per-topic coverage.

    responses: {topic: {"payload": decoded DOC article-list JSON,
                         "received_at": absolute UTC ISO string}}.
    failures: {topic: safe transport code string}. Existing fixed query labels
    only. Both valid samples are necessary for layer status ok, which is only
    transport/sample freshness, not comprehensive event coverage.
    """
    end = _stamp(fetched_at)
    if type(responses) is not dict or type(failures) is not dict:
        raise ValueError("invalid-query-results")
    if (set(responses) | set(failures)) - set(TOPICS) or set(responses) & set(failures):
        raise ValueError("invalid-query-results")
    status = {}
    by_url = defaultdict(list)
    invalid = 0
    for topic in TOPICS:
        if topic not in responses:
            raw = failures.get(topic, "missing-result")
            code = raw if type(raw) is str and re.fullmatch(r"(?:http-[1-5]\d\d|transport-error|missing-result)", raw) else "transport-error"
            status[topic] = {"status": "error", "returned": None, "admitted": 0,
                             "error": code, "limit_reached": None}
            continue
        response = responses[topic]
        try:
            receipt = _stamp(response["received_at"])
            if receipt > end:
                raise ValueError("future-receipt")
            payload = response["payload"]
            if type(payload) is not dict or type(payload.get("articles")) is not list:
                raise ValueError("article-list-missing")
            rows = payload["articles"]
            if len(rows) > MAX_RECORDS:
                raise ValueError("article-list-over-limit")
        except (KeyError, TypeError, ValueError):
            status[topic] = {"status": "error", "returned": None, "admitted": 0,
                             "error": "invalid-response", "limit_reached": None}
            continue
        issues = defaultdict(int)
        good = 0
        for row in rows:
            try:
                observation = _admit(row, topic, receipt)
                by_url[observation["url"]].append(observation)
                good += 1
            except ValueError as exc:
                issues[str(exc)] += 1
                invalid += 1
        status[topic] = {"status": "ok" if not issues else "error",
                         "returned": len(rows), "admitted": good,
                         "received_at": _iso(receipt), "limit_reached": len(rows) == MAX_RECORDS}
        if issues:
            status[topic]["issues"] = dict(sorted(issues.items()))

    unique = []
    url_duplicates = 0
    conflicts = 0
    for url, group in sorted(by_url.items()):
        titles = {" ".join(x["title"].casefold().split()) for x in group}
        if len(titles) != 1:
            conflicts += 1
            for topic in {x["q"] for x in group}:
                status[topic]["status"] = "error"
                issues = status[topic].setdefault("issues", {})
                issues["conflicting-headline-same-url"] = issues.get("conflicting-headline-same-url", 0) + 1
                status[topic]["admitted"] -= sum(x["q"] == topic for x in group)
            continue
        chosen = min(group, key=lambda x: (_stamp(x["seen_at"]), _stamp(x["received_at"]), x["q"]))
        topics = sorted({x["q"] for x in group})
        url_duplicates += len(group) - 1
        unique.append({**chosen, "topics": topics})

    clusters = defaultdict(list)
    for observation in unique:
        h = _headline_key(observation["title"])
        clusters[("headline", h) if h else ("single", observation["url"])].append(observation)
    items = []
    duplicate_headlines = 0
    for group in clusters.values():
        ordered = sorted(group, key=lambda x: (_stamp(x["seen_at"]), x["url"], x["q"]))
        first = ordered[0]
        topics = sorted({q for x in ordered for q in x["topics"]})
        duplicate_headlines += len(ordered) - 1
        # Legacy t and country kept only with explicit evidence semantics.
        # Map MUST NOT read either as event chronology or location.
        items.append({"q": first["q"], "topics": topics,
                      "t": first["seen_at"], "t_kind": "gdelt_index_seen",
                      "seen_at": first["seen_at"], "received_at": first["received_at"],
                      "published_at": None, "event_at": None,
                      "domain": first["domain"], "country": first["source_country"],
                      "country_kind": "source_country_not_event_location",
                      "source_country": first["source_country"], "event_region": None,
                      "ll": None, "impact": None, "title": first["title"], "url": first["url"],
                      "evidence_kind": "media_reference_not_verified_event",
                      "independent_source_count": None,
                      "headline_group": "exact_match_possible_reprint" if len(ordered) > 1 else "single_reference",
                      "article_references": [{k: x[k] for k in ("url", "domain", "reported_domain", "source_country", "seen_at", "received_at", "topics")} for x in ordered]})
    items.sort(key=lambda x: (_stamp(x["seen_at"]), x["url"]), reverse=True)
    all_ok = all(status[t]["status"] == "ok" for t in TOPICS) and not conflicts
    any_valid_response = any(s.get("returned") is not None for s in status.values())
    note = ("Выборка статей GDELT за 12 ч (до 25 на тему); время индекса, не события. "
            "Ссылки/совпадающие заголовки не доказывают независимое подтверждение.")
    if not all_ok:
        note += " Неполное покрытие: " + ", ".join(k for k in TOPICS if status[k]["status"] != "ok")
    return {"status": "ok" if all_ok else "error", "fetched_at": _iso(end),
            **({} if all_ok else {"error_at": _iso(end)}),
            "source": "GDELT DOC 2.0", "source_url": SOURCE_URL,
            "cadence_min": 240, "cls": "per", "note": note,
            "coverage_status": "bounded_sample" if all_ok else ("partial" if any_valid_response else "unavailable"),
            "coverage_exhaustive": False, "query_status": status,
            "evidence_kind": "media_references_only", "event_count": None,
            "independent_source_count": None, "unique_article_urls": len(unique),
            "possible_headline_reprints": duplicate_headlines,
            "duplicate_url_observations": url_duplicates,
            "invalid_observations": invalid, "conflicting_urls": conflicts,
            "items": items}
