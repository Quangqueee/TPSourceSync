from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set

from .config import get_db_path
from .media_manager import hamming_distance_hex
from .parser import VN_TZ, matches_slash_search


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_DONE_SCANNED_STATUSES = (
    "uploaded",
    "published_live",
    "push_suggested",
    "exists_in_inbox",
    "skipped_live_dup",
    "auto_pushed_live",
    "price_changed_live",
    "deleted_ignore",
)


class LocalDatabase:
    """
    SQLite local:
      - `sync_batches`: lịch sử các đợt chạy
      - `scanned_items`: mọi căn đã từng quét (chống quét lại)
      - `push_history`: lịch sử Push căn hộ đã đăng trên web lên đầu
      - `training_samples`: kho dữ liệu thô <-> dữ liệu đã duyệt đăng (học & tự động hóa về sau)
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sync_batches (
                    batch_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    mode TEXT NOT NULL DEFAULT 'list',
                    filters_json TEXT NOT NULL DEFAULT '{}',
                    created_count INTEGER NOT NULL DEFAULT 0,
                    skipped_scanned INTEGER NOT NULL DEFAULT 0,
                    skipped_inbox INTEGER NOT NULL DEFAULT 0,
                    skipped_live_dup INTEGER NOT NULL DEFAULT 0,
                    pushed_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    uploaded_bytes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'running'
                );

                CREATE TABLE IF NOT EXISTS scanned_items (
                    dedupe_key TEXT PRIMARY KEY,
                    batch_id TEXT,
                    source_code TEXT,
                    room_name TEXT,
                    title TEXT,
                    address TEXT,
                    district TEXT,
                    price REAL DEFAULT 0,
                    area REAL DEFAULT 0,
                    room_type TEXT,
                    phone TEXT,
                    source_posted_at TEXT,
                    status TEXT NOT NULL,
                    draft_id TEXT,
                    image_count INTEGER DEFAULT 0,
                    uploaded_bytes INTEGER DEFAULT 0,
                    local_dir TEXT,
                    duplicate_info TEXT,
                    error_message TEXT,
                    scanned_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS push_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    apartment_id TEXT NOT NULL,
                    public_number INTEGER,
                    source_code TEXT,
                    room_name TEXT,
                    title TEXT,
                    source_posted_at TEXT,
                    web_date_before TEXT,
                    reason TEXT,
                    trigger_mode TEXT NOT NULL DEFAULT 'auto',
                    batch_id TEXT,
                    pushed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS training_samples (
                    sample_key TEXT PRIMARY KEY,
                    draft_id TEXT,
                    source_code TEXT,
                    room_name TEXT,
                    district TEXT,
                    raw_text TEXT NOT NULL,
                    parsed_json TEXT NOT NULL,
                    parse_confidence INTEGER DEFAULT 0,
                    missing_fields_json TEXT NOT NULL DEFAULT '[]',
                    approved_apartment_id TEXT,
                    approved_json TEXT,
                    user_edited_fields_json TEXT,
                    feedback_synced_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS media_fingerprints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedupe_key TEXT NOT NULL,
                    draft_id TEXT,
                    apartment_id TEXT,
                    source_code TEXT,
                    room_name TEXT,
                    title TEXT,
                    orig_name TEXT NOT NULL,
                    canonical_name TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    dhash TEXT,
                    file_size INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS phone_change_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    apartment_id TEXT NOT NULL,
                    public_number INTEGER,
                    source_code TEXT,
                    title TEXT,
                    old_phone TEXT,
                    new_phone TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'auto_backfill_empty',
                    batch_id TEXT,
                    created_at TEXT NOT NULL,
                    reverted_at TEXT
                );

                CREATE TABLE IF NOT EXISTS dup_feedback_log (
                    draft_id TEXT PRIMARY KEY,
                    target_apartment_id TEXT,
                    source_code TEXT,
                    decision TEXT NOT NULL,
                    image_match_count INTEGER DEFAULT 0,
                    text_confidence TEXT,
                    synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS live_apartments_cache (
                    id TEXT PRIMARY KEY,
                    source_code TEXT,
                    public_number INTEGER,
                    district TEXT,
                    status TEXT,
                    updated_at TEXT,
                    data_json TEXT NOT NULL,
                    cached_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inbox_cache (
                    id TEXT PRIMARY KEY,
                    entry_type TEXT,
                    review_status TEXT,
                    source_code TEXT,
                    published_apartment_id TEXT,
                    updated_at TEXT,
                    created_at TEXT,
                    data_json TEXT NOT NULL,
                    cached_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS building_knowledge (
                    norm_source_code TEXT PRIMARY KEY,
                    source_code TEXT NOT NULL,
                    district TEXT DEFAULT '',
                    category TEXT DEFAULT '',
                    commission TEXT DEFAULT '',
                    electricity_fee TEXT DEFAULT '',
                    water_fee TEXT DEFAULT '',
                    internet_fee TEXT DEFAULT '',
                    service_fees TEXT DEFAULT '',
                    deposit TEXT DEFAULT '',
                    minimum_lease TEXT DEFAULT '',
                    sample_count INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fee_normalization_rules (
                    field TEXT NOT NULL,
                    raw_norm TEXT NOT NULL,
                    preferred_value TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (field, raw_norm)
                );

                CREATE TABLE IF NOT EXISTS phone_backfill_notes (
                    apartment_id TEXT PRIMARY KEY,
                    public_number INTEGER,
                    source_code TEXT,
                    district TEXT,
                    title TEXT,
                    old_phone TEXT,
                    new_phone TEXT,
                    status TEXT NOT NULL,
                    reason TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_scanned_batch ON scanned_items(batch_id);
                CREATE INDEX IF NOT EXISTS idx_scanned_code ON scanned_items(source_code);
                CREATE INDEX IF NOT EXISTS idx_scanned_status ON scanned_items(status);
                CREATE INDEX IF NOT EXISTS idx_push_apt ON push_history(apartment_id, pushed_at);
                CREATE INDEX IF NOT EXISTS idx_train_code ON training_samples(source_code);
                CREATE INDEX IF NOT EXISTS idx_fp_canon ON media_fingerprints(canonical_name);
                CREATE INDEX IF NOT EXISTS idx_fp_sha ON media_fingerprints(sha256);
                CREATE INDEX IF NOT EXISTS idx_fp_key ON media_fingerprints(dedupe_key);
                CREATE INDEX IF NOT EXISTS idx_phone_apt ON phone_change_log(apartment_id);
                CREATE INDEX IF NOT EXISTS idx_live_cache_code ON live_apartments_cache(source_code);
                CREATE INDEX IF NOT EXISTS idx_inbox_cache_status ON inbox_cache(review_status);
                CREATE INDEX IF NOT EXISTS idx_inbox_cache_created ON inbox_cache(created_at);
                """
            )
            # Migration an toàn cho DB cũ
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(sync_batches)").fetchall()
            }
            if "pushed_count" not in cols:
                conn.execute(
                    "ALTER TABLE sync_batches ADD COLUMN pushed_count INTEGER NOT NULL DEFAULT 0"
                )
            if "push_suggested_count" not in cols:
                conn.execute(
                    "ALTER TABLE sync_batches ADD COLUMN push_suggested_count INTEGER NOT NULL DEFAULT 0"
                )
            if "phone_updated_count" not in cols:
                conn.execute(
                    "ALTER TABLE sync_batches ADD COLUMN phone_updated_count INTEGER NOT NULL DEFAULT 0"
                )
            if "uploaded_images" not in cols:
                conn.execute(
                    "ALTER TABLE sync_batches ADD COLUMN uploaded_images INTEGER NOT NULL DEFAULT 0"
                )

    def start_batch(self, batch_id: str, mode: str, filters: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sync_batches
                (batch_id, started_at, mode, filters_json, status)
                VALUES (?, ?, ?, ?, 'running')
                """,
                (batch_id, _now_iso(), mode, json.dumps(filters, ensure_ascii=False)),
            )

    def finish_batch(
        self,
        batch_id: str,
        *,
        created_count: int = 0,
        skipped_scanned: int = 0,
        skipped_inbox: int = 0,
        skipped_live_dup: int = 0,
        pushed_count: int = 0,
        push_suggested_count: int = 0,
        phone_updated_count: int = 0,
        uploaded_images: int = 0,
        error_count: int = 0,
        uploaded_bytes: int = 0,
        status: str = "completed",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE sync_batches
                SET finished_at = ?,
                    created_count = ?,
                    skipped_scanned = ?,
                    skipped_inbox = ?,
                    skipped_live_dup = ?,
                    pushed_count = ?,
                    push_suggested_count = ?,
                    phone_updated_count = ?,
                    uploaded_images = ?,
                    error_count = ?,
                    uploaded_bytes = ?,
                    status = ?
                WHERE batch_id = ?
                """,
                (
                    _now_iso(),
                    created_count,
                    skipped_scanned,
                    skipped_inbox,
                    skipped_live_dup,
                    pushed_count,
                    push_suggested_count,
                    phone_updated_count,
                    uploaded_images,
                    error_count,
                    uploaded_bytes,
                    status,
                    batch_id,
                ),
            )

    def get_scanned(self, dedupe_key: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scanned_items WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
            return dict(row) if row else None

    def is_scanned_done(self, dedupe_key: str) -> bool:
        row = self.get_scanned(dedupe_key)
        if not row:
            return False
        return row.get("status") in _DONE_SCANNED_STATUSES

    def get_scanned_done_statuses(self, dedupe_keys: List[str]) -> Dict[str, str]:
        """Truy vấn hàng loạt trạng thái đã sync cho danh sách `dedupe_key` trong 1 kết nối SQLite."""
        clean_keys = list(dict.fromkeys(str(k) for k in dedupe_keys if k))
        if not clean_keys:
            return {}
        out: Dict[str, str] = {}
        st_ph = ",".join("?" for _ in _DONE_SCANNED_STATUSES)
        with self._lock, self._connect() as conn:
            for i in range(0, len(clean_keys), 500):
                chunk = clean_keys[i : i + 500]
                k_ph = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT dedupe_key, status FROM scanned_items "
                    f"WHERE dedupe_key IN ({k_ph}) AND status IN ({st_ph})",
                    [*chunk, *_DONE_SCANNED_STATUSES],
                ).fetchall()
                for r in rows:
                    out[str(r["dedupe_key"])] = str(r["status"] or "uploaded")
        return out

    def upsert_scanned(
        self,
        *,
        dedupe_key: str,
        batch_id: str,
        status: str,
        source_code: str = "",
        room_name: str = "",
        title: str = "",
        address: str = "",
        district: str = "",
        price: float = 0.0,
        area: float = 0.0,
        room_type: str = "",
        phone: str = "",
        source_posted_at: str = "",
        draft_id: str = "",
        image_count: int = 0,
        uploaded_bytes: int = 0,
        local_dir: str = "",
        duplicate_info: str = "",
        error_message: str = "",
    ) -> None:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scanned_items (
                    dedupe_key, batch_id, source_code, room_name, title, address,
                    district, price, area, room_type, phone, source_posted_at,
                    status, draft_id, image_count, uploaded_bytes, local_dir,
                    duplicate_info, error_message, scanned_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    batch_id = excluded.batch_id,
                    source_code = COALESCE(NULLIF(excluded.source_code, ''), scanned_items.source_code),
                    room_name = COALESCE(NULLIF(excluded.room_name, ''), scanned_items.room_name),
                    title = COALESCE(NULLIF(excluded.title, ''), scanned_items.title),
                    address = COALESCE(NULLIF(excluded.address, ''), scanned_items.address),
                    district = COALESCE(NULLIF(excluded.district, ''), scanned_items.district),
                    price = CASE WHEN excluded.price > 0 THEN excluded.price ELSE scanned_items.price END,
                    area = CASE WHEN excluded.area > 0 THEN excluded.area ELSE scanned_items.area END,
                    room_type = COALESCE(NULLIF(excluded.room_type, ''), scanned_items.room_type),
                    phone = COALESCE(NULLIF(excluded.phone, ''), scanned_items.phone),
                    source_posted_at = COALESCE(NULLIF(excluded.source_posted_at, ''), scanned_items.source_posted_at),
                    status = excluded.status,
                    draft_id = COALESCE(NULLIF(excluded.draft_id, ''), scanned_items.draft_id),
                    image_count = excluded.image_count,
                    uploaded_bytes = excluded.uploaded_bytes,
                    local_dir = COALESCE(NULLIF(excluded.local_dir, ''), scanned_items.local_dir),
                    duplicate_info = excluded.duplicate_info,
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                (
                    dedupe_key,
                    batch_id,
                    source_code,
                    room_name,
                    title,
                    address,
                    district,
                    float(price or 0),
                    float(area or 0),
                    room_type,
                    phone,
                    source_posted_at,
                    status,
                    draft_id,
                    int(image_count or 0),
                    int(uploaded_bytes or 0),
                    local_dir,
                    duplicate_info,
                    error_message,
                    now,
                    now,
                ),
            )

    def remove_scanned(self, dedupe_keys: List[str], *, keep_ignored: bool = False) -> int:
        if not dedupe_keys:
            return 0
        with self._lock, self._connect() as conn:
            placeholders = ",".join("?" for _ in dedupe_keys)
            if keep_ignored:
                cur = conn.execute(
                    f"UPDATE scanned_items SET status = 'deleted_ignore', updated_at = ? WHERE dedupe_key IN ({placeholders})",
                    [_now_iso(), *dedupe_keys],
                )
            else:
                cur = conn.execute(
                    f"DELETE FROM scanned_items WHERE dedupe_key IN ({placeholders})",
                    dedupe_keys,
                )
            return cur.rowcount

    def mark_batch_rolled_back(self, batch_id: str, *, allow_rescan: bool = True) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE sync_batches SET status = 'rolled_back' WHERE batch_id = ?",
                (batch_id,),
            )
            if allow_rescan:
                conn.execute(
                    "DELETE FROM media_fingerprints WHERE dedupe_key IN "
                    "(SELECT dedupe_key FROM scanned_items WHERE batch_id = ?)",
                    (batch_id,),
                )
                conn.execute("DELETE FROM scanned_items WHERE batch_id = ?", (batch_id,))
            else:
                conn.execute(
                    "UPDATE scanned_items SET status = 'deleted_ignore', updated_at = ? WHERE batch_id = ?",
                    (_now_iso(), batch_id),
                )

    def list_batches(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_batches ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_scanned(self, search: str = "", limit: int = 300) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            q = search.strip()
            if q:
                rows = conn.execute(
                    "SELECT * FROM scanned_items ORDER BY updated_at DESC LIMIT 2000"
                ).fetchall()
                matched: List[Dict[str, Any]] = []
                for r in rows:
                    d = dict(r)
                    if matches_slash_search(
                        q,
                        d.get("source_code"),
                        d.get("room_name"),
                        d.get("title"),
                        d.get("address"),
                        d.get("district"),
                        d.get("phone"),
                        d.get("batch_id"),
                        d.get("duplicate_info"),
                    ):
                        matched.append(d)
                        if len(matched) >= limit:
                            break
                return matched
            rows = conn.execute(
                "SELECT * FROM scanned_items ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_kpi_stats(self, period: str = "all") -> Dict[str, int]:
        """
        Tổng hợp số liệu KPI bền vững từ SQLite theo mốc thời gian giờ Việt Nam (+07:00):
          - 'today' : từ 00:00 hôm nay (VN)
          - '7d'    : 7 ngày qua
          - '30d'   : 30 ngày qua
          - 'all'   : toàn bộ lịch sử
        """
        cutoff_iso: Optional[str] = None
        now_vn = datetime.now(VN_TZ)
        if period == "today":
            start_vn = now_vn.replace(hour=0, minute=0, second=0, microsecond=0)
            cutoff_iso = start_vn.astimezone(timezone.utc).isoformat()
        elif period == "7d":
            start_vn = (now_vn - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
            cutoff_iso = start_vn.astimezone(timezone.utc).isoformat()
        elif period == "30d":
            start_vn = (now_vn - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
            cutoff_iso = start_vn.astimezone(timezone.utc).isoformat()

        with self._lock, self._connect() as conn:
            if cutoff_iso:
                b_row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           COALESCE(SUM(created_count), 0) AS created,
                           COALESCE(SUM(pushed_count), 0) AS pushed,
                           COALESCE(SUM(push_suggested_count), 0) AS suggested,
                           COALESCE(SUM(phone_updated_count), 0) AS phone_upd,
                           COALESCE(SUM(skipped_scanned + skipped_inbox + skipped_live_dup), 0) AS skipped,
                           COALESCE(SUM(uploaded_images), 0) AS imgs,
                           COALESCE(SUM(uploaded_bytes), 0) AS nbytes,
                           COALESCE(SUM(error_count), 0) AS errs
                    FROM sync_batches
                    WHERE started_at >= ? AND status != 'rolled_back'
                    """,
                    (cutoff_iso,),
                ).fetchone()
                s_img = conn.execute(
                    """
                    SELECT COALESCE(SUM(image_count), 0)
                    FROM scanned_items
                    WHERE status = 'uploaded' AND scanned_at >= ?
                    """,
                    (cutoff_iso,),
                ).fetchone()[0]
            else:
                b_row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           COALESCE(SUM(created_count), 0) AS created,
                           COALESCE(SUM(pushed_count), 0) AS pushed,
                           COALESCE(SUM(push_suggested_count), 0) AS suggested,
                           COALESCE(SUM(phone_updated_count), 0) AS phone_upd,
                           COALESCE(SUM(skipped_scanned + skipped_inbox + skipped_live_dup), 0) AS skipped,
                           COALESCE(SUM(uploaded_images), 0) AS imgs,
                           COALESCE(SUM(uploaded_bytes), 0) AS nbytes,
                           COALESCE(SUM(error_count), 0) AS errs
                    FROM sync_batches
                    WHERE status != 'rolled_back'
                    """
                ).fetchone()
                s_img = conn.execute(
                    "SELECT COALESCE(SUM(image_count), 0) FROM scanned_items WHERE status = 'uploaded'"
                ).fetchone()[0]

            batch_imgs = int(b_row["imgs"] or 0)
            return {
                "batches": int(b_row["cnt"] or 0),
                "created": int(b_row["created"] or 0),
                "pushed_live": int(b_row["pushed"] or 0),
                "push_suggested": int(b_row["suggested"] or 0),
                "phone_updated": int(b_row["phone_upd"] or 0),
                "skipped_total": int(b_row["skipped"] or 0),
                "uploaded_images": max(batch_imgs, int(s_img or 0)),
                "uploaded_bytes": int(b_row["nbytes"] or 0),
                "errors": int(b_row["errs"] or 0),
            }

    def get_summary_counts(self) -> Dict[str, int]:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM scanned_items").fetchone()[0]
            uploaded = conn.execute(
                "SELECT COUNT(*) FROM scanned_items WHERE status = 'uploaded'"
            ).fetchone()[0]
            dup = conn.execute(
                "SELECT COUNT(*) FROM scanned_items WHERE status IN ('skipped_live_dup', 'exists_in_inbox', 'auto_pushed_live')"
            ).fetchone()[0]
            batches = conn.execute("SELECT COUNT(*) FROM sync_batches").fetchone()[0]
            pushes = conn.execute("SELECT COUNT(*) FROM push_history").fetchone()[0]
            samples = conn.execute("SELECT COUNT(*) FROM training_samples").fetchone()[0]
            learned = conn.execute(
                "SELECT COUNT(*) FROM training_samples WHERE approved_json IS NOT NULL"
            ).fetchone()[0]
            return {
                "total": int(total),
                "uploaded": int(uploaded),
                "duplicates": int(dup),
                "batches": int(batches),
                "pushes": int(pushes),
                "samples": int(samples),
                "learned": int(learned),
            }

    def clear_scanned_history(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM scanned_items")
            return cur.rowcount

    # ---------- Push History ----------

    def record_push(
        self,
        *,
        apartment_id: str,
        public_number: Optional[int],
        source_code: str,
        room_name: str,
        title: str,
        source_posted_at: str,
        web_date_before: str,
        reason: str,
        trigger_mode: str = "auto",
        batch_id: str = "",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO push_history (
                    apartment_id, public_number, source_code, room_name, title,
                    source_posted_at, web_date_before, reason, trigger_mode, batch_id, pushed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    apartment_id,
                    public_number,
                    source_code,
                    room_name,
                    title,
                    source_posted_at,
                    web_date_before,
                    reason,
                    trigger_mode,
                    batch_id,
                    _now_iso(),
                ),
            )

    def get_last_push_time(self, apartment_id: str) -> Optional[datetime]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT pushed_at FROM push_history WHERE apartment_id = ? ORDER BY id DESC LIMIT 1",
                (apartment_id,),
            ).fetchone()
            if not row or not row["pushed_at"]:
                return None
            try:
                return datetime.fromisoformat(str(row["pushed_at"]))
            except ValueError:
                return None

    def list_push_history(self, limit: int = 150) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM push_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- Kho tri thức & tự học (Training Samples) ----------

    def save_training_sample(
        self,
        *,
        sample_key: str,
        draft_id: str,
        source_code: str,
        room_name: str,
        district: str,
        raw_text: str,
        parsed_apartment: Dict[str, Any],
        parse_confidence: int,
        missing_fields: List[str],
    ) -> None:
        now = _now_iso()
        # Không lưu imageUrls dài vào training sample JSON cho gọn
        compact_parsed = {k: v for k, v in parsed_apartment.items() if k != "imageUrls"}
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO training_samples (
                    sample_key, draft_id, source_code, room_name, district,
                    raw_text, parsed_json, parse_confidence, missing_fields_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sample_key) DO UPDATE SET
                    raw_text = excluded.raw_text,
                    parsed_json = excluded.parsed_json,
                    parse_confidence = excluded.parse_confidence,
                    missing_fields_json = excluded.missing_fields_json,
                    updated_at = excluded.updated_at
                """,
                (
                    sample_key,
                    draft_id,
                    source_code,
                    room_name,
                    district,
                    raw_text,
                    json.dumps(compact_parsed, ensure_ascii=False),
                    int(parse_confidence),
                    json.dumps(missing_fields, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    def attach_approved_feedback(
        self,
        *,
        sample_key: str,
        approved_apartment_id: str,
        approved_data: Dict[str, Any],
        edited_fields: List[str],
    ) -> None:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE training_samples
                SET approved_apartment_id = ?,
                    approved_json = ?,
                    user_edited_fields_json = ?,
                    feedback_synced_at = ?,
                    updated_at = ?
                WHERE sample_key = ?
                """,
                (
                    approved_apartment_id,
                    json.dumps(approved_data, ensure_ascii=False),
                    json.dumps(edited_fields, ensure_ascii=False),
                    now,
                    now,
                    sample_key,
                ),
            )

    def list_training_samples(self, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM training_samples ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def export_training_jsonl(self, out_path: Path) -> int:
        rows = self.list_training_samples(limit=5000)
        count = 0
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            for r in rows:
                parsed = json.loads(r["parsed_json"] or "{}")
                approved = json.loads(r["approved_json"]) if r.get("approved_json") else None
                record = {
                    "sample_key": r["sample_key"],
                    "source_code": r["source_code"],
                    "district": r["district"],
                    "parse_confidence": r["parse_confidence"],
                    "raw_text": r["raw_text"],
                    "tool_parsed": parsed,
                    "approved_apartment_id": r.get("approved_apartment_id"),
                    "human_approved": approved,
                    "edited_fields": json.loads(r["user_edited_fields_json"] or "[]"),
                }
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                count += 1
        return count

    # ---------- Kho vân tay ảnh 3 lớp (UUID tên file + SHA-256 + dHash) ----------

    def get_fingerprinted_dedupe_keys(self) -> Set[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT DISTINCT dedupe_key FROM media_fingerprints").fetchall()
            return {str(r[0]) for r in rows if r[0]}

    def get_fingerprint_counts(self) -> Dict[str, int]:
        with self._lock, self._connect() as conn:
            total_imgs = conn.execute("SELECT COUNT(*) FROM media_fingerprints").fetchone()[0]
            total_apts = conn.execute(
                "SELECT COUNT(DISTINCT dedupe_key) FROM media_fingerprints"
            ).fetchone()[0]
            return {"images": int(total_imgs), "apartments": int(total_apts)}

    def save_media_fingerprints(
        self,
        *,
        dedupe_key: str,
        draft_id: str,
        source_code: str,
        room_name: str,
        title: str,
        fingerprints: List[Dict[str, Any]],
        apartment_id: str = "",
    ) -> int:
        if not fingerprints or not dedupe_key:
            return 0
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM media_fingerprints WHERE dedupe_key = ?", (dedupe_key,))
            rows = [
                (
                    dedupe_key,
                    draft_id or dedupe_key,
                    apartment_id or "",
                    source_code or "",
                    room_name or "",
                    title or "",
                    str(fp.get("orig_name") or ""),
                    str(fp.get("canonical_name") or ""),
                    str(fp.get("sha256") or ""),
                    str(fp.get("dhash") or ""),
                    int(fp.get("file_size") or 0),
                    now,
                )
                for fp in fingerprints
            ]
            conn.executemany(
                """
                INSERT INTO media_fingerprints (
                    dedupe_key, draft_id, apartment_id, source_code, room_name, title,
                    orig_name, canonical_name, sha256, dhash, file_size, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return len(rows)

    def link_fingerprint_apartment(self, draft_id: str, apartment_id: str) -> None:
        if not draft_id or not apartment_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE media_fingerprints SET apartment_id = ? WHERE draft_id = ? OR dedupe_key = ?",
                (apartment_id, draft_id, draft_id),
            )

    def find_image_fingerprint_matches(
        self,
        fingerprints: List[Dict[str, Any]],
        *,
        exclude_dedupe_key: str = "",
        min_matches: int = 3,
        max_dhash_dist: int = 6,
    ) -> List[Dict[str, Any]]:
        """
        Đối chiếu danh sách ảnh mới tải với kho vân tay ảnh TOOL đã quét (3 lớp):
          1. Tên file gốc chuẩn hóa / UUID Firebase Storage (`canonical_name`)
          2. SHA-256 nội dung byte (`sha256`)
          3. dHash 64-bit giống nhau về thị giác (`hamming <= max_dhash_dist`)
        Mỗi ảnh đầu vào chỉ tính tối đa 1 điểm cho mỗi căn cũ.
        """
        if not fingerprints:
            return []
        canons = [str(fp.get("canonical_name") or "") for fp in fingerprints if fp.get("canonical_name")]
        shas = [str(fp.get("sha256") or "") for fp in fingerprints if fp.get("sha256")]
        dhashes = [
            (idx, str(fp.get("dhash") or ""))
            for idx, fp in enumerate(fingerprints)
            if len(str(fp.get("dhash") or "")) == 16
        ]

        # Map target dedupe_key -> accumulator
        hits: Dict[str, Dict[str, Any]] = {}

        def _ensure(row: sqlite3.Row) -> Dict[str, Any]:
            dk = str(row["dedupe_key"])
            if dk not in hits:
                hits[dk] = {
                    "dedupe_key": dk,
                    "draft_id": str(row["draft_id"] or dk),
                    "apartment_id": str(row["apartment_id"] or ""),
                    "source_code": str(row["source_code"] or ""),
                    "room_name": str(row["room_name"] or ""),
                    "title": str(row["title"] or ""),
                    "matched_indices": set(),
                    "uuid_hits": set(),
                    "sha_hits": set(),
                    "dhash_hits": set(),
                    "created_at": str(row["created_at"] or ""),
                }
            elif row["apartment_id"] and not hits[dk]["apartment_id"]:
                hits[dk]["apartment_id"] = str(row["apartment_id"])
            return hits[dk]

        canon_to_idxs: Dict[str, List[int]] = {}
        sha_to_idxs: Dict[str, List[int]] = {}
        for idx, fp in enumerate(fingerprints):
            cn = str(fp.get("canonical_name") or "")
            sh = str(fp.get("sha256") or "")
            if cn:
                canon_to_idxs.setdefault(cn, []).append(idx)
            if sh:
                sha_to_idxs.setdefault(sh, []).append(idx)

        with self._lock, self._connect() as conn:
            if canons:
                ph = ",".join("?" for _ in canons)
                for row in conn.execute(
                    f"SELECT * FROM media_fingerprints WHERE canonical_name IN ({ph})",
                    canons,
                ).fetchall():
                    if exclude_dedupe_key and row["dedupe_key"] == exclude_dedupe_key:
                        continue
                    acc = _ensure(row)
                    for idx in canon_to_idxs.get(str(row["canonical_name"]), []):
                        acc["matched_indices"].add(idx)
                        acc["uuid_hits"].add(idx)

            if shas:
                ph = ",".join("?" for _ in shas)
                for row in conn.execute(
                    f"SELECT * FROM media_fingerprints WHERE sha256 IN ({ph})",
                    shas,
                ).fetchall():
                    if exclude_dedupe_key and row["dedupe_key"] == exclude_dedupe_key:
                        continue
                    acc = _ensure(row)
                    for idx in sha_to_idxs.get(str(row["sha256"]), []):
                        acc["matched_indices"].add(idx)
                        acc["sha_hits"].add(idx)

            if max_dhash_dist >= 0 and dhashes:
                q_ints: List[tuple[int, int]] = []
                for idx, qdh in dhashes:
                    try:
                        q_ints.append((idx, int(qdh, 16)))
                    except ValueError:
                        pass
                if q_ints:
                    # Quét nhanh dHash các ảnh có sẵn bằng phép XOR bit_count trên int
                    all_dh = conn.execute(
                        "SELECT dedupe_key, draft_id, apartment_id, source_code, room_name, title, dhash, created_at "
                        "FROM media_fingerprints WHERE dhash IS NOT NULL AND length(dhash) = 16"
                    ).fetchall()
                    for row in all_dh:
                        dk = str(row["dedupe_key"])
                        if exclude_dedupe_key and dk == exclude_dedupe_key:
                            continue
                        try:
                            r_int = int(str(row["dhash"]), 16)
                        except ValueError:
                            continue
                        for idx, q_int in q_ints:
                            existing = hits.get(dk)
                            if existing and idx in existing["matched_indices"]:
                                continue
                            if (q_int ^ r_int).bit_count() <= max_dhash_dist:
                                acc = _ensure(row)
                                acc["matched_indices"].add(idx)
                                acc["dhash_hits"].add(idx)

        results: List[Dict[str, Any]] = []
        for acc in hits.values():
            cnt = len(acc["matched_indices"])
            if cnt < max(1, int(min_matches)):
                continue
            reasons: List[str] = []
            if acc["uuid_hits"]:
                reasons.append(f"{len(acc['uuid_hits'])} ảnh trùng tên/UUID gốc")
            if acc["sha_hits"]:
                reasons.append(f"{len(acc['sha_hits'])} ảnh trùng nguyên gốc (SHA-256)")
            if acc["dhash_hits"]:
                reasons.append(f"{len(acc['dhash_hits'])} ảnh giống thị giác (dHash)")
            results.append(
                {
                    "dedupe_key": acc["dedupe_key"],
                    "draft_id": acc["draft_id"],
                    "apartment_id": acc["apartment_id"],
                    "source_code": acc["source_code"],
                    "room_name": acc["room_name"],
                    "title": acc["title"],
                    "matched_count": cnt,
                    "total_input": len(fingerprints),
                    "uuid_count": len(acc["uuid_hits"]),
                    "sha_count": len(acc["sha_hits"]),
                    "dhash_count": len(acc["dhash_hits"]),
                    "reasons": reasons,
                    "created_at": acc["created_at"],
                }
            )
        results.sort(key=lambda r: (r["matched_count"], r["uuid_count"], r["sha_count"]), reverse=True)
        return results

    # ---------- Lịch sử cập nhật & backup SĐT (Phone Change Log) ----------

    def record_phone_change(
        self,
        *,
        apartment_id: str,
        public_number: Optional[int],
        source_code: str,
        title: str,
        old_phone: str,
        new_phone: str,
        mode: str = "auto_backfill_empty",
        batch_id: str = "",
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO phone_change_log (
                    apartment_id, public_number, source_code, title,
                    old_phone, new_phone, mode, batch_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    apartment_id,
                    public_number,
                    source_code or "",
                    title or "",
                    old_phone or "",
                    new_phone or "",
                    mode,
                    batch_id or "",
                    _now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_phone_changes(self, limit: int = 150) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM phone_change_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_phone_change_reverted(self, log_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE phone_change_log SET reverted_at = ? WHERE id = ?",
                (_now_iso(), int(log_id)),
            )

    # ---------- Phản hồi tự học chống trùng (Feedback Loop) ----------

    def save_dup_feedback(
        self,
        *,
        draft_id: str,
        target_apartment_id: str,
        source_code: str,
        decision: str,
        image_match_count: int = 0,
        text_confidence: str = "",
    ) -> None:
        if not draft_id or not decision:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dup_feedback_log (
                    draft_id, target_apartment_id, source_code, decision,
                    image_match_count, text_confidence, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    target_apartment_id = excluded.target_apartment_id,
                    decision = excluded.decision,
                    image_match_count = excluded.image_match_count,
                    text_confidence = excluded.text_confidence,
                    synced_at = excluded.synced_at
                """,
                (
                    draft_id,
                    target_apartment_id or "",
                    source_code or "",
                    decision,
                    int(image_match_count or 0),
                    text_confidence or "",
                    _now_iso(),
                ),
            )

    def get_learning_stats(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            confirmed = conn.execute(
                "SELECT COUNT(*) FROM dup_feedback_log WHERE decision LIKE 'confirmed_dup%'"
            ).fetchone()[0]
            false_pos = conn.execute(
                "SELECT COUNT(*) FROM dup_feedback_log WHERE decision = 'false_positive_published'"
            ).fetchone()[0]
            fp_imgs = conn.execute("SELECT COUNT(*) FROM media_fingerprints").fetchone()[0]
            fp_apts = conn.execute(
                "SELECT COUNT(DISTINCT dedupe_key) FROM media_fingerprints"
            ).fetchone()[0]
            phones_upd = conn.execute(
                "SELECT COUNT(*) FROM phone_change_log WHERE reverted_at IS NULL"
            ).fetchone()[0]
            bld_cnt = conn.execute("SELECT COUNT(*) FROM building_knowledge").fetchone()[0]
            fee_rules_cnt = conn.execute(
                "SELECT COUNT(*) FROM fee_normalization_rules"
            ).fetchone()[0]
            total_fb = int(confirmed) + int(false_pos)
            precision = round((int(confirmed) / total_fb) * 100.0, 1) if total_fb > 0 else 0.0
            return {
                "confirmed_dup": int(confirmed),
                "false_positive": int(false_pos),
                "total_feedback": total_fb,
                "precision_pct": precision,
                "fp_images": int(fp_imgs),
                "fp_apartments": int(fp_apts),
                "phones_updated": int(phones_upd),
                "buildings_learned": int(bld_cnt),
                "fee_rules_learned": int(fee_rules_cnt),
            }

    # ---------- Sync Meta & Local Firestore Delta Mirror (v2.4.0) ----------

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM sync_meta WHERE key = ?", (str(key),)
            ).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (str(key), str(value), _now_iso()),
            )

    def upsert_live_cache(self, items: List[Dict[str, Any]]) -> int:
        if not items:
            return 0
        now = _now_iso()
        rows = []
        for it in items:
            aid = str(it.get("id") or "").strip()
            if not aid:
                continue
            compact = dict(it)
            # Chỉ giữ tối đa 1 ảnh đại diện trong cache đối chiếu để DB nhỏ gọn
            imgs = compact.get("imageUrls")
            if isinstance(imgs, list) and len(imgs) > 1:
                compact["imageUrls"] = imgs[:1]
            # Rút gọn details dài quá 1200 ký tự
            det = compact.get("details")
            if isinstance(det, str) and len(det) > 1200:
                compact["details"] = det[:1200]
            pub = compact.get("publicNumber")
            pub_int = int(pub) if isinstance(pub, (int, float)) and pub > 0 else None
            rows.append(
                (
                    aid,
                    str(compact.get("sourceCode") or ""),
                    pub_int,
                    str(compact.get("district") or ""),
                    str(compact.get("status") or "available"),
                    str(compact.get("updatedAt") or ""),
                    json.dumps(compact, ensure_ascii=False),
                    now,
                )
            )
        if not rows:
            return 0
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO live_apartments_cache (
                    id, source_code, public_number, district, status,
                    updated_at, data_json, cached_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_code = excluded.source_code,
                    public_number = excluded.public_number,
                    district = excluded.district,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    data_json = excluded.data_json,
                    cached_at = excluded.cached_at
                """,
                rows,
            )
        return len(rows)

    def replace_live_cache(self, items: List[Dict[str, Any]]) -> int:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM live_apartments_cache")
        return self.upsert_live_cache(items)

    def get_all_live_cache(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT data_json FROM live_apartments_cache").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                out.append(json.loads(r["data_json"]))
            except Exception:
                continue
        return out

    def remove_live_cache(self, apartment_id: str) -> None:
        aid = str(apartment_id or "").strip()
        if not aid:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM live_apartments_cache WHERE id = ?", (aid,))

    def get_live_cache_count(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM live_apartments_cache").fetchone()[0])

    def upsert_inbox_cache(self, items: List[Dict[str, Any]]) -> int:
        if not items:
            return 0
        now = _now_iso()
        rows = []
        for it in items:
            did = str(it.get("id") or "").strip()
            if not did:
                continue
            apt = it.get("apartment") or {}
            rows.append(
                (
                    did,
                    str(it.get("entryType") or "draft"),
                    str(it.get("reviewStatus") or "pending"),
                    str(apt.get("sourceCode") or ""),
                    str(it.get("publishedApartmentId") or ""),
                    str(it.get("updatedAt") or it.get("createdAt") or ""),
                    str(it.get("createdAt") or ""),
                    json.dumps(it, ensure_ascii=False),
                    now,
                )
            )
        if not rows:
            return 0
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO inbox_cache (
                    id, entry_type, review_status, source_code,
                    published_apartment_id, updated_at, created_at,
                    data_json, cached_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    entry_type = excluded.entry_type,
                    review_status = excluded.review_status,
                    source_code = excluded.source_code,
                    published_apartment_id = excluded.published_apartment_id,
                    updated_at = excluded.updated_at,
                    created_at = excluded.created_at,
                    data_json = excluded.data_json,
                    cached_at = excluded.cached_at
                """,
                rows,
            )
        return len(rows)

    def replace_inbox_cache(self, items: List[Dict[str, Any]]) -> int:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM inbox_cache")
        return self.upsert_inbox_cache(items)

    def get_all_inbox_cache(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT data_json FROM inbox_cache ORDER BY created_at DESC"
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                out.append(json.loads(r["data_json"]))
            except Exception:
                continue
        return out

    def remove_inbox_cache(self, draft_ids: List[str]) -> None:
        clean = [str(d).strip() for d in draft_ids if str(d or "").strip()]
        if not clean:
            return
        ph = ",".join("?" for _ in clean)
        with self._lock, self._connect() as conn:
            conn.execute(f"DELETE FROM inbox_cache WHERE id IN ({ph})", clean)

    def has_inbox_cache_id(self, doc_id: str) -> bool:
        did = str(doc_id or "").strip()
        if not did:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM inbox_cache WHERE id = ? LIMIT 1", (did,)
            ).fetchone()
            return row is not None

    def get_inbox_cache_count(self) -> int:
        with self._lock, self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM inbox_cache").fetchone()[0])

    def get_cache_summary(self) -> Dict[str, Any]:
        return {
            "live_count": self.get_live_cache_count(),
            "live_synced_at": self.get_meta("last_live_sync_iso", ""),
            "live_full_at": self.get_meta("last_live_full_iso", ""),
            "inbox_count": self.get_inbox_cache_count(),
            "inbox_synced_at": self.get_meta("last_inbox_sync_iso", ""),
            "inbox_full_at": self.get_meta("last_inbox_full_iso", ""),
            "reads_saved_total": int(self.get_meta("firestore_reads_saved_total", "0") or 0),
        }

    def add_reads_saved(self, saved: int) -> None:
        val = max(0, int(saved or 0))
        if val <= 0:
            return
        prev = int(self.get_meta("firestore_reads_saved_total", "0") or 0)
        self.set_meta("firestore_reads_saved_total", str(prev + val))

    # ---------- Kho tri thức tòa nhà & quy tắc chuẩn hóa phí tự học (v2.4.0) ----------

    @staticmethod
    def _norm_code_key(source_code: str) -> str:
        from .parser import fold_vi
        import re as _re
        return _re.sub(r"[^a-z0-9]+", "", fold_vi(source_code or "")).upper()

    def upsert_building_knowledge(
        self, source_code: str, approved: Dict[str, Any]
    ) -> None:
        key = self._norm_code_key(source_code)
        if len(key) < 3:
            return
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO building_knowledge (
                    norm_source_code, source_code, district, category, commission,
                    electricity_fee, water_fee, internet_fee, service_fees,
                    deposit, minimum_lease, sample_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(norm_source_code) DO UPDATE SET
                    source_code = excluded.source_code,
                    district = COALESCE(NULLIF(excluded.district, ''), building_knowledge.district),
                    category = COALESCE(NULLIF(excluded.category, ''), building_knowledge.category),
                    commission = COALESCE(NULLIF(excluded.commission, ''), building_knowledge.commission),
                    electricity_fee = COALESCE(NULLIF(excluded.electricity_fee, ''), building_knowledge.electricity_fee),
                    water_fee = COALESCE(NULLIF(excluded.water_fee, ''), building_knowledge.water_fee),
                    internet_fee = COALESCE(NULLIF(excluded.internet_fee, ''), building_knowledge.internet_fee),
                    service_fees = COALESCE(NULLIF(excluded.service_fees, ''), building_knowledge.service_fees),
                    deposit = COALESCE(NULLIF(excluded.deposit, ''), building_knowledge.deposit),
                    minimum_lease = COALESCE(NULLIF(excluded.minimum_lease, ''), building_knowledge.minimum_lease),
                    sample_count = building_knowledge.sample_count + 1,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    str(source_code or "").strip(),
                    str(approved.get("district") or "").strip(),
                    str(approved.get("category") or "").strip(),
                    str(approved.get("commission") or "").strip(),
                    str(approved.get("electricityFee") or "").strip(),
                    str(approved.get("waterFee") or "").strip(),
                    str(approved.get("internetFee") or "").strip(),
                    str(approved.get("serviceFees") or "").strip(),
                    str(approved.get("deposit") or "").strip(),
                    str(approved.get("minimumLease") or "").strip(),
                    now,
                ),
            )

    def get_building_knowledge(self, source_code: str) -> Optional[Dict[str, Any]]:
        key = self._norm_code_key(source_code)
        if len(key) < 3:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM building_knowledge WHERE norm_source_code = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            return {
                "sourceCode": row["source_code"],
                "district": row["district"],
                "category": row["category"],
                "commission": row["commission"],
                "electricityFee": row["electricity_fee"],
                "waterFee": row["water_fee"],
                "internetFee": row["internet_fee"],
                "serviceFees": row["service_fees"],
                "deposit": row["deposit"],
                "minimumLease": row["minimum_lease"],
                "sampleCount": int(row["sample_count"] or 1),
            }

    def record_fee_normalization_rule(
        self, field: str, raw_norm: str, preferred_value: str
    ) -> None:
        f = str(field or "").strip()
        rn = str(raw_norm or "").strip().lower()
        pv = str(preferred_value or "").strip()
        if not (f and rn and pv) or len(rn) > 80 or len(pv) > 120:
            return
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fee_normalization_rules (
                    field, raw_norm, preferred_value, hit_count, updated_at
                ) VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(field, raw_norm) DO UPDATE SET
                    preferred_value = excluded.preferred_value,
                    hit_count = CASE
                        WHEN fee_normalization_rules.preferred_value = excluded.preferred_value
                        THEN fee_normalization_rules.hit_count + 1
                        ELSE 1
                    END,
                    updated_at = excluded.updated_at
                """,
                (f, rn, pv, now),
            )

    def get_learned_fee_rules(self) -> Dict[tuple[str, str], str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT field, raw_norm, preferred_value FROM fee_normalization_rules "
                "ORDER BY hit_count DESC, updated_at DESC"
            ).fetchall()
        return {
            (str(r["field"]), str(r["raw_norm"])): str(r["preferred_value"])
            for r in rows
        }

    def list_learned_fee_rules(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT field, raw_norm, preferred_value, hit_count, updated_at "
                "FROM fee_normalization_rules ORDER BY hit_count DESC, updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_learned_sample_ids(self) -> Set[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT sample_key FROM training_samples "
                "WHERE feedback_synced_at IS NOT NULL AND feedback_synced_at != '' "
                "AND approved_apartment_id IS NOT NULL AND approved_apartment_id != ''"
            ).fetchall()
        return {str(r["sample_key"]) for r in rows}

    # ---------- Ghi chú quét & cập nhật SĐT hàng loạt (v2.5.0) ----------

    def upsert_phone_backfill_notes(self, entries: List[Dict[str, Any]]) -> int:
        if not entries:
            return 0
        now = _now_iso()
        rows = []
        for it in entries:
            aid = str(it.get("apartment_id") or "").strip()
            if not aid:
                continue
            pub = it.get("public_number")
            pub_int = int(pub) if isinstance(pub, (int, float)) and pub > 0 else None
            rows.append(
                (
                    aid,
                    pub_int,
                    str(it.get("source_code") or ""),
                    str(it.get("district") or ""),
                    str(it.get("title") or ""),
                    str(it.get("old_phone") or ""),
                    str(it.get("new_phone") or ""),
                    str(it.get("status") or "skipped"),
                    str(it.get("reason") or ""),
                    now,
                )
            )
        if not rows:
            return 0
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO phone_backfill_notes (
                    apartment_id, public_number, source_code, district, title,
                    old_phone, new_phone, status, reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(apartment_id) DO UPDATE SET
                    public_number = excluded.public_number,
                    source_code = excluded.source_code,
                    district = excluded.district,
                    title = excluded.title,
                    old_phone = excluded.old_phone,
                    new_phone = excluded.new_phone,
                    status = excluded.status,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def list_phone_backfill_notes(
        self, *, status: Optional[str] = None, limit: int = 2000
    ) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM phone_backfill_notes WHERE status = ? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM phone_backfill_notes ORDER BY updated_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [dict(r) for r in rows]

    def clear_phone_backfill_notes(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM phone_backfill_notes")
