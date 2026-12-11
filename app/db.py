"""Storage behind one small interface.

MemoryStore: tests and local dev without Supabase (data lost on restart).
SupabaseStore: the real thing; schema in supabase/schema.sql.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

from app.config import get_settings


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store(Protocol):
    def save_image(self, bill_id: str, data: bytes, mime_type: str) -> str: ...
    def insert_bill(self, row: dict) -> str: ...
    def update_bill(self, bill_id: str, fields: dict) -> None: ...
    def get_bill(self, bill_id: str) -> Optional[dict]: ...
    def bill_by_message_id(self, wa_message_id: str) -> Optional[dict]: ...
    def dedupe_keys(self) -> list[str]: ...
    def image_hashes(self) -> list[tuple[str, str]]: ...
    def bill_id_for_key(self, key: str) -> Optional[str]: ...
    def insert_ledger_entry(self, row: dict) -> str: ...
    def ledger_entries(self) -> list[dict]: ...
    def add_to_review(self, bill_id: str, reasons: list[dict]) -> str: ...
    def audit(self, action: str, bill_id: Optional[str], detail: dict, actor: str = "agent") -> None: ...
    def list_bills(self, status: Optional[str] = None) -> list[dict]: ...
    def bills_with_key(self, key: str) -> list[str]: ...
    def open_review_items(self) -> list[dict]: ...
    def resolve_review(self, bill_id: str, by: str, resolution: dict) -> None: ...
    def audit_entries(self, limit: int = 100) -> list[dict]: ...
    def get_image(self, path: str) -> bytes: ...
    def reset(self) -> None: ...


# Bills in these states count for duplicate detection. Rejected/duplicate bills do not.
ACTIVE_STATUSES = ("posted", "review")


class MemoryStore:
    def __init__(self) -> None:
        self.bills: dict[str, dict] = {}
        self.images: dict[str, bytes] = {}
        self.ledger: list[dict] = []
        self.review: list[dict] = []
        self.audit_log: list[dict] = []

    def save_image(self, bill_id: str, data: bytes, mime_type: str) -> str:
        path = f"memory://{bill_id}"
        self.images[path] = data
        return path

    def insert_bill(self, row: dict) -> str:
        bill_id = row.get("id") or str(uuid.uuid4())
        self.bills[bill_id] = {**row, "id": bill_id, "created_at": _now()}
        return bill_id

    def update_bill(self, bill_id: str, fields: dict) -> None:
        self.bills[bill_id].update(fields)

    def get_bill(self, bill_id: str) -> Optional[dict]:
        return self.bills.get(bill_id)

    def bill_by_message_id(self, wa_message_id: str) -> Optional[dict]:
        return next((b for b in self.bills.values() if b.get("wa_message_id") == wa_message_id), None)

    def _active(self):
        return (b for b in self.bills.values() if b.get("status") in ACTIVE_STATUSES)

    def dedupe_keys(self) -> list[str]:
        return [b["dedupe_key"] for b in self._active() if b.get("dedupe_key")]

    def image_hashes(self) -> list[tuple[str, str]]:
        return [(b["id"], b["image_phash"]) for b in self._active() if b.get("image_phash")]

    def bill_id_for_key(self, key: str) -> Optional[str]:
        return next((b["id"] for b in self._active() if b.get("dedupe_key") == key), None)

    def insert_ledger_entry(self, row: dict) -> str:
        entry = {**row, "id": str(uuid.uuid4()), "created_at": _now()}
        self.ledger.append(entry)
        return entry["id"]

    def ledger_entries(self) -> list[dict]:
        return list(self.ledger)

    def add_to_review(self, bill_id: str, reasons: list[dict]) -> str:
        item = {"id": str(uuid.uuid4()), "bill_id": bill_id, "reasons": reasons, "resolved": False, "created_at": _now()}
        self.review.append(item)
        return item["id"]

    def audit(self, action: str, bill_id: Optional[str], detail: dict, actor: str = "agent") -> None:
        self.audit_log.append({"at": _now(), "actor": actor, "action": action, "bill_id": bill_id, "detail": detail})

    def list_bills(self, status: Optional[str] = None) -> list[dict]:
        rows = [b for b in self.bills.values() if status is None or b.get("status") == status]
        return sorted(rows, key=lambda b: b["created_at"], reverse=True)

    def bills_with_key(self, key: str) -> list[str]:
        return [b["id"] for b in self._active() if b.get("dedupe_key") == key]

    def open_review_items(self) -> list[dict]:
        return [r for r in self.review if not r["resolved"]]

    def resolve_review(self, bill_id: str, by: str, resolution: dict) -> None:
        for r in self.review:
            if r["bill_id"] == bill_id and not r["resolved"]:
                r.update(resolved=True, resolved_by=by, resolved_at=_now(), resolution=resolution)

    def audit_entries(self, limit: int = 100) -> list[dict]:
        return list(reversed(self.audit_log))[:limit]

    def get_image(self, path: str) -> bytes:
        return self.images[path]

    def reset(self) -> None:
        self.__init__()


class SupabaseStore:
    def __init__(self, url: str, key: str, bucket: str) -> None:
        from supabase import create_client  # imported lazily so tests don't need network
        self.client = create_client(url, key)
        self.bucket = bucket

    def save_image(self, bill_id: str, data: bytes, mime_type: str) -> str:
        ext = {"image/png": "png", "image/webp": "webp"}.get(mime_type, "jpg")
        path = f"{bill_id}.{ext}"
        self.client.storage.from_(self.bucket).upload(path, data, {"content-type": mime_type, "upsert": "true"})
        return path

    def insert_bill(self, row: dict) -> str:
        res = self.client.table("bills").insert(row).execute()
        return res.data[0]["id"]

    def update_bill(self, bill_id: str, fields: dict) -> None:
        self.client.table("bills").update(fields).eq("id", bill_id).execute()

    def get_bill(self, bill_id: str) -> Optional[dict]:
        res = self.client.table("bills").select("*").eq("id", bill_id).limit(1).execute()
        return res.data[0] if res.data else None

    def bill_by_message_id(self, wa_message_id: str) -> Optional[dict]:
        res = self.client.table("bills").select("*").eq("wa_message_id", wa_message_id).limit(1).execute()
        return res.data[0] if res.data else None

    def dedupe_keys(self) -> list[str]:
        res = (self.client.table("bills").select("dedupe_key")
               .in_("status", list(ACTIVE_STATUSES)).not_.is_("dedupe_key", "null").execute())
        return [r["dedupe_key"] for r in res.data]

    def image_hashes(self) -> list[tuple[str, str]]:
        res = (self.client.table("bills").select("id,image_phash")
               .in_("status", list(ACTIVE_STATUSES)).not_.is_("image_phash", "null").execute())
        return [(r["id"], r["image_phash"]) for r in res.data]

    def bill_id_for_key(self, key: str) -> Optional[str]:
        res = (self.client.table("bills").select("id").eq("dedupe_key", key)
               .in_("status", list(ACTIVE_STATUSES)).limit(1).execute())
        return res.data[0]["id"] if res.data else None

    def insert_ledger_entry(self, row: dict) -> str:
        return self.client.table("ledger_entries").insert(row).execute().data[0]["id"]

    def ledger_entries(self) -> list[dict]:
        return self.client.table("ledger_entries").select("*").order("entry_date").execute().data

    def add_to_review(self, bill_id: str, reasons: list[dict]) -> str:
        res = self.client.table("review_queue").insert({"bill_id": bill_id, "reasons": reasons}).execute()
        return res.data[0]["id"]

    def audit(self, action: str, bill_id: Optional[str], detail: dict, actor: str = "agent") -> None:
        self.client.table("audit_log").insert(
            {"actor": actor, "action": action, "bill_id": bill_id, "detail": detail}).execute()

    def list_bills(self, status: Optional[str] = None) -> list[dict]:
        q = self.client.table("bills").select("*").order("created_at", desc=True)
        if status:
            q = q.eq("status", status)
        return q.execute().data

    def bills_with_key(self, key: str) -> list[str]:
        res = (self.client.table("bills").select("id").eq("dedupe_key", key)
               .in_("status", list(ACTIVE_STATUSES)).execute())
        return [r["id"] for r in res.data]

    def open_review_items(self) -> list[dict]:
        return (self.client.table("review_queue").select("*").eq("resolved", False)
                .order("created_at").execute().data)

    def resolve_review(self, bill_id: str, by: str, resolution: dict) -> None:
        (self.client.table("review_queue")
         .update({"resolved": True, "resolved_by": by, "resolved_at": _now(), "resolution": resolution})
         .eq("bill_id", bill_id).eq("resolved", False).execute())

    def audit_entries(self, limit: int = 100) -> list[dict]:
        return (self.client.table("audit_log").select("*").order("at", desc=True)
                .limit(limit).execute().data)

    def get_image(self, path: str) -> bytes:
        return self.client.storage.from_(self.bucket).download(path)

    def reset(self) -> None:
        """Delete every row (demo rehearsals only). Images stay in storage."""
        nil = "00000000-0000-0000-0000-000000000000"
        self.client.table("audit_log").delete().gte("id", 0).execute()
        self.client.table("review_queue").delete().neq("id", nil).execute()
        self.client.table("ledger_entries").delete().neq("id", nil).execute()
        self.client.table("bills").update({"duplicate_of": None}).neq("id", nil).execute()
        self.client.table("bills").delete().neq("id", nil).execute()


_store: Optional[Any] = None


def get_store() -> Store:
    global _store
    if _store is None:
        s = get_settings()
        if s.supabase_url and s.supabase_service_key:
            _store = SupabaseStore(s.supabase_url, s.supabase_service_key, s.supabase_bucket)
        else:
            _store = MemoryStore()
    return _store
