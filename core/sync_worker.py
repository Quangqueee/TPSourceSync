from __future__ import annotations

import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QThread, pyqtSignal

from .adb_client import AdbClient, get_clipboard_text, is_sentinel, set_clipboard_text
from .config import APP_VERSION, AppConfig
from .database import LocalDatabase
from .duplicate_checker import (
    evaluate_auto_push_eligibility,
    find_inbox_room_duplicate,
    find_live_duplicates,
)
from .firebase_client import (
    DRAFT_COLLECTION,
    FirebaseRestClient,
    format_bytes,
    upload_images_parallel,
)
from .media_manager import (
    compute_staged_fingerprints,
    drain_late_files,
    finalize_staged_media,
    optimize_staged_images,
    wait_and_stage_media,
    wait_dir_quiet,
)
from .parser import (
    ListCard,
    VN_TZ,
    extract_list_cards,
    extract_posted_date_iso,
    find_detail_screen_elements,
    fold_vi,
    format_source_code,
    format_storage_limit_mb,
    is_bare_room_or_floor_label,
    is_date_in_range,
    normalize_phone_list,
    parse_tp_source_raw_text,
    sanitize_display_address,
    today_vietnam_iso,
)


def _canonical_phone_set(raw: str = "") -> set[str]:
    norm = normalize_phone_list(raw)
    if not norm:
        return set()
    return {p.strip() for p in norm.split(",") if p.strip()}


class _CardOpenMismatchError(RuntimeError):
    """Ném ra khi chưa vào đúng màn hình chi tiết của thẻ vừa bấm (có thể thử bấm lại)."""


def _format_match_label(m: Dict[str, Any]) -> str:
    code = str(m.get("sourceCode") or "").strip() or m.get("id", "")
    pub = m.get("publicNumber")
    hr = f" (Web: HR-{int(pub):06d})" if pub else ""
    return f"Mã nội bộ {code}{hr}"


@dataclass
class SyncJobOptions:
    mode: str = "list"  # "list" | "single"
    source_tab: str = "chdv"  # "chdv" | "8s" | "yeu thich" | "keep"
    use_native_filter: bool = True
    limit: int = 10
    max_scrolls: int = 0  # 0 = không giới hạn lượt cuộn (chạy tới khi đủ số căn hoặc hết danh sách)
    stop_after_seen: int = 10
    districts: List[str] = field(default_factory=list)
    room_labels: List[str] = field(default_factory=list)
    price_from: Optional[float] = None
    price_to: Optional[float] = None
    use_date_range: bool = False
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    use_source_posted_date: bool = True
    availability_checked_at: str = ""
    dry_run: bool = False
    ignore_local_history: bool = False
    overwrite_existing: bool = False


class SyncWorker(QThread):
    log_emitted = pyqtSignal(str, str)  # (level, message)
    status_changed = pyqtSignal(str)
    stats_updated = pyqtSignal(dict)
    current_item_updated = pyqtSignal(dict)
    finished_summary = pyqtSignal(dict)
    fatal_error = pyqtSignal(str)

    def __init__(
        self,
        config: AppConfig,
        options: SyncJobOptions,
        db: LocalDatabase,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config
        self.opts = options
        self.local_db = db
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.clear()
            self._log("warn", "Đã tạm dừng — bấm Tiếp tục để chạy tiếp.")
            self.status_changed.emit("Đang tạm dừng...")
        else:
            self._pause_event.set()
            self._log("info", "Tiếp tục đồng bộ...")

    def _wait_if_paused(self) -> bool:
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return False
            time.sleep(0.15)
        return not self._stop_event.is_set()

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self._stop_event.is_set():
                return
            self._wait_if_paused()
            time.sleep(min(0.15, max(0.0, end - time.time())))

    def _log(self, level: str, msg: str) -> None:
        self.log_emitted.emit(level, msg)

    def _matches_district(self, district: str) -> bool:
        if not self.opts.districts:
            return True
        target = fold_vi(district)
        if not target:
            return False
        return any(fold_vi(d) in target for d in self.opts.districts)

    def _matches_room_and_price(self, room_type: str, price: float) -> bool:
        if self.opts.room_labels:
            # Map TP Source filter label -> internal roomType
            label_to_type = {
                "studio": "studio",
                "1n1k": "1n1k",
                "2n1k": "2n1k",
                "3n1k": "3n1k",
                "gac xep": "duplex",
                "1n1b": "1n1k",
                "khac": "other",
            }
            wanted_types = {
                label_to_type.get(fold_vi(lbl).strip(), fold_vi(lbl).strip())
                for lbl in self.opts.room_labels
            }
            if room_type and room_type not in wanted_types:
                return False
        if self.opts.price_from is not None and price > 0 and price < float(self.opts.price_from):
            return False
        if self.opts.price_to is not None and price > 0 and price > float(self.opts.price_to):
            return False
        return True

    @staticmethod
    def _detail_matches_card(detail_el, card_hint: Optional[ListCard]) -> bool:
        if not card_hint:
            return True

        def _norm_room(val: str) -> str:
            s = fold_vi(val).replace(" ", "")
            s = re.sub(r"^(?:phong|p\.?)", "", s)
            return s.strip(" ,;:-")

        if card_hint.room_name and detail_el.first_room_text:
            r1 = _norm_room(card_hint.room_name)
            r2 = _norm_room(detail_el.first_room_text)
            if r1 and r2 and r1 != r2 and r1 not in r2 and r2 not in r1:
                return False

        # Khi TP Source ẩn địa chỉ trên thẻ danh sách, dòng tiêu đề chỉ là tên phòng / tầng
        # (VD: '503', '302', '402', 'Tầng 5') trong khi header chi tiết hiện địa chỉ đường thật.
        # Khi đó tin vào khớp tên phòng ở trên + kiểm tra chéo Mã nguồn/Phòng lúc copy clipboard.
        if is_bare_room_or_floor_label(card_hint.title, card_hint.room_name):
            return True

        # Thẻ danh sách TP Source thường che số nhà thành '?' (VD: '? NGÕ 184 HOÀNG QUỐC VIỆT' vs '30 NGÕ 184 HOÀNG QUỐC VIỆT')
        # và header chi tiết có thể bị cắt đuôi '...' (VD: 'NGÕ 1194 ĐƯỜ...').
        raw_hdr = re.sub(r"[.…]+$", "", str(detail_el.header_title or "")).strip()
        raw_card = re.sub(r"[.…]+$", "", str(card_hint.title or "")).strip()
        hdr_norm = fold_vi(sanitize_display_address(raw_hdr, room_name=card_hint.room_name))
        card_norm = fold_vi(sanitize_display_address(raw_card, room_name=card_hint.room_name))
        if hdr_norm and card_norm:
            cmp_len = min(8, len(card_norm), len(hdr_norm))
            if cmp_len >= 4:
                if card_norm[:cmp_len] not in hdr_norm and hdr_norm[:cmp_len] not in card_norm:
                    return False
        return True

    def _try_auto_push_live(
        self,
        *,
        fb: FirebaseRestClient,
        match: Dict[str, Any],
        source_code: str,
        room_name: str,
        title: str,
        price: float,
        source_posted_at: str,
        batch_id: str,
    ) -> Tuple[bool, str]:
        """Thử đẩy căn trên website lên đầu nếu trùng CHẮC CHẮN và TP Source mới hơn web."""
        if not self.cfg.auto_push_on_dup:
            return False, "Tự động Push đang tắt trong Cài đặt"
        if not match.get("exactPushEligible"):
            return False, "Chưa đủ độ chắc chắn khớp duy nhất 1 phòng để tự Push"

        apt_id = str(match.get("id") or "")
        last_pushed = self.local_db.get_last_push_time(apt_id)
        ok, reason, _diff_h = evaluate_auto_push_eligibility(
            source_posted_at=source_posted_at,
            live_apt=match,
            cand_price=price,
            only_same_price=self.cfg.auto_push_only_same_price,
            min_age_hours=self.cfg.auto_push_min_age_hours,
            last_pushed_at=last_pushed,
            cooldown_hours=self.cfg.auto_push_cooldown_hours,
        )
        if not ok:
            return False, reason

        fb.push_apartment_to_top(
            apt_id,
            web_base_url=self.cfg.web_base_url,
            revalidate_secret=self.cfg.revalidate_secret,
        )
        self.local_db.record_push(
            apartment_id=apt_id,
            public_number=match.get("publicNumber"),
            source_code=source_code or str(match.get("sourceCode") or ""),
            room_name=room_name,
            title=title or str(match.get("title") or ""),
            source_posted_at=source_posted_at,
            web_date_before=str(match.get("webFreshnessStr") or ""),
            reason=reason,
            trigger_mode="auto",
            batch_id=batch_id,
        )
        return True, reason

    def run(self) -> None:
        batch_id = f"batch_{datetime.now(VN_TZ).strftime('%Y%m%d_%H%M%S')}"
        stats: Dict[str, Any] = {
            "batch_id": batch_id,
            "created": 0,
            "dry_run": 0,
            "skipped_scanned": 0,
            "skipped_inbox": 0,
            "skipped_live_dup": 0,
            "pushed_live": 0,
            "push_suggested": 0,
            "phone_updated": 0,
            "skipped_filter": 0,
            "errors": 0,
            "scrolls": 0,
            "uploaded_images": 0,
            "uploaded_bytes": 0,
            "storage_used_bytes": 0,
            "limit": self.opts.limit,
            "stopped_reason": "",
        }
        fb: Optional[FirebaseRestClient] = None
        prev_clip = get_clipboard_text()
        last_valid_clip = prev_clip.strip() if (prev_clip and not is_sentinel(prev_clip)) else ""
        live_apartments: List[Dict[str, Any]] = []
        live_by_id: Dict[str, Dict[str, Any]] = {}
        inbox_items_cache: List[Dict[str, Any]] = []
        inbox_by_id: Dict[str, Dict[str, Any]] = {}
        storage_used_bytes = 0
        max_storage_bytes = (
            int(self.cfg.max_storage_mb) * 1024 * 1024
            if int(self.cfg.max_storage_mb or 0) > 0
            else 0
        )
        limit_label = format_storage_limit_mb(self.cfg.max_storage_mb)

        try:
            self.status_changed.emit("Đang kết nối ADB tới LDPlayer 9...")
            adb = AdbClient(self.cfg.adb_path, self.cfg.device_serial)
            serial, w, h = adb.connect()
            self._log("info", f"Đã kết nối ADB: {serial} ({w}x{h}).")
            adb.ensure_target_app()
            self._log("ok", "Đã xác nhận đang mở đúng app TP Source.")

            if not self.opts.dry_run:
                if not Path(self.cfg.media_dir).is_dir():
                    raise RuntimeError(
                        f"Không tìm thấy thư mục ảnh LDPlayer: {self.cfg.media_dir}"
                    )
                self.status_changed.emit("Đang kết nối Firebase & kiểm tra dung lượng...")
                fb = FirebaseRestClient(
                    self.cfg.service_account_path, self.cfg.storage_bucket
                )
                fb.test_connection()
                self._log(
                    "ok",
                    f"Firebase sẵn sàng ({fb.project_id} · bucket {fb.bucket_name}).",
                )

                objs = fb.list_storage_objects()
                storage_used_bytes = sum(int(o["size"]) for o in objs)
                stats["storage_used_bytes"] = storage_used_bytes
                self.stats_updated.emit(dict(stats))
                self._log(
                    "info",
                    f"Storage nháp hiện tại: {format_bytes(storage_used_bytes)} / {limit_label} ({len(objs)} file · nén {self.cfg.image_format.upper()}).",
                )
                if max_storage_bytes > 0 and storage_used_bytes >= max_storage_bytes:
                    raise RuntimeError(
                        f"Dung lượng ảnh nháp ({format_bytes(storage_used_bytes)}) đã đạt giới hạn {limit_label}. "
                        f"Hãy dọn bớt trong tab Hộp thư nháp / Dung lượng hoặc tăng / tắt giới hạn ở Cài đặt."
                    )

                self.status_changed.emit("Đang nạp cache local & đồng bộ thay đổi mới (Delta Sync)...")
                learned_fee_rules: Dict[Tuple[str, str], str] = {}
                try:
                    learned_fee_rules = self.local_db.get_learned_fee_rules()
                except Exception:
                    learned_fee_rules = {}
                saved_reads_est = 0
                try:
                    if self.cfg.use_local_delta_cache:
                        live_apartments, live_meta = fb.sync_live_cache(
                            self.local_db,
                            full_refresh_hours=self.cfg.cache_full_refresh_hours,
                            limit=6000,
                        )
                        inbox_items_cache, inbox_meta = fb.sync_inbox_cache(
                            self.local_db,
                            full_refresh_hours=self.cfg.cache_full_refresh_hours,
                            limit=2000,
                        )
                        saved_reads_est = int(live_meta.get("saved", 0)) + int(inbox_meta.get("saved", 0))
                        mode_txt = (
                            f"live:{live_meta['mode']}(+{live_meta['fetched']}/{live_meta['reads']}r), "
                            f"inbox:{inbox_meta['mode']}(+{inbox_meta['fetched']}/{inbox_meta['reads']}r)"
                        )
                    else:
                        live_apartments = fb.list_live_apartments_lite(limit=6000, include_images=False)
                        inbox_items_cache = fb.list_drafts(limit=2000)
                        mode_txt = f"full ({fb.read_count}r)"

                    live_by_id = {str(a.get("id") or ""): a for a in live_apartments if a.get("id")}
                    inbox_by_id = {str(d.get("id") or ""): d for d in inbox_items_cache if d.get("id")}
                    # Liên kết tự động các bản nháp đã duyệt đăng với kho vân tay ảnh local
                    for d_item in inbox_items_cache:
                        pub_id = str(d_item.get("publishedApartmentId") or "").strip()
                        did = str(d_item.get("id") or "").strip()
                        if pub_id and did and d_item.get("reviewStatus") == "published":
                            self.local_db.link_fingerprint_apartment(did, pub_id)
                    fp_cnt = self.local_db.get_fingerprint_counts()
                    save_note = f" · tiết kiệm ~{saved_reads_est:,} reads!" if saved_reads_est > 0 else ""
                    self._log(
                        "info",
                        f"Đã nạp {len(live_apartments)} căn live + {len(inbox_items_cache)} nháp "
                        f"[{mode_txt}{save_note}] + {fp_cnt['images']} vân tay ảnh ({fp_cnt['apartments']} căn)"
                        + (f" + {len(learned_fee_rules)} quy tắc phí tự học." if learned_fee_rules else "."),
                    )
                except Exception as exc:
                    self._log(
                        "warn",
                        f"Không nạp hết cache web/inbox (chỉ check cơ bản): {exc}",
                    )
                stats["firestore_reads_saved"] = saved_reads_est

                self.local_db.start_batch(
                    batch_id,
                    self.opts.mode,
                    {
                        "limit": self.opts.limit,
                        "districts": self.opts.districts,
                        "date_from": self.opts.date_from.isoformat() if (self.opts.use_date_range and self.opts.date_from) else None,
                        "date_to": self.opts.date_to.isoformat() if (self.opts.use_date_range and self.opts.date_to) else None,
                        "duplicate_policy": self.cfg.duplicate_policy,
                        "auto_push_on_dup": self.cfg.auto_push_on_dup,
                        "availability_checked_at": self.opts.availability_checked_at or today_vietnam_iso(),
                    },
                )
            else:
                self._log(
                    "warn",
                    "Chế độ CHẠY THỬ (Dry-run): chỉ copy & kiểm tra tách dữ liệu, KHÔNG tải ảnh & KHÔNG ghi Firebase.",
                )

            def process_detail(card_hint: Optional[ListCard]) -> str:
                nonlocal last_valid_clip, storage_used_bytes

                detail_xml = ""
                detail_el = None
                for _ in range(5):
                    detail_xml = adb.dump_ui_xml()
                    detail_el = find_detail_screen_elements(detail_xml)
                    if detail_el.is_detail_screen:
                        break
                    time.sleep(0.5)
                if not detail_el or not detail_el.is_detail_screen:
                    raise _CardOpenMismatchError("Không vào được màn hình chi tiết căn hộ.")

                if card_hint and not self._detail_matches_card(detail_el, card_hint):
                    raise _CardOpenMismatchError(
                        f"App mở nhầm căn khác ('{detail_el.header_title}' / P.{detail_el.first_room_text} "
                        f"thay vì '{card_hint.title}' / P.{card_hint.room_name}) — bỏ qua để tránh ghép nhầm."
                    )

                temp_key = (
                    card_hint.dedupe_key
                    if card_hint
                    else f"single_{int(time.time() * 1000)}"
                )
                expected_media = card_hint.expected_media_count if card_hint else 0

                preview_payload: Dict[str, Any] = {
                    "step": "Chuẩn bị",
                    "source_code": card_hint.source_code if card_hint else "",
                    "room_name": (card_hint.room_name if card_hint else "") or detail_el.first_room_text,
                    "display_title": card_hint.title if card_hint else detail_el.header_title,
                    "exact_address": "",
                    "district": card_hint.district if card_hint else "",
                    "price": card_hint.price if card_hint else 0,
                    "area": card_hint.area if card_hint else 0,
                    "room_type": card_hint.room_type if card_hint else "",
                    "phone": "",
                    "posted_at": card_hint.source_posted_at if card_hint else "",
                    "img_found": 0,
                    "img_expected": expected_media,
                    "thumb_path": "",
                    "duplicate_text": "",
                }
                self.current_item_updated.emit(dict(preview_payload))

                # BƯỚC 1 (nếu chạy thật): Tải TOÀN BỘ ảnh về D:\Nguon_Hang và cô lập ngay sang _staging/
                staged = None
                baseline_snap: Dict[str, Any] = {}
                if not self.opts.dry_run:
                    if max_storage_bytes > 0 and storage_used_bytes >= max_storage_bytes:
                        self._stop_event.set()
                        stats["stopped_reason"] = f"Đạt giới hạn dung lượng {limit_label}"
                        self._log("warn", f"Tạm dừng: {stats['stopped_reason']}.")
                        return "quota_reached"

                    baseline_snap = wait_dir_quiet(
                        self.cfg.media_dir,
                        quiet_s=0.9,
                        max_wait_s=4.5,
                        stop_event=self._stop_event,
                    )

                    if detail_el.download_btn and detail_el.download_btn.bounds:
                        preview_payload["step"] = "Bước 1/4: Đang tải ảnh từ TP Source..."
                        self.current_item_updated.emit(dict(preview_payload))
                        self.status_changed.emit(
                            f"Đang tải ảnh [{preview_payload['source_code'] or '?'}]..."
                        )

                        def on_media_prog(imgs: int, vids: int, exp: int, text: str) -> None:
                            preview_payload["img_found"] = imgs
                            preview_payload["img_expected"] = exp
                            preview_payload["step"] = f"Bước 1/4: {text}"
                            self.current_item_updated.emit(dict(preview_payload))

                        adb.tap(
                            detail_el.download_btn.bounds.cx,
                            detail_el.download_btn.bounds.cy,
                            jitter=3,
                        )
                        staged = wait_and_stage_media(
                            self.cfg.media_dir,
                            baseline_snap,
                            temp_key,
                            expected_count=expected_media,
                            timeout_s=self.cfg.download_timeout_s,
                            settle_s=self.cfg.download_settle_s,
                            no_file_timeout_s=self.cfg.no_file_timeout_s,
                            stop_event=self._stop_event,
                            on_progress=on_media_prog,
                        )

                        if (
                            not staged.all_files
                            and self.cfg.retry_download_if_zero
                            and not self._stop_event.is_set()
                        ):
                            self._log("warn", "Chưa thấy ảnh tải về, thử bấm nút tải thêm 1 lần...")
                            adb.tap(
                                detail_el.download_btn.bounds.cx,
                                detail_el.download_btn.bounds.cy,
                                jitter=2,
                            )
                            staged = wait_and_stage_media(
                                self.cfg.media_dir,
                                baseline_snap,
                                temp_key,
                                expected_count=expected_media,
                                timeout_s=max(20.0, self.cfg.download_timeout_s * 0.7),
                                settle_s=self.cfg.download_settle_s,
                                no_file_timeout_s=10.0,
                                stop_event=self._stop_event,
                                on_progress=on_media_prog,
                            )

                        preview_payload["img_found"] = len(staged.image_files)
                        if staged.image_files:
                            preview_payload["thumb_path"] = str(staged.image_files[0])
                        self.current_item_updated.emit(dict(preview_payload))
                        self._log(
                            "info",
                            f"Đã cô lập {len(staged.image_files)} ảnh"
                            + (f" (+{len(staged.video_files)} video bỏ qua)" if staged.video_files else "")
                            + (f" / dự kiến {expected_media}" if expected_media else "")
                            + ("" if staged.reached_expected else " [chưa đủ số thẻ]"),
                        )
                    else:
                        self._log("warn", "Không thấy nút 'Tải xuống media' trên màn hình.")

                # BƯỚC 2: Sau khi ảnh đã lưu xong -> Copy thông tin thô & kiểm tra khớp căn
                preview_payload["step"] = "Bước 2/4: Đang copy & chuẩn hóa thông tin..."
                self.current_item_updated.emit(dict(preview_payload))
                self.status_changed.emit("Đang copy thông tin căn hộ...")

                raw_text = adb.copy_detail_raw_text(
                    detail_xml,
                    expected_source_code=card_hint.source_code if card_hint else "",
                    expected_room_name=card_hint.room_name if card_hint else "",
                    last_known_clip=last_valid_clip,
                )
                last_valid_clip = raw_text

                # Ngày xác nhận còn trống: mặc định tự lấy theo ngày đăng trên app TP Source
                eff_checked_date = ""
                if self.opts.use_source_posted_date and card_hint and card_hint.source_posted_at:
                    eff_checked_date = extract_posted_date_iso(
                        card_hint.source_posted_at, clamp_to_today=True
                    )
                if not eff_checked_date:
                    eff_checked_date = (self.opts.availability_checked_at or "").strip() or today_vietnam_iso()

                # Tra nhanh tri thức cùng mã tòa nhà (`building_knowledge`) để điền các trường bị thiếu
                m_raw_code = re.search(r"^mã nguồn\s*:\s*(.+)$", raw_text, re.IGNORECASE | re.MULTILINE)
                cand_code = format_source_code(
                    (m_raw_code.group(1).strip() if m_raw_code else "")
                    or (card_hint.source_code if card_hint else "")
                )
                b_hint = self.local_db.get_building_knowledge(cand_code) if cand_code else None
                fee_rules_local = (
                    self.local_db.get_learned_fee_rules() if self.opts.dry_run else learned_fee_rules
                )

                parsed = parse_tp_source_raw_text(
                    raw_text,
                    card_hint,
                    strip_house_number=self.cfg.strip_house_number,
                    strip_ngach_to_ngo=self.cfg.strip_ngach_to_ngo,
                    strip_address_in_details=self.cfg.strip_address_in_details,
                    strip_phone_in_details=self.cfg.strip_phone_in_details,
                    keep_source_code_in_details=self.cfg.keep_source_code_in_details,
                    include_room_in_exact_address=self.cfg.include_room_in_exact_address,
                    availability_checked_at=eff_checked_date,
                    building_hint=b_hint,
                    learned_fee_rules=fee_rules_local,
                    apply_smart_fee_defaults=self.cfg.apply_smart_fee_defaults,
                )
                draft_id: str = parsed["dedupeKey"]
                apt: Dict[str, Any] = parsed["apartment"]
                parse_conf: int = int(parsed.get("parseConfidence") or 0)
                missing_fields: List[str] = list(parsed.get("missingFields") or [])

                if not apt["district"] and len(self.opts.districts) == 1 and self.opts.use_native_filter:
                    apt["district"] = self.opts.districts[0]

                # Lưu mẫu vào kho tri thức tự học (kể cả khi sau đó trùng / skip để học cấu trúc tin thô)
                if self.cfg.save_training_samples:
                    self.local_db.save_training_sample(
                        sample_key=draft_id,
                        draft_id=draft_id,
                        source_code=apt["sourceCode"],
                        room_name=apt["roomName"],
                        district=apt["district"],
                        raw_text=raw_text,
                        parsed_apartment=apt,
                        parse_confidence=parse_conf,
                        missing_fields=missing_fields,
                    )

                preview_payload.update(
                    {
                        "source_code": apt["sourceCode"],
                        "room_name": apt["roomName"],
                        "display_title": apt["title"],
                        "exact_address": apt["address"],
                        "district": apt["district"],
                        "price": apt["price"],
                        "area": apt["area"],
                        "room_type": apt["roomType"],
                        "phone": apt["landlordPhoneNumber"],
                    }
                )
                self.current_item_updated.emit(dict(preview_payload))

                if not self._matches_district(apt["district"]):
                    if staged:
                        finalize_staged_media(staged.staging_dir, self.cfg.media_dir, batch_id, draft_id, "delete")
                    self._log("skip", f"Khác quận lọc: [{apt['sourceCode']}] {apt['district']}.")
                    return "filtered"

                if self.opts.dry_run:
                    phone_cnt = len([p for p in apt["landlordPhoneNumber"].split(",") if p.strip()])
                    self._log(
                        "ok",
                        f"[DRY-RUN] [{apt['sourceCode']}] ({parse_conf}%) Hiển thị: '{apt['title']}' | Chính xác: '{apt['address']}' | "
                        f"{apt['district']} | {apt['roomType']} {apt['area']}m² | {apt['price']}tr | {phone_cnt} SĐT",
                    )
                    return "dry_run"

                assert fb is not None

                # Check trùng local + inbox (chế độ single & kiểm tra lại sau khi có đầy đủ roomName/address)
                if not self.opts.overwrite_existing:
                    if not self.opts.ignore_local_history and self.local_db.is_scanned_done(draft_id):
                        if staged:
                            finalize_staged_media(staged.staging_dir, self.cfg.media_dir, batch_id, draft_id, "delete")
                        self._log("skip", f"Đã quét trước đó (SQLite): [{apt['sourceCode']}] P.{apt['roomName']}.")
                        return "skipped_scanned"

                    if (draft_id in inbox_by_id) or (
                        self.cfg.dedup_inbox_by_room
                        and find_inbox_room_duplicate(apt, inbox_items_cache) is not None
                    ):
                        if staged:
                            finalize_staged_media(staged.staging_dir, self.cfg.media_dir, batch_id, draft_id, "delete")
                        self.local_db.upsert_scanned(
                            dedupe_key=draft_id,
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
                            source_posted_at=card_hint.source_posted_at if card_hint else "",
                            draft_id=draft_id,
                        )
                        self._log("skip", f"Đã có phòng này trong Hộp thư nháp: [{apt['sourceCode']}] P.{apt['roomName']}.")
                        return "skipped_inbox"

                def _try_sync_duplicate_phone(
                    target_match: Dict[str, Any],
                    new_phone_raw: str,
                    *,
                    allow_direct: bool,
                ) -> Optional[Dict[str, Any]]:
                    """
                    Chỉ ghi vào `landlordPhoneNumber` (Số liên hệ hiển thị):
                      - Nếu căn cũ đang TRỐNG SĐT & `auto_backfill_missing_phone=True`: tự điền + lưu log backup.
                      - Nếu khác số cũ: mặc định KHÔNG tự ghi đè (trừ khi bật `auto_overwrite_different_phone`),
                        để web hiện so sánh cũ/mới + nút 'Cập nhật SĐT' 1-click.
                    """
                    if not allow_direct or not fb:
                        return None
                    apt_id = str(target_match.get("id") or "").strip()
                    if not apt_id or apt_id.startswith("tp_"):
                        return None
                    new_clean = normalize_phone_list(new_phone_raw)
                    if not new_clean:
                        return None
                    live_ref = live_by_id.get(apt_id)
                    old_raw = str(
                        (live_ref.get("landlordPhoneNumber") if live_ref else "")
                        or target_match.get("landlordPhoneNumber")
                        or ""
                    ).strip()
                    old_set = _canonical_phone_set(old_raw)
                    new_set = _canonical_phone_set(new_clean)
                    if old_set == new_set:
                        return None

                    mode = ""
                    if not old_set and self.cfg.auto_backfill_missing_phone:
                        mode = "auto_backfill_empty"
                    elif old_set and self.cfg.auto_overwrite_different_phone:
                        mode = "auto_overwrite"
                    if not mode:
                        return None

                    try:
                        fb.update_apartment_phone(
                            apt_id,
                            new_clean,
                            web_base_url=self.cfg.web_base_url,
                            revalidate_secret=self.cfg.revalidate_secret,
                        )
                        self.local_db.record_phone_change(
                            apartment_id=apt_id,
                            public_number=target_match.get("publicNumber"),
                            source_code=str(target_match.get("sourceCode") or apt["sourceCode"] or ""),
                            title=str(target_match.get("title") or apt["title"] or ""),
                            old_phone=old_raw,
                            new_phone=new_clean,
                            mode=mode,
                            batch_id=batch_id,
                        )
                        target_match["landlordPhoneNumber"] = new_clean
                        if live_ref is not None:
                            live_ref["landlordPhoneNumber"] = new_clean
                            try:
                                self.local_db.upsert_live_cache([live_ref])
                            except Exception:
                                pass
                        stats["phone_updated"] += 1
                        self._log(
                            "ok",
                            f"📞 Đã tự cập nhật SĐT hiển thị cho {_format_match_label(target_match)} "
                            f"({'trống' if not old_raw else 'ghi đè'} → có {len(new_set)} số, đã lưu backup).",
                        )
                        return {
                            "apartmentId": apt_id,
                            "publicNumber": target_match.get("publicNumber"),
                            "sourceCode": str(target_match.get("sourceCode") or ""),
                            "oldPhone": old_raw,
                            "newPhone": new_clean,
                            "at": datetime.now(timezone.utc).isoformat(),
                        }
                    except Exception as ph_err:
                        self._log("warn", f"Không tự cập nhật được SĐT căn {apt_id}: {ph_err}")
                        return None

                img_files = staged.image_files if staged else []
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

                # BƯỚC 3A: Đối chiếu vân tay ảnh 3 lớp (UUID + SHA-256 + dHash) với kho ảnh TOOL đã quét
                img_matches = (
                    self.local_db.find_image_fingerprint_matches(
                        fp_dicts,
                        exclude_dedupe_key=draft_id,
                        min_matches=self.cfg.image_dup_min_matches,
                        max_dhash_dist=self.cfg.image_dhash_max_dist,
                    )
                    if fp_dicts
                    else []
                )

                # BƯỚC 3B: Kiểm tra trùng với căn hộ ĐÃ ĐĂNG LIVE trên website
                dup_warnings = find_live_duplicates(apt, live_apartments, max_results=3)
                auto_phone_backfilled: Optional[Dict[str, Any]] = None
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
                        from .duplicate_checker import get_live_apartment_freshness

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

                    # Tự điền SĐT nếu căn live trùng ảnh đang thiếu số (theo A1)
                    if live_hit:
                        auto_phone_backfilled = _try_sync_duplicate_phone(
                            img_warn,
                            apt["landlordPhoneNumber"],
                            allow_direct=True,
                        )

                    action = self.cfg.image_dup_action
                    prev_is_pending = (
                        matched_source_draft_id in inbox_by_id
                        and inbox_by_id[matched_source_draft_id].get("reviewStatus") == "pending"
                        and not live_hit
                    )
                    if action == "skip_pending_suggest_live" and prev_is_pending:
                        if staged:
                            finalize_staged_media(
                                staged.staging_dir,
                                self.cfg.media_dir,
                                batch_id,
                                draft_id,
                                "delete" if self.cfg.media_mode == "delete" else "move",
                                subfolder="_skipped",
                            )
                        self.local_db.upsert_scanned(
                            dedupe_key=draft_id,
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
                            source_posted_at=card_hint.source_posted_at if card_hint else "",
                            duplicate_info=img_reason_str,
                        )
                        self._log(
                            "skip",
                            f"Trùng {image_match_count} ảnh với nháp đang chờ duyệt ({matched_source_draft_id}) — bỏ qua (0 MB).",
                        )
                        return "skipped_inbox"

                    if action in ("push_suggestion", "skip_pending_suggest_live"):
                        # KHÔNG upload lại ảnh trùng -> đẩy thẻ 'Gợi ý Push / Cập nhật' (0 MB) lên web để admin tự bấm duyệt!
                        if staged:
                            finalize_staged_media(
                                staged.staging_dir,
                                self.cfg.media_dir,
                                batch_id,
                                draft_id,
                                "delete" if self.cfg.media_mode == "delete" else "move",
                                subfolder="_skipped",
                            )
                        now_iso = datetime.now(timezone.utc).isoformat()
                        sug_doc = {
                            "id": draft_id,
                            "dedupeKey": draft_id,
                            "sourceApp": "tp-source",
                            "entryType": "push_suggestion",
                            "createdByTool": f"TPSourceSync/{APP_VERSION}",
                            "syncBatchId": batch_id,
                            "sourcePostedAt": card_hint.source_posted_at if card_hint else "",
                            "cardSummary": card_hint.summary if card_hint else "",
                            "rawText": raw_text,
                            "parseConfidence": parse_conf,
                            "missingFields": missing_fields,
                            "expectedMediaCount": expected_media,
                            "downloadedImageCount": len(img_files),
                            "uploadedImageCount": 0,
                            "uploadedBytes": 0,
                            "skippedVideoCount": len(staged.video_files) if staged else 0,
                            "truncatedImageCount": 0,
                            "storagePaths": [],
                            "duplicateWarnings": dup_warnings,
                            "imageMatchCount": image_match_count,
                            "imageMatchReasons": image_match_reasons,
                            "matchedSourceDraftId": matched_source_draft_id,
                            "matchedLiveApartmentId": matched_live_id,
                            "autoPhoneBackfilled": auto_phone_backfilled,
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
                            draft_id,
                            sug_doc,
                            overwrite=True,
                        )
                        inbox_items_cache.append(sug_doc)
                        inbox_by_id[draft_id] = sug_doc
                        try:
                            self.local_db.upsert_inbox_cache([sug_doc])
                        except Exception:
                            pass
                        self.local_db.upsert_scanned(
                            dedupe_key=draft_id,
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
                            source_posted_at=card_hint.source_posted_at if card_hint else "",
                            draft_id=draft_id,
                            duplicate_info=img_reason_str,
                        )
                        preview_payload["duplicate_text"] = img_reason_str
                        preview_payload["step"] = f"Gửi Gợi ý Push lên web (trùng {image_match_count} ảnh · 0 MB)"
                        self.current_item_updated.emit(dict(preview_payload))
                        self._log(
                            "ok",
                            f"🔔 GỢI Ý PUSH (0 MB): [{apt['sourceCode']}] '{apt['title']}' — {img_reason_str}. Đã báo lên web để bạn duyệt!",
                        )
                        return "push_suggested"

                if dup_warnings:
                    top_dup = dup_warnings[0]
                    dup_label = f"{_format_match_label(top_dup)} ({top_dup['confidence']}): {top_dup['reason']}"
                    preview_payload["duplicate_text"] = dup_label
                    self.current_item_updated.emit(dict(preview_payload))

                    # Tự điền SĐT nếu căn live khớp CHẮC CHẮN đang TRỐNG SĐT (chỉ sửa landlordPhoneNumber)
                    if auto_phone_backfilled is None and top_dup.get("exactPushEligible"):
                        auto_phone_backfilled = _try_sync_duplicate_phone(
                            top_dup,
                            apt["landlordPhoneNumber"],
                            allow_direct=True,
                        )

                    # Chỉ tự Push khi user chủ động bật trong Cài đặt (mặc định v2.3.0 = TẮT để duyệt trên web!)
                    pushed_ok = False
                    push_msg = ""
                    if (
                        self.cfg.auto_push_on_dup
                        and top_dup.get("exactPushEligible")
                        and (card_hint and card_hint.source_posted_at)
                    ):
                        try:
                            pushed_ok, push_msg = self._try_auto_push_live(
                                fb=fb,
                                match=top_dup,
                                source_code=apt["sourceCode"],
                                room_name=apt["roomName"],
                                title=apt["title"],
                                price=apt["price"],
                                source_posted_at=card_hint.source_posted_at,
                                batch_id=batch_id,
                            )
                        except Exception as p_err:
                            push_msg = f"Lỗi Push: {p_err}"

                    should_skip = (
                        pushed_ok
                        or (self.cfg.duplicate_policy == "skip_high" and top_dup["confidence"] == "high")
                        or (self.cfg.duplicate_policy == "skip_any")
                    )
                    if should_skip:
                        if staged:
                            finalize_staged_media(
                                staged.staging_dir,
                                self.cfg.media_dir,
                                batch_id,
                                draft_id,
                                "delete" if self.cfg.media_mode == "delete" else "move",
                                subfolder="_skipped",
                            )
                        is_price_changed = (not pushed_ok) and ("giá thay đổi" in push_msg.lower())
                        self.local_db.upsert_scanned(
                            dedupe_key=draft_id,
                            batch_id=batch_id,
                            status=(
                                "auto_pushed_live"
                                if pushed_ok
                                else ("price_changed_live" if is_price_changed else "skipped_live_dup")
                            ),
                            source_code=apt["sourceCode"],
                            room_name=apt["roomName"],
                            title=apt["title"],
                            address=apt["address"],
                            district=apt["district"],
                            price=apt["price"],
                            area=apt["area"],
                            room_type=apt["roomType"],
                            phone=apt["landlordPhoneNumber"],
                            source_posted_at=card_hint.source_posted_at if card_hint else "",
                            duplicate_info=(
                                f"PUSHED: {push_msg}"
                                if pushed_ok
                                else (f"PRICE_CHANGED: {push_msg} | {dup_label}" if is_price_changed else dup_label)
                            ),
                        )
                        if pushed_ok:
                            self._log(
                                "ok",
                                f"🚀 ĐÃ PUSH LÊN ĐẦU WEB: {_format_match_label(top_dup)} P.{apt['roomName'] or '-'} ({push_msg}).",
                            )
                            return "pushed_live"
                        self._log(
                            "skip",
                            f"Trùng căn trên web ({dup_label}"
                            + (f" · {push_msg}" if push_msg else "")
                            + ") — không tốn Storage.",
                        )
                        return "skipped_live_dup"
                    self._log("warn", f"Gắn cảnh báo nghi trùng trên web: {dup_label}")

                if self.cfg.skip_if_no_images and not img_files:
                    if staged:
                        finalize_staged_media(staged.staging_dir, self.cfg.media_dir, batch_id, draft_id, "delete")
                    self._log("warn", f"Bỏ qua [{apt['sourceCode']}] vì không tải được ảnh nào.")
                    return "error"

                # BƯỚC 4: Nén (WebP/JPEG) & upload ảnh lên Firebase Storage -> lưu bản nháp Firestore
                uploaded_urls: List[str] = []
                storage_paths: List[str] = []
                uploaded_bytes = 0
                truncated_count = 0

                if img_files:
                    preview_payload["step"] = (
                        f"Bước 3/4: Đang nén {self.cfg.image_format.upper()} & upload {len(img_files)} ảnh..."
                    )
                    self.current_item_updated.emit(dict(preview_payload))
                    self.status_changed.emit(f"Đang upload ảnh [{apt['sourceCode']}]...")
                    optimized, truncated_count, _failed = optimize_staged_images(
                        img_files,
                        max_images=self.cfg.max_images,
                        max_width=self.cfg.max_image_width,
                        jpeg_quality=self.cfg.jpeg_quality,
                        image_format=self.cfg.image_format,
                        webp_quality=self.cfg.webp_quality,
                    )
                    est_total = sum(len(o.data) for o in optimized)
                    if max_storage_bytes > 0 and storage_used_bytes + est_total > max_storage_bytes:
                        if staged:
                            finalize_staged_media(staged.staging_dir, self.cfg.media_dir, batch_id, draft_id, "keep")
                        self._stop_event.set()
                        stats["stopped_reason"] = f"Sắp vượt giới hạn dung lượng {limit_label}"
                        self._log("warn", f"Dừng an toàn: {stats['stopped_reason']}.")
                        return "quota_reached"

                    upload_items = [
                        (
                            f"apartments/draft-inbox/{draft_id}-{idx:02d}-{uuid.uuid4().hex[:8]}.{opt.ext}",
                            opt.data,
                            opt.content_type,
                        )
                        for idx, opt in enumerate(optimized, start=1)
                    ]

                    def _on_up_prog(done_cnt: int, tot_cnt: int, bytes_done: int) -> None:
                        preview_payload["step"] = (
                            f"Bước 3/4: Đã upload {done_cnt}/{tot_cnt} ảnh ({format_bytes(bytes_done)})"
                        )
                        self.current_item_updated.emit(dict(preview_payload))

                    uploaded_urls, storage_paths, uploaded_bytes = upload_images_parallel(
                        fb,
                        upload_items,
                        max_workers=5,
                        on_progress=_on_up_prog,
                    )

                preview_payload["step"] = "Bước 4/4: Đang lưu bản nháp lên Firestore..."
                self.current_item_updated.emit(dict(preview_payload))
                now_iso = datetime.now(timezone.utc).isoformat()
                doc_data = {
                    "id": draft_id,
                    "dedupeKey": draft_id,
                    "sourceApp": "tp-source",
                    "entryType": "draft",
                    "createdByTool": f"TPSourceSync/{APP_VERSION}",
                    "syncBatchId": batch_id,
                    "sourcePostedAt": card_hint.source_posted_at if card_hint else "",
                    "cardSummary": card_hint.summary if card_hint else "",
                    "rawText": raw_text,
                    "parseConfidence": parse_conf,
                    "missingFields": missing_fields,
                    "expectedMediaCount": expected_media,
                    "downloadedImageCount": len(img_files),
                    "uploadedImageCount": len(uploaded_urls),
                    "uploadedBytes": uploaded_bytes,
                    "skippedVideoCount": len(staged.video_files) if staged else 0,
                    "truncatedImageCount": truncated_count,
                    "storagePaths": storage_paths,
                    "duplicateWarnings": dup_warnings,
                    "imageMatchCount": image_match_count,
                    "imageMatchReasons": image_match_reasons,
                    "matchedSourceDraftId": matched_source_draft_id,
                    "matchedLiveApartmentId": matched_live_id,
                    "autoPhoneBackfilled": auto_phone_backfilled,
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
                        draft_id,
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
                inbox_by_id[draft_id] = doc_data
                try:
                    self.local_db.upsert_inbox_cache([doc_data])
                except Exception:
                    pass

                # Lưu vân tay ảnh 3 lớp (UUID + SHA-256 + dHash) để nhận diện khi TP Source đăng lại sau này
                if fp_dicts:
                    try:
                        self.local_db.save_media_fingerprints(
                            dedupe_key=draft_id,
                            draft_id=draft_id,
                            source_code=apt["sourceCode"],
                            room_name=apt["roomName"],
                            title=apt["title"],
                            fingerprints=fp_dicts,
                        )
                    except Exception:
                        pass

                saved_local_dir = ""
                if staged:
                    saved_local_dir = finalize_staged_media(
                        staged.staging_dir,
                        self.cfg.media_dir,
                        batch_id,
                        draft_id,
                        self.cfg.media_mode,
                    )

                storage_used_bytes += uploaded_bytes
                stats["uploaded_images"] += len(uploaded_urls)
                stats["uploaded_bytes"] += uploaded_bytes
                stats["storage_used_bytes"] = storage_used_bytes

                self.local_db.upsert_scanned(
                    dedupe_key=draft_id,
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
                    source_posted_at=card_hint.source_posted_at if card_hint else "",
                    draft_id=draft_id,
                    image_count=len(uploaded_urls),
                    uploaded_bytes=uploaded_bytes,
                    local_dir=saved_local_dir,
                    duplicate_info=preview_payload.get("duplicate_text", ""),
                )

                preview_payload["step"] = f"Xong! Đã lưu nháp ({len(uploaded_urls)} ảnh · {format_bytes(uploaded_bytes)})"
                self.current_item_updated.emit(dict(preview_payload))
                self._log(
                    "ok",
                    f"Đã lưu nháp [{apt['sourceCode']}] '{apt['title']}' (P.{apt['roomName'] or '-'}) — "
                    f"{len(uploaded_urls)} ảnh ({format_bytes(uploaded_bytes)}), độ đủ {parse_conf}%.",
                )
                return "created"

            # ============ CHẾ ĐỘ 1 CĂN ĐANG MỞ ============
            if self.opts.mode == "single":
                outcome = process_detail(None)
                if outcome == "created":
                    stats["created"] += 1
                elif outcome == "dry_run":
                    stats["dry_run"] += 1
                elif outcome == "skipped_scanned":
                    stats["skipped_scanned"] += 1
                elif outcome == "skipped_inbox":
                    stats["skipped_inbox"] += 1
                elif outcome == "skipped_live_dup":
                    stats["skipped_live_dup"] += 1
                elif outcome == "pushed_live":
                    stats["pushed_live"] += 1
                elif outcome == "push_suggested":
                    stats["push_suggested"] += 1
                elif outcome == "filtered":
                    stats["skipped_filter"] += 1
                elif outcome == "error":
                    stats["errors"] += 1
                self.stats_updated.emit(dict(stats))
                return

            # ============ CHẾ ĐỘ TỰ CUỘN DANH SÁCH ============
            start_xml = adb.dump_ui_xml()
            if find_detail_screen_elements(start_xml).is_detail_screen:
                self._log("info", "Đang ở màn hình chi tiết — tự quay lại danh sách...")
                if not adb.return_to_list_screen():
                    raise RuntimeError(
                        "Không quay lại được màn hình danh sách. Hãy bấm Back về danh sách rồi chạy lại."
                    )

            # Áp dụng Bộ lọc ngay trên giao diện TP Source (nếu bật)
            native_filter_applied = False
            if self.opts.use_native_filter:
                has_any_filter = bool(
                    self.opts.districts
                    or self.opts.room_labels
                    or self.opts.price_from is not None
                    or self.opts.price_to is not None
                    or (self.opts.source_tab and self.opts.source_tab != "keep")
                )
                if has_any_filter:
                    self.status_changed.emit("Đang bấm Bộ lọc trên app TP Source...")
                    try:
                        ok_flt = adb.apply_tp_source_native_filter(
                            source_tab=self.opts.source_tab,
                            districts=self.opts.districts,
                            room_labels=self.opts.room_labels,
                            price_from=self.opts.price_from,
                            price_to=self.opts.price_to,
                            log_fn=self._log,
                        )
                        if ok_flt:
                            native_filter_applied = True
                            self._log("ok", "Đã áp dụng Bộ lọc ngay trên app TP Source.")
                        else:
                            self._log(
                                "warn",
                                "Không thao tác được popup Bộ lọc trên app — chuyển sang lọc trực tiếp khi cuộn.",
                            )
                    except Exception as flt_err:
                        self._log(
                            "warn",
                            f"Lỗi khi thao tác Bộ lọc trên app ({flt_err}) — vẫn tiếp tục lọc khi cuộn.",
                        )

            # Tự cuộn về đầu danh sách nếu user đã cuộn dở xuống căn cũ trước đó
            if self.cfg.auto_scroll_to_top_on_start and not native_filter_applied:
                first_cards = extract_list_cards(
                    adb.dump_ui_xml(),
                    adb.screen_height,
                    tap_x_ratio=self.cfg.tap_x_ratio,
                    tap_y_offset=self.cfg.tap_y_offset,
                )
                first_is_old = bool(
                    self.opts.use_date_range
                    and first_cards
                    and is_date_in_range(
                        first_cards[0].source_posted_at,
                        self.opts.date_from,
                        self.opts.date_to,
                    )
                    == "too_old"
                )
                _top_xml, top_swipes = adb.scroll_to_very_top(
                    max_swipes=8,
                    force_check=first_is_old,
                )
                if top_swipes > 0:
                    self._log(
                        "info",
                        f"Đã tự cuộn về đầu danh sách ({top_swipes} lần vuốt) để bắt đầu từ tin mới nhất.",
                    )

            handled_this_run: set[str] = set()
            consecutive_seen = 0
            consecutive_too_old = 0
            too_old_threshold = max(1, int(self.cfg.too_old_stop_threshold or 3))
            same_viewport_count = 0
            last_viewport_sig = ""

            while not self._stop_event.is_set():
                if not self._wait_if_paused():
                    break
                done_now = stats["dry_run"] if self.opts.dry_run else stats["created"]
                if done_now >= self.opts.limit:
                    stats["stopped_reason"] = f"Đạt đủ {self.opts.limit} căn mới"
                    self._log("ok", f"Hoàn tất: đã đạt đủ {self.opts.limit} căn mới.")
                    break

                adb.ensure_target_app()
                self.status_changed.emit(
                    f"Đang quét danh sách ({done_now}/{self.opts.limit} căn mới)..."
                )
                list_xml = adb.dump_ui_xml()
                cards = extract_list_cards(
                    list_xml,
                    adb.screen_height,
                    tap_x_ratio=self.cfg.tap_x_ratio,
                    tap_y_offset=self.cfg.tap_y_offset,
                )
                if not cards:
                    stats["stopped_reason"] = "Không thấy thẻ căn hộ trên màn hình"
                    self._log("warn", stats["stopped_reason"])
                    break

                viewport_sig = ",".join(c.dedupe_key for c in cards)
                acted = False
                hit_too_old = False

                for card in cards:
                    if not self._wait_if_paused():
                        break
                    done_now = stats["dry_run"] if self.opts.dry_run else stats["created"]
                    if done_now >= self.opts.limit:
                        break
                    if card.dedupe_key in handled_this_run:
                        continue

                    if self.opts.use_date_range:
                        dr = is_date_in_range(
                            card.source_posted_at, self.opts.date_from, self.opts.date_to
                        )
                        if dr == "too_new":
                            consecutive_too_old = 0
                            handled_this_run.add(card.dedupe_key)
                            stats["skipped_filter"] += 1
                            self.stats_updated.emit(dict(stats))
                            continue
                        if dr == "too_old":
                            consecutive_too_old += 1
                            handled_this_run.add(card.dedupe_key)
                            stats["skipped_filter"] += 1
                            self.stats_updated.emit(dict(stats))
                            if consecutive_too_old >= too_old_threshold:
                                from_str = (
                                    self.opts.date_from.strftime("%d/%m/%Y")
                                    if self.opts.date_from
                                    else ""
                                )
                                stats["stopped_reason"] = f"Đã qua mốc ngày {from_str}"
                                tip = ""
                                if stats["scrolls"] == 0 and done_now == 0:
                                    tip = (
                                        " (Mẹo: kiểm tra app TP Source đang ở đúng đầu danh sách / đúng quận,"
                                        " hoặc bật tick 'Tự bấm nút Bộ lọc gốc'.)"
                                    )
                                self._log(
                                    "info",
                                    f"Gặp {consecutive_too_old} căn liên tiếp cũ hơn {from_str} "
                                    f"(gần nhất: {card.source_posted_at}) — tự dừng.{tip}",
                                )
                                hit_too_old = True
                                break
                            continue
                        if dr == "in_range":
                            consecutive_too_old = 0

                    if card.district and not self._matches_district(card.district):
                        handled_this_run.add(card.dedupe_key)
                        stats["skipped_filter"] += 1
                        self.stats_updated.emit(dict(stats))
                        continue

                    if not self._matches_room_and_price(card.room_type, card.price):
                        handled_this_run.add(card.dedupe_key)
                        stats["skipped_filter"] += 1
                        self.stats_updated.emit(dict(stats))
                        continue

                    # Check SQLite local (trừ khi user tắt)
                    if (
                        not self.opts.ignore_local_history
                        and not self.opts.overwrite_existing
                        and self.local_db.is_scanned_done(card.dedupe_key)
                    ):
                        handled_this_run.add(card.dedupe_key)
                        stats["skipped_scanned"] += 1
                        consecutive_seen += 1
                        self.stats_updated.emit(dict(stats))
                        self._log(
                            "skip",
                            f"Đã quét trước đó: [{card.source_code}] P.{card.room_name or '-'} ({card.source_posted_at})",
                        )
                        if self.opts.stop_after_seen > 0 and consecutive_seen >= self.opts.stop_after_seen:
                            stats["stopped_reason"] = f"Gặp {consecutive_seen} căn đã quét liên tiếp"
                            self._log("info", f"Tự dừng: {stats['stopped_reason']}.")
                            self._stop_event.set()
                            break
                        continue

                    # Check Hộp thư nháp từ cache SQLite/RAM đã delta-sync (0 Firestore reads/thẻ!)
                    if not self.opts.dry_run and not self.opts.overwrite_existing and fb:
                        inbox_dup = (card.dedupe_key in inbox_by_id) or (
                            self.cfg.dedup_inbox_by_room
                            and find_inbox_room_duplicate(
                                {
                                    "sourceCode": card.source_code,
                                    "roomName": card.room_name,
                                    "price": card.price,
                                    "area": card.area,
                                },
                                inbox_items_cache,
                            )
                            is not None
                        )
                        if inbox_dup:
                            handled_this_run.add(card.dedupe_key)
                            self.local_db.upsert_scanned(
                                dedupe_key=card.dedupe_key,
                                batch_id=batch_id,
                                status="exists_in_inbox",
                                source_code=card.source_code,
                                room_name=card.room_name,
                                title=card.title,
                                district=card.district,
                                price=card.price,
                                area=card.area,
                                room_type=card.room_type,
                                source_posted_at=card.source_posted_at,
                                draft_id=card.dedupe_key,
                            )
                            stats["skipped_inbox"] += 1
                            consecutive_seen += 1
                            self.stats_updated.emit(dict(stats))
                            self._log(
                                "skip",
                                f"Đã có phòng này trong Hộp thư nháp: [{card.source_code}] P.{card.room_name or '-'} ({card.source_posted_at})",
                            )
                            if self.opts.stop_after_seen > 0 and consecutive_seen >= self.opts.stop_after_seen:
                                stats["stopped_reason"] = f"Gặp {consecutive_seen} căn đã có liên tiếp"
                                self._log("info", f"Tự dừng: {stats['stopped_reason']}.")
                                self._stop_event.set()
                                break
                            continue

                    # Check trùng căn LIVE trên website + Tự động Push lên đầu nếu TP Source mới hơn & khớp chắc chắn!
                    if (
                        not self.opts.dry_run
                        and live_apartments
                        and self.cfg.duplicate_policy in ("skip_high", "skip_any")
                    ):
                        pre_dups = find_live_duplicates(
                            {
                                "sourceCode": card.source_code,
                                "roomName": card.room_name,
                                "title": card.title,
                                "address": card.title,
                                "district": card.district,
                                "roomType": card.room_type,
                                "price": card.price,
                                "area": card.area,
                            },
                            live_apartments,
                            max_results=1,
                        )
                        if pre_dups and (
                            self.cfg.duplicate_policy == "skip_any"
                            or pre_dups[0]["confidence"] == "high"
                        ):
                            td = pre_dups[0]
                            pushed_ok = False
                            push_msg = ""
                            if td.get("exactPushEligible") and card.source_posted_at:
                                try:
                                    pushed_ok, push_msg = self._try_auto_push_live(
                                        fb=fb,  # type: ignore[arg-type]
                                        match=td,
                                        source_code=card.source_code,
                                        room_name=card.room_name,
                                        title=card.title,
                                        price=card.price,
                                        source_posted_at=card.source_posted_at,
                                        batch_id=batch_id,
                                    )
                                except Exception as p_err:
                                    push_msg = f"Lỗi Push: {p_err}"

                            reason_lbl = f"{_format_match_label(td)}: {td['reason']}"
                            is_price_changed = (not pushed_ok) and ("giá thay đổi" in push_msg.lower())
                            handled_this_run.add(card.dedupe_key)
                            self.local_db.upsert_scanned(
                                dedupe_key=card.dedupe_key,
                                batch_id=batch_id,
                                status=(
                                    "auto_pushed_live"
                                    if pushed_ok
                                    else ("price_changed_live" if is_price_changed else "skipped_live_dup")
                                ),
                                source_code=card.source_code,
                                room_name=card.room_name,
                                title=card.title,
                                district=card.district,
                                price=card.price,
                                area=card.area,
                                room_type=card.room_type,
                                source_posted_at=card.source_posted_at,
                                duplicate_info=(
                                    f"PUSHED: {push_msg}"
                                    if pushed_ok
                                    else (f"PRICE_CHANGED: {push_msg} | {reason_lbl}" if is_price_changed else reason_lbl)
                                ),
                            )
                            if pushed_ok:
                                stats["pushed_live"] += 1
                                self._log(
                                    "ok",
                                    f"🚀 ĐÃ PUSH LÊN ĐẦU WEB: {_format_match_label(td)} P.{card.room_name or '-'} ({push_msg}).",
                                )
                            else:
                                stats["skipped_live_dup"] += 1
                                self._log(
                                    "skip",
                                    f"Trùng căn trên web ({reason_lbl}"
                                    + (f" · {push_msg}" if push_msg else "")
                                    + ") — bỏ qua trước khi tải ảnh.",
                                )
                            consecutive_seen += 1
                            self.stats_updated.emit(dict(stats))
                            if self.opts.stop_after_seen > 0 and consecutive_seen >= self.opts.stop_after_seen:
                                stats["stopped_reason"] = f"Gặp {consecutive_seen} căn trùng liên tiếp"
                                self._log("info", f"Tự dừng: {stats['stopped_reason']}.")
                                self._stop_event.set()
                                break
                            continue

                    if not card.is_safely_tappable:
                        continue

                    handled_this_run.add(card.dedupe_key)
                    acted = True
                    consecutive_seen = 0

                    self._log(
                        "info",
                        f"Mở căn [{card.source_code or '?'}] {card.title} (P.{card.room_name or '-'}, {card.expected_media_count} media, {card.source_posted_at})...",
                    )
                    pre_tap_names = (
                        set(wait_dir_quiet(self.cfg.media_dir, quiet_s=0.3, max_wait_s=1.0).keys())
                        if not self.opts.dry_run
                        else set()
                    )

                    adb.tap(card.tap_x, card.tap_y, jitter=4)
                    self._sleep_interruptible(random.uniform(0.9, 1.25))

                    max_open_attempts = 2 if self.cfg.retry_on_mismatch else 1
                    try:
                        outcome = ""
                        for open_try in range(1, max_open_attempts + 1):
                            try:
                                outcome = process_detail(card)
                                break
                            except _CardOpenMismatchError as mis_err:
                                if open_try >= max_open_attempts or self._stop_event.is_set():
                                    raise
                                self._log(
                                    "warn",
                                    f"Mở chưa khớp căn [{card.source_code}] ({mis_err}) — thử căn giữa & bấm lại lần 2...",
                                )
                                if not adb.return_to_list_screen():
                                    raise
                                retry_xml = adb.dump_ui_xml()
                                retry_cards = extract_list_cards(
                                    retry_xml,
                                    adb.screen_height,
                                    tap_x_ratio=self.cfg.tap_x_ratio,
                                    tap_y_offset=self.cfg.tap_y_offset,
                                )
                                fresh = next(
                                    (c for c in retry_cards if c.dedupe_key == card.dedupe_key),
                                    None,
                                )
                                if fresh and fresh.bounds and adb.center_card_in_viewport(fresh.bounds):
                                    retry_xml = adb.dump_ui_xml()
                                    retry_cards = extract_list_cards(
                                        retry_xml,
                                        adb.screen_height,
                                        tap_x_ratio=self.cfg.tap_x_ratio,
                                        tap_y_offset=self.cfg.tap_y_offset,
                                    )
                                    fresh = next(
                                        (c for c in retry_cards if c.dedupe_key == card.dedupe_key),
                                        fresh,
                                    )
                                if not fresh or not fresh.is_safely_tappable:
                                    raise
                                adb.tap(fresh.tap_x, fresh.tap_y, jitter=2)
                                self._sleep_interruptible(random.uniform(1.0, 1.35))
                        if outcome == "created":
                            stats["created"] += 1
                        elif outcome == "dry_run":
                            stats["dry_run"] += 1
                        elif outcome == "skipped_scanned":
                            stats["skipped_scanned"] += 1
                        elif outcome == "skipped_inbox":
                            stats["skipped_inbox"] += 1
                        elif outcome == "skipped_live_dup":
                            stats["skipped_live_dup"] += 1
                        elif outcome == "pushed_live":
                            stats["pushed_live"] += 1
                        elif outcome == "push_suggested":
                            stats["push_suggested"] += 1
                        elif outcome == "filtered":
                            stats["skipped_filter"] += 1
                        elif outcome == "error":
                            stats["errors"] += 1
                    except Exception as card_err:
                        stats["errors"] += 1
                        self._log(
                            "err",
                            f"Lỗi căn [{card.source_code}] {card.title}: {card_err}",
                        )
                        if not self.opts.dry_run:
                            self.local_db.upsert_scanned(
                                dedupe_key=card.dedupe_key,
                                batch_id=batch_id,
                                status="error",
                                source_code=card.source_code,
                                room_name=card.room_name,
                                title=card.title,
                                district=card.district,
                                price=card.price,
                                area=card.area,
                                room_type=card.room_type,
                                source_posted_at=card.source_posted_at,
                                error_message=str(card_err)[:300],
                            )

                    self.stats_updated.emit(dict(stats))

                    if not adb.return_to_list_screen():
                        raise RuntimeError(
                            "Mất màn hình danh sách sau khi xử lý căn — dừng an toàn."
                        )

                    if not self.opts.dry_run:
                        late_cnt = drain_late_files(
                            self.cfg.media_dir,
                            pre_tap_names,
                            Path(self.cfg.media_dir) / "_late" / batch_id / card.dedupe_key,
                            wait_s=self.cfg.drain_wait_s,
                        )
                        if late_cnt > 0:
                            self._log(
                                "warn",
                                f"Đã cách ly {late_cnt} file tải trễ vào _late/{batch_id}/{card.dedupe_key} để không lẫn căn sau.",
                            )

                    if not self._stop_event.is_set():
                        wait_ms = random.randint(self.cfg.delay_min_ms, self.cfg.delay_max_ms)
                        self._sleep_interruptible(wait_ms / 1000.0)
                    break

                if hit_too_old or self._stop_event.is_set():
                    break

                if not acted:
                    if viewport_sig == last_viewport_sig:
                        same_viewport_count += 1
                        if same_viewport_count >= 4:
                            stats["stopped_reason"] = "Đã tới cuối danh sách"
                            self._log("info", "Đã tới cuối danh sách TP Source.")
                            break
                    else:
                        same_viewport_count = 0
                        last_viewport_sig = viewport_sig

                    if self.opts.max_scrolls > 0 and stats["scrolls"] >= self.opts.max_scrolls:
                        stats["stopped_reason"] = f"Đạt giới hạn {self.opts.max_scrolls} lần cuộn"
                        self._log("info", stats["stopped_reason"])
                        break

                    stats["scrolls"] += 1
                    self.stats_updated.emit(dict(stats))

                    dated_cards = [c for c in cards if c.source_posted_at]
                    short_dates = [
                        c.source_posted_at.split()[-1] for c in dated_cards
                    ]
                    date_span = ""
                    if short_dates:
                        date_span = (
                            short_dates[0]
                            if short_dates[0] == short_dates[-1]
                            else f"{short_dates[0]} → {short_dates[-1]}"
                        )

                    scroll_label = (
                        f"{stats['scrolls']}/{self.opts.max_scrolls}"
                        if self.opts.max_scrolls > 0
                        else f"lần {stats['scrolls']}"
                    )

                    all_too_new = bool(
                        self.opts.use_date_range
                        and self.opts.date_to is not None
                        and dated_cards
                        and all(
                            is_date_in_range(
                                c.source_posted_at, self.opts.date_from, self.opts.date_to
                            )
                            == "too_new"
                            for c in dated_cards
                        )
                    )
                    if all_too_new:
                        need_str = self.opts.date_to.strftime("%d/%m/%Y") if self.opts.date_to else ""
                        self._log(
                            "info",
                            f"Cuộn nhanh tìm khoảng ngày ({scroll_label}) — "
                            f"đang ở {date_span or '?'} (cần ≤ {need_str})...",
                        )
                        fast_settle = max(0.32, min(0.55, (self.cfg.scroll_settle_ms / 1000.0) * 0.55))
                        adb.scroll_list_down(self.cfg.fast_scroll_fraction, settle_s=fast_settle)
                    else:
                        span_txt = f" [{date_span}]" if date_span else ""
                        self._log(
                            "info",
                            f"Cuộn danh sách xuống ({scroll_label}){span_txt}...",
                        )
                        adb.scroll_list_down(
                            self.cfg.scroll_fraction,
                            settle_s=self.cfg.scroll_settle_ms / 1000.0,
                        )

        except Exception as exc:
            self._log("err", f"Dừng do lỗi: {exc}")
            self.fatal_error.emit(str(exc))
            stats["stopped_reason"] = f"Lỗi: {exc}"
        finally:
            if not self.opts.dry_run and fb is not None:
                final_status = (
                    "stopped"
                    if self._stop_event.is_set()
                    and not stats["stopped_reason"].startswith("Gặp")
                    and not stats["stopped_reason"].startswith("Đạt")
                    else "completed"
                )
                try:
                    self.local_db.finish_batch(
                        batch_id,
                        created_count=stats["created"],
                        skipped_scanned=stats["skipped_scanned"],
                        skipped_inbox=stats["skipped_inbox"],
                        skipped_live_dup=stats["skipped_live_dup"],
                        pushed_count=stats["pushed_live"],
                        push_suggested_count=stats["push_suggested"],
                        phone_updated_count=stats["phone_updated"],
                        uploaded_images=stats["uploaded_images"],
                        error_count=stats["errors"],
                        uploaded_bytes=stats["uploaded_bytes"],
                        status=final_status,
                    )
                except Exception:
                    pass
                stats["firestore_reads"] = int(fb.read_count)
                fb.close()

            try:
                if is_sentinel(get_clipboard_text()) and prev_clip and not is_sentinel(prev_clip):
                    set_clipboard_text(prev_clip)
            except Exception:
                pass

            self.status_changed.emit("Sẵn sàng")
            self.finished_summary.emit(stats)
