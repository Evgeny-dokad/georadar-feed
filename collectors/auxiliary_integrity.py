"""Optional DATA-16 consistency proof for auxiliary market objects.

No source acquisition, publication, or quote/FX/quarantine digest changes.
This is an unkeyed checksum, not authentication or source validation.
"""
import hashlib
import json
import math
import re

if __package__:
    from .fx_contract import instant
else:
    from fx_contract import instant

DIGEST_KEY = "aux_digest"
HEX = re.compile(r"[0-9a-f]{64}\Z")
KEY = re.compile(r"[\x20-\x7e]{1,150}\Z")
BAD_KEYS = frozenset(("__proto__", "constructor", "prototype"))


def _check(value, depth=0):
    if depth > 20:
        raise ValueError("auxiliary depth")
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not KEY.fullmatch(k) or k in BAD_KEYS:
                raise ValueError("auxiliary key")
            _check(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check(v, depth + 1)
    elif type(value) is int:
        if abs(value) > (2**53 - 1):
            raise ValueError("auxiliary integer")
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError("auxiliary number")
    elif value is not None and type(value) not in (str, bool):
        raise ValueError("auxiliary JSON value")


def auxiliary_material(latest):
    release = latest.get("release")
    generated = latest.get("generated_at")
    instant(generated)
    release_id = release.get("id") if isinstance(release, dict) else None
    if (not isinstance(release_id, str) or not release_id.startswith(generated+"-")
            or len(release_id) > 170 or len(release_id) <= len(generated)+1):
        raise ValueError("auxiliary release identity")
    for key in ("indices", "etfs"):
        if not isinstance(latest.get(key), dict):
            raise ValueError("auxiliary object missing")
    material = {"v": 1, "release_id": release_id, "generated_at": generated,
                "indices": latest["indices"], "etfs": latest["etfs"]}
    _check(material)
    data = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")
    if len(data) > 1024 * 1024:
        raise ValueError("auxiliary size")
    return data


def auxiliary_digest(latest):
    return hashlib.sha256(auxiliary_material(latest)).hexdigest()


def validate_aux_status(status):
    if DIGEST_KEY not in status:
        return False
    value = status[DIGEST_KEY]
    if (not isinstance(value, str) or not HEX.fullmatch(value) or
            status.get("collect_ok") is not True or status.get("publish_ok") is not True or
            status.get("status") not in ("ok", "degraded")):
        raise ValueError("auxiliary status proof")
    return True


def validate_aux_pair(latest, status):
    """False is legacy/unproved; invalid or partial proof raises, never admits."""
    release = latest.get("release")
    has_release = isinstance(release, dict) and DIGEST_KEY in release
    has_status = validate_aux_status(status)
    if not has_release and not has_status:
        return False
    if (not has_release or not has_status or latest.get("v") != 2 or status.get("v") != 1 or
            latest.get("generated_at") != status.get("generated_at") or
            latest.get("status") != status.get("status") or
            latest.get("n_quotes") != status.get("n_quotes") or
            release[DIGEST_KEY] != status[DIGEST_KEY] or
            auxiliary_digest(latest) != status[DIGEST_KEY]):
        raise ValueError("auxiliary release/status mismatch")
    return True
