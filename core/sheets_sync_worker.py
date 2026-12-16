from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from PyQt6.QtCore import QThread, pyqtSignal

from .config import APP_VERSION, AppConfig
from .database import LocalDatabase
from .duplicate_checker import (
    LiveDuplicateIndex,
    find_inbox_room_duplicate,
    find_live_duplicates,
    get_live_apartment_freshness,
)
from .firebase_client import (
    DRAFT_COLLECTION,
    FirebaseRestClient,
    format_bytes,
    upload_images_parallel,
)
from .google_sheets import (
    SheetApartmentRow,
    download_drive_images,
    list_drive_folder_images,
    matches_check_date_range,
    row_to_apartment_dict,
)
from .media_manager import (
    compute_staged_fingerprints,
    finalize_staged_media,
    optimize_staged_images,
)
from .parser import VN_TZ, fold_vi, format_storage_limit_mb, today_vietnam_iso


@dataclass
class SheetsSyncOptions:
    publish_mode: str = "draft"  # "draft" | "direct_live"
    default_phone: str = ""
    default_verify_date: str = ""
    check_date_from: str = ""
    check_date_to: str = ""
    skip_no_images: bool = True
    skip_sale_prices: bool = True
    ignore_local_history: bool = False
    overwrite_existing: bool = False
    dry_run: bool = False


class SheetsSyncWorker(QThread):
    log_emitted = pyqtSignal(str, str)  # (level, message)
    status_changed = pyqtSignal(str)
    stats_updated = pyqtSignal(dict)
    row_status_updated = pyqtSignal(str, str, str)  # (dedupe_key, status_tag, note)
    finished_summary = pyqtSignal(dict)
    fatal_error = pyqtSignal(str)

    def __init__(
        self,
        config: AppConfig,
        rows: List[SheetApartmentRow],
        options: SheetsSyncOptions,
        db: LocalDatabase,
        parent=None,
        fb_client: Optional[FirebaseRestClient] = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config
        self.rows = list(rows)
        self.opts = options
        self.local_db = db
        self._injected_fb = fb_client
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.clear()
            self._log("warn", "Đã tạm dừng đồng bộ Google Sheets.")
            self.status_changed.emit("Đang tạm dừng...")
        else:
            self._pause_event.set()
            self._log("info", "Tiếp tục đồng bộ Google Sheets...")

    def _wait_if_paused(self) -> bool:
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return False
            time.sleep(0.15)
        return not self._stop_event.is_set()

    def _log(self, level: str, msg: str) -> None:
        self.log_emitted.emit(level, msg)

    def _staging_dir_for(self, dedupe_key: str) -> tuple[Path, bool]:
        if self.cfg.media_dir and Path(self.cfg.media_dir).is_dir():
            return Path(self.cfg.media_dir) / "_staging" / dedupe_key, True
        return Path(tempfile.gettempdir()) / "tpsourcesync_sheets" / dedupe_key, False

    def _cleanup_staging(
        self,
        staging_dir: Path,
        uses_media_dir: bool,
        batch_id: str,
        draft_id: str,
        mode: str,
        *,
        subfolder: str = "_synced",
    ) -> str:
        if not staging_dir.exists():
            return ""
        if uses_media_dir:
            return finalize_staged_media(
                staging_dir,
                self.cfg.media_dir,
                batch_id,
                draft_id,
                mode,
                subfolder=subfolder,
            )
        shutil.rmtree(staging_dir, ignore_errors=True)
        return ""

    def run(self) -> None:
        batch_id = f"gsheet_{datetime.now(VN_TZ).strftime('%Y%m%d_%H%M%S')}"
        total_rows = len(self.rows)
        stats: Dict[str, Any] = {
            "batch_id": batch_id,
            "total": total_rows,
            "processed": 0,
            "created": 0,
            "published_live": 0,
            "push_suggested": 0,
            "dry_run": 0,
            "skipped": 0,
            "skipped_scanned": 0,
            "skipped_inbox": 0,
            "skipped_live_dup": 0,
            "errors": 0,
            "uploaded_images": 0,
            "uploaded_bytes": 0,
            "storage_used_bytes": 0,
            "stopped_reason": "",
        }
        fb: Optional[FirebaseRestClient] = None
        owns_fb = False
        drive_http: Optional[httpx.Client] = None
        prefetch_pool: Optional[ThreadPoolExecutor] = None
        prefetch_futures: Dict[str, Tuple[Future[Tuple[List[Path], int, int]], Path, bool]] = {}
        live_apartments: List[Dict[str, Any]] = []
        live_by_id: Dict[str, Dict[str, Any]] = {}
        inbox_items_cache: List[Dict[str, Any]] = []
        inbox_by_id: Dict[str, Dict[str, Any]] = {}
        published_live_ids: List[str] = []
        storage_used_bytes = 0
        max_storage_bytes = (
            int(self.cfg.max_storage_mb) * 1024 * 1024
            if int(self.cfg.max_storage_mb or 0) > 0
            else 0
        )
        limit_label = format_storage_limit_mb(self.cfg.max_storage_mb)

        try:
            if not self.opts.dry_run:
                self.status_changed.emit("Đang kết nối Firebase, kiểm tra dung lượng & đồng bộ cache...")
                if self._injected_fb is not None:
                    fb = self._injected_fb
                else:
                    fb = FirebaseRestClient(
                        self.cfg.service_account_path, self.cfg.storage_bucket
                    )
                    owns_fb = True
                fb.test_connection()
                self._log(
                    "ok",
                    f"Firebase sẵn sàng ({fb.project_id} · bucket {fb.bucket_name}).",
                )

                def _load_live_cache() -> Tuple[List[Dict[str, Any]], int]:
                    if self.cfg.use_local_delta_cache:
                        rows_l, meta_l = fb.sync_live_cache(
                            self.local_db,
                            full_refresh_hours=self.cfg.cache_full_refresh_hours,
                            limit=6000,
                        )
                        return rows_l, int(meta_l.get("saved", 0))
                    return fb.list_live_apartments_lite(limit=6000, include_images=False), 0

                def _load_inbox_cache() -> Tuple[List[Dict[str, Any]], int]:
                    if self.cfg.use_local_delta_cache:
                        rows_i, meta_i = fb.sync_inbox_cache(
                            self.local_db,
                            full_refresh_hours=self.cfg.cache_full_refresh_hours,
                            limit=2000,
                        )
                        return rows_i, int(meta_i.get("saved", 0))
                    return fb.list_drafts(limit=2000), 0

                with ThreadPoolExecutor(max_workers=3) as init_pool:
                    fut_storage = init_pool.submit(fb.list_storage_objects)
                    fut_live = init_pool.submit(_load_live_cache)
                    fut_inbox = init_pool.submit(_load_inbox_cache)

                    objs = fut_storage.result()
                    storage_used_bytes = sum(int(o.get("size") or 0) for o in objs)
                    stats["storage_used_bytes"] = storage_used_bytes
                    self.stats_updated.emit(dict(stats))

                    if max_storage_bytes > 0 and storage_used_bytes >= max_storage_bytes:
                        raise RuntimeError(
                            f"Dung lượng ảnh nháp ({format_bytes(storage_used_bytes)}) đã đạt giới hạn {limit_label}."
                        )

                    try:
                        live_apartments, saved_live = fut_live.result()
                        inbox_items_cache, saved_inbox = fut_inbox.result()
                        if self.cfg.use_local_delta_cache:
                            saved_r = saved_live + saved_inbox
                            self._log(
                                "info",
                                f"Đã nạp {len(live_apartments)} căn live + {len(inbox_items_cache)} nháp "
                                f"(tiết kiệm ~{saved_r:,} reads).",
                            )
                        live_by_id = {
                            str(a.get("id") or ""): a for a in live_apartments if a.get("id")
                        }
                        inbox_by_id = {
                            str(d.get("id") or ""): d for d in inbox_items_cache if d.get("id")
                        }
                    except Exception as exc:
                        self._log("warn", f"Không nạp hết cache chống trùng ({exc}) — tiếp tục quét.")

                self.local_db.start_batch(
                    batch_id,
                    f"google_sheets_{self.opts.publish_mode}",
                    {
                        "total_selected": total_rows,
                        "publish_mode": self.opts.publish_mode,
                        "skip_no_images": self.opts.skip_no_images,
                        "skip_sale_prices": self.opts.skip_sale_prices,
                        "check_date_from": self.opts.check_date_from,
                        "check_date_to": self.opts.check_date_to,
                        "availability_checked_at": self.opts.default_verify_date or today_vietnam_iso(),
                    },
                )
            else:
                live_apartments = self.local_db.get_all_live_cache()
                live_by_id = {
                    str(a.get("id") or ""): a for a in live_apartments if a.get("id")
                }
                inbox_items_cache = self.local_db.get_all_inbox_cache()
                inbox_by_id = {
                    str(d.get("id") or ""): d for d in inbox_items_cache if d.get("id")
                }
                self._log(
                    "warn",
                    "Chế độ CHẠY THỬ (Dry-run): chỉ kiểm tra tách dữ liệu & chống trùng, KHÔNG tải ảnh & KHÔNG ghi Firebase.",
                )

            live_index = LiveDuplicateIndex(live_apartments)

            drive_http = httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(20.0, connect=10.0),
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=10),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            )

            def _fetch_row_drive(
                target_row: SheetApartmentRow,
                target_dir: Path,
                *,
                emit_progress: bool = False,
            ) -> Tuple[List[Path], int, int]:
                if not target_row.image_link or self._stop_event.is_set():
                    return [], 0, 0
                entries, skipped_v = list_drive_folder_images(
                    target_row.image_link, client=drive_http
                )
                if not entries or self._stop_event.is_set():
                    return [], skipped_v, 0
                if target_dir.exists():
                    shutil.rmtree(target_dir, ignore_errors=True)
                prog_cb = (
                    (
                        lambda done, tot: self.row_status_updated.emit(
                            target_row.dedupe_key, "running", f"Tải ảnh {done}/{tot}..."
                        )
                    )
                    if emit_progress
                    else None
                )
                files, failed_cnt = download_drive_images(
                    entries,
                    target_dir,
                    max_images=self.cfg.max_images,
                    max_width=self.cfg.max_image_width,
                    max_workers=6,
                    client=drive_http,
                    stop_event=self._stop_event,
                    on_progress=prog_cb,
                )
                return files, skipped_v, failed_cnt

            def _should_prefetch(cand_row: SheetApartmentRow) -> bool:
                if not cand_row.image_link:
                    return False
                if self.opts.skip_sale_prices and cand_row.is_sale_price:
                    return False
                if (self.opts.check_date_from or self.opts.check_date_to) and not matches_check_date_range(
                    cand_row.check_date_iso, self.opts.check_date_from, self.opts.check_date_to
                ):
                    return False
                if not self.opts.ignore_local_history and self.local_db.is_scanned_done(cand_row.dedupe_key):
                    return False
                if not self.opts.overwrite_existing and cand_row.dedupe_key in inbox_by_id:
                    return False
                return True

            def _discard_prefetch(dkey: str) -> None:
                item = prefetch_futures.pop(dkey, None)
                if item is None:
                    return
                fut, p_dir, p_uses_media = item
                try:
                    fut.result()
                except Exception:
                    pass
                self._cleanup_staging(p_dir, p_uses_media, batch_id, dkey, "delete")

            if not self.opts.dry_run and total_rows > 1:
                prefetch_pool = ThreadPoolExecutor(max_workers=2)

            for idx, row in enumerate(self.rows, start=1):
                if not self._wait_if_paused():
                    break

                # Xếp hàng tải trước tối đa 2 căn kế tiếp khi xử lý căn hiện tại
                if prefetch_pool is not None and not self._stop_event.is_set() and self._pause_event.is_set():
                    for look_row in self.rows[idx : idx + 3]:
                        if len(prefetch_futures) >= 2:
                            break
                        if look_row.dedupe_key not in prefetch_futures and _should_prefetch(look_row):
                            p_dir, p_uses = self._staging_dir_for(look_row.dedupe_key)
                            prefetch_futures[look_row.dedupe_key] = (
                                prefetch_pool.submit(_fetch_row_drive, look_row, p_dir),
                                p_dir,
                                p_uses,
                            )

                label = f"[{row.source_code or f'Dòng {row.row_number}'}] {row.project}"
                self.status_changed.emit(f"({idx}/{total_rows}) Đang xử lý {label}...")
                self.row_status_updated.emit(row.dedupe_key, "running", "Đang xử lý...")

                staging_dir, uses_media_dir = self._staging_dir_for(row.dedupe_key)
                try:
                    # 1. Kiểm tra đã quét xong trước đó & khoảng ngày check
                    if not self.opts.ignore_local_history and self.local_db.is_scanned_done(row.dedupe_key):
                        _discard_prefetch(row.dedupe_key)
                        prev = self.local_db.get_scanned(row.dedupe_key) or {}
                        st_prev = prev.get("status") or "uploaded"
                        stats["skipped"] += 1
                        stats["skipped_scanned"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", f"Đã sync ({st_prev})")
                        self._log("skip", f"{label} — đã có trong lịch sử SQLite ({st_prev}).")
                        self.stats_updated.emit(dict(stats))
                        continue

                    if (self.opts.check_date_from or self.opts.check_date_to) and not matches_check_date_range(
                        row.check_date_iso, self.opts.check_date_from, self.opts.check_date_to
                    ):
                        _discard_prefetch(row.dedupe_key)
                        stats["skipped"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", "Ngoài khoảng ngày check")
                        self._log(
                            "skip",
                            f"{label} — ngày check ({row.check_date_iso or 'trống'}) nằm ngoài khoảng lọc.",
                        )
                        self.stats_updated.emit(dict(stats))
                        continue

                    if (
                        not self.opts.dry_run
                        and not self.opts.overwrite_existing
                        and row.dedupe_key in inbox_by_id
                    ):
                        _discard_prefetch(row.dedupe_key)
                        stats["skipped"] += 1
                        stats["skipped_inbox"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", "Đã có trong Hộp thư nháp")
                        self._log("skip", f"{label} — đã tồn tại trong Hộp thư nháp.")
                        self.stats_updated.emit(dict(stats))
                        continue

                    # 2. Chuyển đổi sang schema Website
                    apt, parse_conf, missing_fields, raw_text = row_to_apartment_dict(
                        row,
                        default_phone=self.opts.default_phone,
                        default_verify_date=self.opts.default_verify_date,
                    )

                    if self.opts.skip_sale_prices and row.is_sale_price:
                        _discard_prefetch(row.dedupe_key)
                        stats["skipped"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", "Bỏ qua (Giá bán)")
                        self._log("skip", f"{label} — bỏ qua vì là giá bán ({row.price_vnd_raw}).")
                        self.stats_updated.emit(dict(stats))
                        continue

                    if self.opts.skip_no_images and not row.image_link:
                        _discard_prefetch(row.dedupe_key)
                        stats["skipped"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", "Không có link ảnh")
                        self._log("skip", f"{label} — bỏ qua vì không có đường dẫn ảnh.")
                        self.stats_updated.emit(dict(stats))
                        continue

                    # 3. Kiểm tra trùng trên Website & Inbox
                    dup_warnings = find_live_duplicates(
                        apt, live_apartments, max_results=3, index=live_index
                    )
                    if not self.opts.dry_run and not self.opts.overwrite_existing and inbox_items_cache:
                        inbox_hit = find_inbox_room_duplicate(apt, inbox_items_cache)
                        if inbox_hit and inbox_hit.get("id") != row.dedupe_key:
                            _discard_prefetch(row.dedupe_key)
                            stats["skipped"] += 1
                            stats["skipped_inbox"] += 1
                            stats["processed"] += 1
                            self.row_status_updated.emit(row.dedupe_key, "skipped", "Trùng phòng trong Inbox")
                            self._log("skip", f"{label} — trùng phòng trong Hộp thư nháp ({inbox_hit.get('id')}).")
                            self.stats_updated.emit(dict(stats))
                            continue

                    if dup_warnings:
                        top_dup = dup_warnings[0]
                        should_skip_dup = (
                            (self.cfg.duplicate_policy == "skip_high" and top_dup["confidence"] == "high")
                            or (self.cfg.duplicate_policy == "skip_any")
                        )
                        if should_skip_dup:
                            _discard_prefetch(row.dedupe_key)
                            stats["skipped"] += 1
                            stats["skipped_live_dup"] += 1
                            stats["processed"] += 1
                            self.row_status_updated.emit(
                                row.dedupe_key, "skipped", f"Trùng web ({top_dup.get('sourceCode')})"
                            )
                            self._log("skip", f"{label} — trùng căn trên web: {top_dup.get('reason')}.")
                            self.stats_updated.emit(dict(stats))
                            continue

                    if self.opts.dry_run:
                        stats["dry_run"] += 1
                        stats["processed"] += 1
                        dup_note = f" | Cảnh báo trùng: {dup_warnings[0]['reason']}" if dup_warnings else ""
                        self.row_status_updated.emit(
                            row.dedupe_key,
                            "dry_ok",
                            f"Dry-run OK ({apt['district']}, {apt['price']:g}tr, {parse_conf}%){dup_note}",
                        )
                        self._log(
                            "info",
                            f"[DRY-RUN] {label} → {apt['district']} · {apt['roomType']} · {apt['area']}m² · {apt['price']}tr (đủ {parse_conf}%){dup_note}",
                        )
                        self.stats_updated.emit(dict(stats))
                        continue

                    # 4. Tải ảnh từ Google Drive (ưu tiên lấy kết quả đã tải trước nếu có)
                    assert fb is not None
                    img_files: List[Path] = []
                    skipped_videos = 0
                    dl_failed = 0
                    prefetched = prefetch_futures.pop(row.dedupe_key, None)
                    if prefetched is not None:
                        fut, p_dir, p_uses = prefetched
                        staging_dir, uses_media_dir = p_dir, p_uses
                        if not fut.done():
                            self.row_status_updated.emit(
                                row.dedupe_key, "running", "Đang chờ ảnh Drive..."
                            )
                        img_files, skipped_videos, dl_failed = fut.result()
                    elif row.image_link:
                        self.row_status_updated.emit(
                            row.dedupe_key, "running", "Đang đọc & tải ảnh Drive..."
                        )
                        img_files, skipped_videos, dl_failed = _fetch_row_drive(
                            row, staging_dir, emit_progress=True
                        )
                    if dl_failed > 0:
                        self._log("warn", f"{label} — {dl_failed} ảnh Drive tải lỗi hoặc hỏng.")

                    if self._stop_event.is_set():
                        self._cleanup_staging(staging_dir, uses_media_dir, batch_id, row.dedupe_key, "delete")
                        break

                    if self.opts.skip_no_images and not img_files:
                        self._cleanup_staging(staging_dir, uses_media_dir, batch_id, row.dedupe_key, "delete")
                        stats["skipped"] += 1
                        stats["processed"] += 1
                        self.row_status_updated.emit(row.dedupe_key, "skipped", "Không tải được ảnh")
                        self._log("warn", f"{label} — không tải được ảnh hợp lệ từ Drive, bỏ qua.")
                        self.stats_updated.emit(dict(stats))
                        continue

                    # 5. Vân tay ảnh 3 lớp (UUID + SHA-256 + dHash) & đối chiếu trùng ảnh
                    fp_dicts: List[Dict[str, Any]] = []
                    if img_files:
                        fp_objs = compute_staged_fingerprints(img_files)
                        fp_dicts = [
                            {
                                "orig_name": fp.orig_name,
                                "canonical_name": fp.canonical_name,
                                "sha256": fp.sha256,
                                "dhash": fp.dhash,
                                "file_size": fp.file_size,
                            }
                            for fp in fp_objs
                        ]

                    img_matches = (
                        self.local_db.find_image_fingerprint_matches(
                            fp_dicts,
                            exclude_dedupe_key=row.dedupe_key,
                            min_matches=self.cfg.image_dup_min_matches,
                            max_dhash_dist=self.cfg.image_dhash_max_dist,
                        )
                        if fp_dicts
                        else []
                    )
                    top_img_match = img_matches[0] if img_matches else None
                    image_match_count = int(top_img_match["matched_count"]) if top_img_match else 0
                    image_match_reasons = list(top_img_match["reasons"]) if top_img_match else []
                    matched_source_draft_id = str(top_img_match["draft_id"]) if top_img_match else ""
                    matched_live_id = ""

                    if top_img_match:
                        linked_id = str(top_img_match.get("apartment_id") or "").strip()
                        if not linked_id and matched_source_draft_id in inbox_by_id:
                            linked_id = str(
                                inbox_by_id[matched_source_draft_id].get("publishedApartmentId") or ""
                            ).strip()
                        if not linked_id and dup_warnings:
                            top_code = re.sub(r"\s+", "", fold_vi(str(dup_warnings[0].get("sourceCode") or "")))
                            my_code = re.sub(r"\s+", "", fold_vi(str(apt.get("sourceCode") or "")))
                            if my_code and top_code and my_code == top_code:
                                linked_id = str(dup_warnings[0].get("id") or "").strip()
                        matched_live_id = linked_id

                        live_hit = live_by_id.get(linked_id) if linked_id else None
                        img_reason_str = (
                            f"Trùng {image_match_count}/{top_img_match['total_input']} ảnh với dữ liệu tool đã quét "
                            f"({', '.join(image_match_reasons)})"
                        )
                        if live_hit:
                            _wdt, w_fresh = get_live_apartment_freshness(live_hit)
                            pub_n = live_hit.get("publicNumber")
                            img_warn: Dict[str, Any] = {
                                "id": linked_id,
                                "publicNumber": int(pub_n) if isinstance(pub_n, (int, float)) and pub_n > 0 else None,
                                "sourceCode": str(live_hit.get("sourceCode") or top_img_match.get("source_code") or ""),
                                "title": str(live_hit.get("title") or top_img_match.get("title") or "")[:160],
                                "price": float(live_hit.get("price") or 0),
                                "area": float(live_hit.get("area") or 0),
                                "roomType": str(live_hit.get("roomType") or ""),
                                "landlordPhoneNumber": str(live_hit.get("landlordPhoneNumber") or "").strip(),
                                "webFreshnessStr": w_fresh,
                                "imageMatchCount": image_match_count,
                                "source": "tool_image",
                                "confidence": "high",
                                "exactPushEligible": True,
                                "reason": img_reason_str,
                            }
                        else:
                            prev_draft = inbox_by_id.get(matched_source_draft_id) or {}
                            prev_apt = prev_draft.get("apartment") or {}
                            img_warn = {
                                "id": matched_source_draft_id or str(top_img_match["dedupe_key"]),
                                "publicNumber": None,
                                "sourceCode": str(prev_apt.get("sourceCode") or top_img_match.get("source_code") or ""),
                                "title": str(prev_apt.get("title") or top_img_match.get("title") or "")[:160],
                                "price": float(prev_apt.get("price") or 0),
                                "area": float(prev_apt.get("area") or 0),
                                "roomType": str(prev_apt.get("roomType") or ""),
                                "landlordPhoneNumber": str(prev_apt.get("landlordPhoneNumber") or "").strip(),
                                "imageMatchCount": image_match_count,
                                "source": "tool_image",
                                "confidence": "high",
                                "exactPushEligible": False,
                                "reason": img_reason_str,
                            }
                        dup_warnings = [img_warn, *[w for w in dup_warnings if w.get("id") != img_warn["id"]]][:3]

                        if self.opts.publish_mode == "draft":
                            action = self.cfg.image_dup_action
                            prev_is_pending = (
                                matched_source_draft_id in inbox_by_id
                                and inbox_by_id[matched_source_draft_id].get("reviewStatus") == "pending"
                                and not live_hit
                            )
                            if action == "skip_pending_suggest_live" and prev_is_pending:
                                self._cleanup_staging(
                                    staging_dir,
                                    uses_media_dir,
                                    batch_id,
                                    row.dedupe_key,
                                    "delete" if self.cfg.media_mode == "delete" else "move",
                                    subfolder="_skipped",
                                )
                                self.local_db.upsert_scanned(
                                    dedupe_key=row.dedupe_key,
                                    batch_id=batch_id,
                                    status="exists_in_inbox",
                                    source_code=apt["sourceCode"],
                                    room_name=apt["roomName"],
                                    title=apt["title"],
                                    address=apt["address"],
                                    district=apt["district"],
                                    price=apt["price"],
                                    area=apt["area"],
                                    room_type=apt["roomType"],
                                    phone=apt["landlordPhoneNumber"],
                                    source_posted_at=row.check_date_iso,
                                    duplicate_info=img_reason_str,
                                )
                                stats["skipped"] += 1
                                stats["skipped_inbox"] += 1
                                stats["processed"] += 1
                                self.row_status_updated.emit(
                                    row.dedupe_key,
                                    "skipped",
                                    f"Trùng {image_match_count} ảnh với nháp chờ duyệt",
                                )
                                self._log(
                                    "skip",
                                    f"{label} — trùng {image_match_count} ảnh với nháp chờ duyệt ({matched_source_draft_id}), bỏ qua (0 MB).",
                                )
                                self.stats_updated.emit(dict(stats))
                                continue

                            if action in ("push_suggestion", "skip_pending_suggest_live"):
                                self._cleanup_staging(
                                    staging_dir,
                                    uses_media_dir,
                                    batch_id,
                                    row.dedupe_key,
                                    "delete" if self.cfg.media_mode == "delete" else "move",
                                    subfolder="_skipped",
                                )
                                now_iso = datetime.now(timezone.utc).isoformat()
                                sug_doc = {
                                    "id": row.dedupe_key,
                                    "dedupeKey": row.dedupe_key,
                                    "sourceApp": "google-sheets",
                                    "entryType": "push_suggestion",
                                    "createdByTool": f"TPSourceSync/{APP_VERSION}",
                                    "syncBatchId": batch_id,
                                    "sourcePostedAt": row.check_date_iso,
                                    "cardSummary": (
                                        f"Google Sheets · {row.sheet_name} #R{row.row_number} | "
                                        f"{row.source_code} | {row.project}"
                                    ),
                                    "rawText": raw_text,
                                    "parseConfidence": parse_conf,
                                    "missingFields": missing_fields,
                                    "expectedMediaCount": len(img_files),
                                    "downloadedImageCount": len(img_files),
                                    "uploadedImageCount": 0,
                                    "uploadedBytes": 0,
                                    "skippedVideoCount": skipped_videos,
                                    "truncatedImageCount": 0,
                                    "storagePaths": [],
                                    "duplicateWarnings": dup_warnings,
                                    "imageMatchCount": image_match_count,
                                    "imageMatchReasons": image_match_reasons,
                                    "matchedSourceDraftId": matched_source_draft_id,
                                    "matchedLiveApartmentId": matched_live_id,
                                    "apartment": {
                                        **apt,
                                        "imageUrls": [],
                                    },
                                    "reviewStatus": "pending",
                                    "createdAt": now_iso,
                                    "updatedAt": now_iso,
                                }
                                fb.create_or_set_doc(
                                    DRAFT_COLLECTION,
                                    row.dedupe_key,
                                    sug_doc,
                                    overwrite=True,
                                )
                                inbox_items_cache.append(sug_doc)
                                inbox_by_id[row.dedupe_key] = sug_doc
                                try:
                                    self.local_db.upsert_inbox_cache([sug_doc])
                                except Exception:
                                    pass
                                self.local_db.upsert_scanned(
                                    dedupe_key=row.dedupe_key,
                                    batch_id=batch_id,
                                    status="push_suggested",
                                    source_code=apt["sourceCode"],
                                    room_name=apt["roomName"],
                                    title=apt["title"],
                                    address=apt["address"],
                                    district=apt["district"],
                                    price=apt["price"],
                                    area=apt["area"],
                                    room_type=apt["roomType"],
                                    phone=apt["landlordPhoneNumber"],
                                    source_posted_at=row.check_date_iso,
                                    draft_id=row.dedupe_key,
                                    duplicate_info=img_reason_str,
                                )
                                stats["push_suggested"] += 1
                                stats["processed"] += 1
                                self.row_status_updated.emit(
                                    row.dedupe_key,
                                    "done",
                                    f"Gợi ý Push (trùng {image_match_count} ảnh · 0 MB)",
                                )
                                self._log(
                                    "ok",
                                    f"🔔 GỢI Ý PUSH (0 MB): {label} — {img_reason_str}.",
                                )
                                self.stats_updated.emit(dict(stats))
                                continue

                            self._log("warn", f"{label} — cảnh báo trùng ảnh: {img_reason_str}")

                    # 6. Tối ưu WebP/JPEG + kiểm tra quota + upload Storage
                    uploaded_urls: List[str] = []
                    storage_paths: List[str] = []
                    uploaded_bytes = 0
                    truncated_count = 0

                    if img_files:
                        self.row_status_updated.emit(
                            row.dedupe_key, "running", f"Nén & upload {len(img_files)} ảnh..."
                        )
                        optimized, truncated_count, _failed = optimize_staged_images(
                            img_files,
                            max_images=self.cfg.max_images,
                            max_width=self.cfg.max_image_width,
                            jpeg_quality=self.cfg.jpeg_quality,
                            image_format=self.cfg.image_format,
                            webp_quality=self.cfg.webp_quality,
                        )
                        est_bytes = sum(len(o.data) for o in optimized)
                        if max_storage_bytes > 0 and storage_used_bytes + est_bytes > max_storage_bytes:
                            self._cleanup_staging(staging_dir, uses_media_dir, batch_id, row.dedupe_key, "delete")
                            self._stop_event.set()
                            stats["stopped_reason"] = f"Sắp vượt giới hạn dung lượng {limit_label}"
                            self._log("warn", f"Dừng an toàn: {stats['stopped_reason']}.")
                            break

                        storage_prefix = (
                            "apartments/sheets"
                            if self.opts.publish_mode == "direct_live"
                            else "apartments/draft-inbox"
                        )
                        upload_items = [
                            (
                                f"{storage_prefix}/{row.dedupe_key}-{i_img:02d}-{uuid.uuid4().hex[:8]}.{opt.ext}",
                                opt.data,
                                opt.content_type,
                            )
                            for i_img, opt in enumerate(optimized, start=1)
                        ]
                        uploaded_urls, storage_paths, uploaded_bytes = upload_images_parallel(
                            fb, upload_items, max_workers=5
                        )

                    # 7. Lưu Firestore (Hộp thư nháp hoặc Đăng thẳng lên Website)
                    now_iso = datetime.now(timezone.utc).isoformat()
                    linked_apt_id = ""
                    if self.opts.publish_mode == "direct_live":
                        self.row_status_updated.emit(
                            row.dedupe_key, "running", "Đang đăng thẳng lên Website..."
                        )
                        live_payload = {**apt, "imageUrls": uploaded_urls}
                        try:
                            apt_id, pub_num = fb.create_live_apartment_direct(
                                live_payload,
                                web_base_url=self.cfg.web_base_url,
                                revalidate_secret=self.cfg.revalidate_secret,
                                skip_revalidate=True,
                            )
                        except Exception:
                            for p in storage_paths:
                                try:
                                    fb.delete_storage_object(p)
                                except Exception:
                                    pass
                            raise

                        linked_apt_id = apt_id
                        published_live_ids.append(apt_id)
                        live_row = {
                            "id": apt_id,
                            "publicNumber": pub_num,
                            "title": apt["title"],
                            "address": apt["address"],
                            "district": apt["district"],
                            "sourceCode": apt["sourceCode"],
                            "price": apt["price"],
                            "area": apt["area"],
                            "roomType": apt["roomType"],
                            "category": apt["category"],
                            "status": apt["status"],
                            "submissionStatus": "published",
                            "availabilityCheckedAt": apt["availabilityCheckedAt"],
                            "landlordPhoneNumber": apt["landlordPhoneNumber"],
                            "details": apt["details"],
                            "createdAt": now_iso,
                            "updatedAt": now_iso,
                        }
                        live_apartments.append(live_row)
                        live_by_id[apt_id] = live_row
                        live_index.add(live_row)
                        try:
                            self.local_db.upsert_live_cache([live_row])
                        except Exception:
                            pass

                        self.local_db.upsert_scanned(
                            dedupe_key=row.dedupe_key,
                            batch_id=batch_id,
                            status="published_live",
                            source_code=apt["sourceCode"],
                            room_name=apt["roomName"],
                            title=apt["title"],
                            address=apt["address"],
                            district=apt["district"],
                            price=apt["price"],
                            area=apt["area"],
                            room_type=apt["roomType"],
                            phone=apt["landlordPhoneNumber"],
                            source_posted_at=row.check_date_iso,
                            draft_id=apt_id,
                            image_count=len(uploaded_urls),
                            uploaded_bytes=uploaded_bytes,
                            duplicate_info=f"HR-{pub_num:06d}",
                        )
                        stats["published_live"] += 1
                        stats["created"] += 1
                        hr_tag = f"HR-{pub_num:06d}"
                        self.row_status_updated.emit(
                            row.dedupe_key, "done", f"Đã đăng Web ({hr_tag} · {len(uploaded_urls)} ảnh)"
                        )
                        self._log(
                            "ok",
                            f"🌐 ĐÃ ĐĂNG LÊN WEB {hr_tag}: {label} ({apt['district']} · {apt['price']}tr · {len(uploaded_urls)} ảnh).",
                        )
                    else:
                        self.row_status_updated.emit(
                            row.dedupe_key, "running", "Đang lưu Hộp thư nháp..."
                        )
                        doc_data = {
                            "id": row.dedupe_key,
                            "dedupeKey": row.dedupe_key,
                            "sourceApp": "google-sheets",
                            "entryType": "draft",
                            "createdByTool": f"TPSourceSync/{APP_VERSION}",
                            "syncBatchId": batch_id,
                            "sourcePostedAt": row.check_date_iso,
                            "cardSummary": (
                                f"Google Sheets · {row.sheet_name} #R{row.row_number} | "
                                f"{row.source_code} | {row.project}"
                            ),
                            "rawText": raw_text,
                            "parseConfidence": parse_conf,
                            "missingFields": missing_fields,
                            "expectedMediaCount": len(img_files),
                            "downloadedImageCount": len(img_files),
                            "uploadedImageCount": len(uploaded_urls),
                            "uploadedBytes": uploaded_bytes,
                            "skippedVideoCount": skipped_videos,
                            "truncatedImageCount": truncated_count,
                            "storagePaths": storage_paths,
                            "duplicateWarnings": dup_warnings,
                            "imageMatchCount": image_match_count,
                            "imageMatchReasons": image_match_reasons,
                            "matchedSourceDraftId": matched_source_draft_id,
                            "matchedLiveApartmentId": matched_live_id,
                            "apartment": {
                                **apt,
                                "imageUrls": uploaded_urls,
                            },
                            "reviewStatus": "pending",
                            "createdAt": now_iso,
                            "updatedAt": now_iso,
                        }
                        try:
                            fb.create_or_set_doc(
                                DRAFT_COLLECTION,
                                row.dedupe_key,
                                doc_data,
                                overwrite=self.opts.overwrite_existing,
                            )
                        except Exception:
                            for p in storage_paths:
                                try:
                                    fb.delete_storage_object(p)
                                except Exception:
                                    pass
                            raise

                        inbox_items_cache.append(doc_data)
                        inbox_by_id[row.dedupe_key] = doc_data
                        try:
                            self.local_db.upsert_inbox_cache([doc_data])
                        except Exception:
                            pass

                        self.local_db.upsert_scanned(
                            dedupe_key=row.dedupe_key,
                            batch_id=batch_id,
                            status="uploaded",
                            source_code=apt["sourceCode"],
                            room_name=apt["roomName"],
                            title=apt["title"],
                            address=apt["address"],
                            district=apt["district"],
                            price=apt["price"],
                            area=apt["area"],
                            room_type=apt["roomType"],
                            phone=apt["landlordPhoneNumber"],
                            source_posted_at=row.check_date_iso,
                            draft_id=row.dedupe_key,
                            image_count=len(uploaded_urls),
                            uploaded_bytes=uploaded_bytes,
                        )
                        stats["created"] += 1
                        self.row_status_updated.emit(
                            row.dedupe_key,
                            "done",
                            f"Đã tạo nháp ({len(uploaded_urls)} ảnh · {format_bytes(uploaded_bytes)})",
                        )
                        self._log(
                            "ok",
                            f"📥 Đã tạo nháp: {label} ({apt['district']} · {apt['price']}tr · {len(uploaded_urls)} ảnh).",
                        )

                    if fp_dicts:
                        try:
                            self.local_db.save_media_fingerprints(
                                dedupe_key=row.dedupe_key,
                                draft_id=row.dedupe_key,
                                source_code=apt["sourceCode"],
                                room_name=apt["roomName"],
                                title=apt["title"],
                                fingerprints=fp_dicts,
                                apartment_id=linked_apt_id,
                            )
                        except Exception:
                            pass

                    self._cleanup_staging(
                        staging_dir,
                        uses_media_dir,
                        batch_id,
                        row.dedupe_key,
                        self.cfg.media_mode,
                    )

                    storage_used_bytes += uploaded_bytes
                    stats["uploaded_images"] += len(uploaded_urls)
                    stats["uploaded_bytes"] += uploaded_bytes
                    stats["storage_used_bytes"] = storage_used_bytes
                    stats["processed"] += 1
                    self.stats_updated.emit(dict(stats))

                except Exception as row_exc:
                    self._cleanup_staging(staging_dir, uses_media_dir, batch_id, row.dedupe_key, "delete")
                    stats["errors"] += 1
                    stats["processed"] += 1
                    err_msg = str(row_exc)
                    self.row_status_updated.emit(row.dedupe_key, "error", f"Lỗi: {err_msg}")
                    self._log("err", f"{label} — lỗi: {err_msg}")
                    self.stats_updated.emit(dict(stats))

            if published_live_ids and fb is not None:
                fb.revalidate_apartments_batch(
                    published_live_ids,
                    self.cfg.web_base_url,
                    self.cfg.revalidate_secret,
                )

            if self._stop_event.is_set() and not stats["stopped_reason"]:
                stats["stopped_reason"] = "Người dùng đã dừng"

            if not self.opts.dry_run:
                self.local_db.finish_batch(
                    batch_id,
                    created_count=stats["created"],
                    skipped_scanned=stats["skipped_scanned"],
                    skipped_inbox=stats["skipped_inbox"],
                    skipped_live_dup=stats["skipped_live_dup"],
                    push_suggested_count=stats["push_suggested"],
                    uploaded_images=stats["uploaded_images"],
                    error_count=stats["errors"],
                    uploaded_bytes=stats["uploaded_bytes"],
                    status="stopped" if self._stop_event.is_set() else "completed",
                )
            self.status_changed.emit(
                f"Hoàn tất Google Sheets: {stats['created']} thành công, {stats['skipped']} bỏ qua, {stats['errors']} lỗi."
            )
            self.finished_summary.emit(stats)
        except Exception as exc:
            self._log("err", f"Lỗi nghiêm trọng: {exc}")
            self.fatal_error.emit(str(exc))
        finally:
            for dkey in list(prefetch_futures.keys()):
                _discard_prefetch(dkey)
            if prefetch_pool is not None:
                prefetch_pool.shutdown(wait=True)
            if drive_http is not None:
                drive_http.close()
            if owns_fb and fb is not None:
                fb.close()
