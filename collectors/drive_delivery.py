"""DATA-16: explicitly enabled, overwrite-only delivery of the published feed.

The caller must hold the existing quotes-loop concurrency slot and provide one
snapshot of the successfully published feed branch, never uncommitted output.
Drive is a mirror; GitHub feed remains authoritative. No create/delete/share
operations. No secrets, payloads or file IDs printed.
"""
import argparse
import hashlib
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .fx_contract import validate_fx_release, validate_fx_pair, validate_status_fx
else:
    from fx_contract import validate_fx_release, validate_fx_pair, validate_status_fx

MIN_QUOTES = 3000
MAX_BYTES = 64 * 1024 * 1024
ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
FILES = ("latest.json", "status.json")
DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")


class DeliveryError(Exception):
    pass


def timestamp(value):
    if not isinstance(value, str):
        raise DeliveryError("invalid generated_at")
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise DeliveryError("invalid generated_at") from None
    if stamp.tzinfo is None:
        raise DeliveryError("generated_at must have timezone")
    return stamp.astimezone(timezone.utc)


def parse(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise DeliveryError("invalid JSON file size")
    try:
        obj = json.loads(data, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeDecodeError):
        raise DeliveryError("invalid JSON") from None
    if not isinstance(obj, dict):
        raise DeliveryError("JSON object required")
    return obj


def quote_digest(quotes):
    return hashlib.sha256(json.dumps(quotes, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


@dataclass(frozen=True)
class Document:
    data: bytes
    obj: dict
    stamp: datetime


def validate_document(name, raw, *, min_quotes=MIN_QUOTES):
    obj = parse(raw)
    stamp = timestamp(obj.get("generated_at"))
    if name == "latest.json":
        quotes = obj.get("quotes")
        release = obj.get("release")
        n = obj.get("n_quotes")
        if (obj.get("v") != 2 or not isinstance(quotes, dict) or
                type(n) is not int or n != len(quotes) or n < min_quotes or
                not isinstance(release, dict) or not isinstance(release.get("id"), str) or
                release.get("digest") != quote_digest(quotes)):
            raise DeliveryError("latest.json schema, coverage or digest invalid")
        if "quarantine_digest" in release and (not isinstance(release["quarantine_digest"], str) or
                not DIGEST_PATTERN.fullmatch(release["quarantine_digest"])):
            raise DeliveryError("invalid quarantine release digest")
        try:
            validate_fx_release(obj)
        except (TypeError, ValueError, OverflowError) as e:
            raise DeliveryError("invalid optional FX envelope") from e
    elif name == "status.json":
        if (obj.get("v") != 1 or type(obj.get("collect_ok")) is not bool or
                obj.get("status") not in ("ok", "degraded", "collect-failed", "publish-failed") or
                type(obj.get("n_quotes")) is not int or obj["n_quotes"] < 0 or
                (obj["collect_ok"] and obj.get("publish_ok") is not False and obj["n_quotes"] < min_quotes) or
                (not obj["collect_ok"] and obj["status"] == "ok")):
            raise DeliveryError("status.json schema invalid")
        if "quarantine_digest" in obj and (not obj["collect_ok"] or obj.get("publish_ok") is False or
                not isinstance(obj["quarantine_digest"], str) or
                not DIGEST_PATTERN.fullmatch(obj["quarantine_digest"])):
            raise DeliveryError("invalid quarantine status digest")
        try:
            validate_status_fx(obj)
        except ValueError as e:
            raise DeliveryError("invalid optional FX status digest") from e
    else:
        raise DeliveryError("unsupported file")
    return Document(raw, obj, stamp)


def load_release(path, *, min_quotes=MIN_QUOTES):
    docs = {name: validate_document(name, (Path(path) / name).read_bytes(),
                                    min_quotes=min_quotes) for name in FILES}
    latest, status = (docs[n] for n in FILES)
    if status.obj["collect_ok"] and status.obj.get("publish_ok") is not False:
        if (status.obj["generated_at"] != latest.obj["generated_at"] or
                status.obj["n_quotes"] != latest.obj["n_quotes"] or
                status.obj["status"] != latest.obj.get("status")):
            raise DeliveryError("published release mismatch")
        if latest.obj["release"].get("quarantine_digest") != status.obj.get("quarantine_digest"):
            raise DeliveryError("quarantine release/status mismatch")
        try:
            validate_fx_pair(latest.obj, status.obj)
        except (TypeError, ValueError, OverflowError) as e:
            raise DeliveryError("FX release/status mismatch") from e
    elif status.stamp < latest.stamp:
        raise DeliveryError("failed status older than latest release")
    return docs


def checked_id(value):
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise DeliveryError("invalid or missing existing Drive file ID")
    return value


class DriveClient:
    """Google Drive API adapter; only files.get and files.update are exposed."""
    def __init__(self, service, upload):
        self.service = service
        self.upload = upload

    def metadata(self, file_id):
        return self.service.files().get(
            fileId=file_id, fields="id,name,trashed,mimeType,version,md5Checksum,capabilities(canEdit)"
        ).execute(num_retries=0)

    def read(self, file_id):
        return self.service.files().get_media(fileId=file_id).execute(num_retries=0)

    def overwrite(self, file_id, data, mime):
        self.service.files().update(
            fileId=file_id, media_body=self.upload(io.BytesIO(data), mimetype=mime, resumable=False),
            fields="id,version,md5Checksum"
        ).execute(num_retries=0)


def _md5(data):
    # Drive uses MD5 only as a transfer-integrity checksum; not for authentication.
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def metadata(client, name, file_id):
    info = client.metadata(file_id)
    if (info.get("id") != file_id or info.get("name") != name or
            info.get("trashed") is not False or
            not info.get("capabilities", {}).get("canEdit") or
            info.get("mimeType") not in ("application/json", "text/plain", "application/octet-stream") or
            not info.get("version") or not re.fullmatch("[a-f0-9]{32}", info.get("md5Checksum", ""))):
        raise DeliveryError("Drive target metadata invalid")
    return info


def snapshot(client, name, file_id):
    before = metadata(client, name, file_id)
    raw = client.read(file_id)
    after = metadata(client, name, file_id)
    if before != after or _md5(raw) != after["md5Checksum"]:
        raise DeliveryError("Drive target changed while reading")
    return raw, after


def deliver(client, directory, file_ids, *, min_quotes=MIN_QUOTES):
    """Preflight both existing files; copy latest then status as final marker.

    Drive does not offer a cross-file atomic transaction. Never roll back to
    older data after a partial write; status mismatch signals incomplete
    release and rerun repairs it. Caller must ensure exclusive writer.
    """
    docs = load_release(directory, min_quotes=min_quotes)
    ids = {n: checked_id(file_ids.get(n)) for n in FILES}
    if len(set(ids.values())) != len(FILES):
        raise DeliveryError("Drive file IDs must be distinct")
    # Read both targets before any overwrite, refusing unknown/invalid content.
    remote = {n: snapshot(client, n, ids[n]) for n in FILES}
    for n in FILES:
        existing = validate_document(n, remote[n][0], min_quotes=min_quotes)
        proposed = docs[n]
        if existing.stamp > proposed.stamp:
            raise DeliveryError("refusing older Drive release")
        if existing.stamp == proposed.stamp and existing.obj != proposed.obj:
            raise DeliveryError("same timestamp with different Drive release")
    result = {}
    for n in FILES:
        proposed = docs[n]
        if remote[n][0] == proposed.data:
            result[n] = "unchanged"
            continue
        if metadata(client, n, ids[n]) != remote[n][1]:
            raise DeliveryError("Drive target changed before write")
        if n == "status.json" and snapshot(client, "latest.json", ids["latest.json"])[0] != docs["latest.json"].data:
            raise DeliveryError("Drive latest changed before status write")
        try:
            client.overwrite(ids[n], proposed.data, remote[n][1]["mimeType"])
        except Exception:
            # A transport error might have occurred after write committed. A
            # verified read is safe; never blindly retry ambiguous writes.
            pass
        if snapshot(client, n, ids[n])[0] != proposed.data:
            raise DeliveryError("Drive write not confirmed")
        result[n] = "updated"
    # Recheck both files at end; consumer must compare generated_at and collect_ok.
    for n in FILES:
        if snapshot(client, n, ids[n])[0] != docs[n].data:
            raise DeliveryError("Drive release not confirmed")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot-dir", required=True)
    args = ap.parse_args()
    if os.getenv("DRIVE_DELIVERY_ENABLED") != "true":
        print("Drive delivery disabled")
        return 0
    try:
        ids = {"latest.json": checked_id(os.getenv("DRIVE_LATEST_FILE_ID")),
               "status.json": checked_id(os.getenv("DRIVE_STATUS_FILE_ID"))}
        if ids["latest.json"] == ids["status.json"]:
            raise DeliveryError("Drive file IDs must be distinct")
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseUpload
        info = json.loads(os.environ["GDRIVE_SA_JSON"])
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive"])
        svc = build("drive", "v3", credentials=creds, cache_discovery=False)
        result = deliver(DriveClient(svc, MediaIoBaseUpload), args.snapshot_dir, ids)
        print("Drive delivery verified:", ", ".join(f"{n} {result[n]}" for n in FILES))
        return 0
    except DeliveryError as exc:
        print(f"Drive delivery failed: {exc}")
    except Exception:
        # SDK errors include URLs/identifiers and must not escape into logs.
        print("Drive delivery failed: configuration, local read or API error")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
