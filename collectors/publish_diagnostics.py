"""Allowlisted publication diagnostics; never serialize exception text or feed records."""
import json
from pathlib import Path

REASONS = {
    "invalid publication timestamp": "invalid_timestamp",
    "invalid feed file": "invalid_file",
    "nonfinite JSON": "invalid_json",
    "feed must be an object": "invalid_json",
    "invalid quote release": "invalid_quotes",
    "invalid quote quarantine": "invalid_quotes",
    "market calendar coverage not verified": "market_calendar_unverified",
    "quote release session conflicts with collection start": "calendar_session_mismatch",
    "incomplete quote release": "incomplete_quotes",
    "invalid quote release digest": "digest_mismatch",
    "invalid quote value": "invalid_quote_value",
    "quote release would regress an observed source day": "source_day_regression",
    "invalid status": "invalid_status",
    "invalid history dates": "invalid_history",
    "invalid history date": "invalid_history",
    "invalid history series": "invalid_history",
    "history writes paused pending aligned source dates": "history_paused",
    "quote/status generation mismatch": "quote_status_mismatch",
    "quote release loses substantial previous coverage": "coverage_loss",
    "conflicting quote payload at same time": "quote_conflict",
    "success status without matching quote payload": "quote_status_mismatch",
    "history cannot publish without complete quote release": "history_without_quotes",
    "conflicting map payload at same time": "map_conflict",
    "conflicting status payload at same time": "status_conflict",
    "unsafe existing file": "unsafe_file",
    "snapshot directory must be empty": "snapshot_not_empty",
}
CATEGORIES = frozenset(REASONS.values()) | {"other_validation", "invalid_input", "git_or_io_retries_exhausted", "diagnostic_unavailable"}
COUNTS = frozenset({"known_day_regressions", "unknown_day_regressions"})
FILENAME = "failure_diagnostic.json"


def normalized(category, counts=None):
    category = category if isinstance(category, str) and category in CATEGORIES else "diagnostic_unavailable"
    out = {"category": category}
    if category == "source_day_regression" and isinstance(counts, dict):
        out.update({k: v for k, v in counts.items() if k in COUNTS and type(v) is int and 0 <= v <= 1_000_000})
    return out


def write_failure(folder, data):
    if folder is None:
        return
    try:
        folder = Path(folder)
        if not folder.is_dir() or folder.is_symlink():
            return
        # Dedicated caller-owned fresh snapshot directory. Never overwrite an
        # existing file or follow a symlink; this is diagnostic only.
        with (folder / FILENAME).open("x", encoding="utf8") as f:
            json.dump(data, f, separators=(",", ":"))
    except OSError:
        pass


def read_failure(folder):
    try:
        folder = Path(folder)
        p = folder / FILENAME
        if folder.is_symlink() or p.is_symlink() or not p.is_file() or p.stat().st_size > 1024:
            return normalized("diagnostic_unavailable")
        obj = json.loads(p.read_text(encoding="utf8"))
        if isinstance(obj, dict):
            return normalized(obj.get("category"), obj)
    except (OSError, ValueError, TypeError):
        pass
    return normalized("diagnostic_unavailable")
