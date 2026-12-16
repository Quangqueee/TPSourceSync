from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

APP_NAME = "TPSourceSync"
APP_TITLE = "TP Source Sync — Hanoi Residences"
APP_VERSION = "2.7.0"
CURRENT_CONFIG_VERSION = 5

DEFAULT_ADB_CANDIDATES = [
    r"D:\LD_TTTK\LDPlayer\LDPlayer9\adb.exe",
    r"D:\LDPlayer\LDPlayer9\adb.exe",
    r"C:\LDPlayer\LDPlayer9\adb.exe",
    r"E:\LDPlayer\LDPlayer9\adb.exe",
    r"C:\TLCHelper\sdk\platform-tools\adb.exe",
]

DEFAULT_SERVICE_ACCOUNT_CANDIDATES = [
    r"D:\Workspace\Apartment\Apartment01\serviceAccountKey.json",
    r"D:\Workspace\Apartment\Apartment01\firebase-service-account.json",
]

DEFAULT_ENV_CANDIDATES = [
    r"D:\Workspace\Apartment\Apartment01\.env",
    r"D:\Workspace\Apartment\Apartment01\.env.local",
]

DEFAULT_LD_CONFIG_CANDIDATES = [
    r"D:\LD_TTTK\LDPlayer\LDPlayer9\vms\config\leidian0.config",
    r"D:\LDPlayer\LDPlayer9\vms\config\leidian0.config",
    r"C:\LDPlayer\LDPlayer9\vms\config\leidian0.config",
]


def get_app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    data_dir = Path(base) / APP_NAME
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_config_path() -> Path:
    return get_app_data_dir() / "config.json"


def get_db_path() -> Path:
    return get_app_data_dir() / "history.db"


def _read_env_var(var_name: str) -> str:
    for env_file in DEFAULT_ENV_CANDIDATES:
        p = Path(env_file)
        if not p.is_file():
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="ignore")
            m = re.search(
                rf"^{re.escape(var_name)}\s*=\s*[\"']?([^\"'\r\n]+)[\"']?",
                content,
                re.MULTILINE,
            )
            if m and m.group(1).strip():
                return m.group(1).strip()
        except Exception:
            pass
    return ""


def detect_adb_path() -> str:
    env_val = os.environ.get("LDPLAYER_ADB_PATH", "").strip()
    if env_val and Path(env_val).is_file():
        return env_val
    for candidate in DEFAULT_ADB_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return "adb"


def detect_service_account_path() -> str:
    env_val = os.environ.get("FIREBASE_SERVICE_ACCOUNT_PATH", "").strip()
    if env_val and Path(env_val).is_file():
        return env_val
    local_candidate = Path.cwd() / "serviceAccountKey.json"
    if local_candidate.is_file():
        return str(local_candidate)
    for candidate in DEFAULT_SERVICE_ACCOUNT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return ""


def detect_media_dir() -> str:
    for cfg in DEFAULT_LD_CONFIG_CANDIDATES:
        p = Path(cfg)
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            shared = str(data.get("statusSettings.sharedPictures") or "").strip()
            if shared:
                normalized = str(Path(shared))
                if Path(normalized).exists():
                    return normalized
        except Exception:
            pass
    if Path(r"D:\Nguon_Hang").exists():
        return r"D:\Nguon_Hang"
    return str(Path.home() / "Pictures")


def detect_admin_path() -> str:
    val = _read_env_var("NEXT_PUBLIC_ADMIN_SECRET_PATH")
    return val.strip("/") if val else "admin"


def detect_revalidate_secret() -> str:
    return _read_env_var("REVALIDATE_SECRET")


def detect_storage_bucket(service_account_path: str) -> str:
    if service_account_path and Path(service_account_path).is_file():
        try:
            sa = json.loads(Path(service_account_path).read_text(encoding="utf-8"))
            pid = str(sa.get("project_id") or "").strip()
            if pid:
                return f"{pid}.firebasestorage.app"
        except Exception:
            pass
    return "quang-apartment.firebasestorage.app"


@dataclass
class AppConfig:
    config_version: int = CURRENT_CONFIG_VERSION
    adb_path: str = ""
    device_serial: str = ""
    service_account_path: str = ""
    storage_bucket: str = ""
    media_dir: str = ""
    media_mode: str = "move"  # move | keep | delete
    web_base_url: str = "http://localhost:9002"
    web_admin_path: str = ""
    revalidate_secret: str = ""

    # Ảnh & dung lượng (max_storage_mb = 0 nghĩa là Không giới hạn)
    max_images: int = 20
    image_format: str = "webp"  # webp | jpeg
    max_image_width: int = 1600
    webp_quality: int = 78
    jpeg_quality: int = 82
    max_storage_mb: int = 20480  # 20 GB mặc định (0 = không giới hạn)

    # Tốc độ & độ ổn định tải ảnh
    delay_min_ms: int = 1800
    delay_max_ms: int = 3500
    download_timeout_s: float = 40.0
    download_settle_s: float = 5.5
    no_file_timeout_s: float = 14.0
    drain_wait_s: float = 1.6
    retry_download_if_zero: bool = True
    skip_if_no_images: bool = False

    # Chống trùng với căn đã đăng live trên website
    # warn_only (mặc định v2.3: vẫn tải bình thường, gắn cảnh báo) | skip_high | skip_any
    duplicate_policy: str = "warn_only"
    dedup_inbox_by_room: bool = False

    # Nhận diện trùng ảnh 3 lớp (UUID tên file + SHA-256 + dHash) trên dữ liệu TOOL đã quét
    image_dup_min_matches: int = 3
    image_dhash_max_dist: int = 6
    # push_suggestion | upload_with_warning | skip_pending_suggest_live
    image_dup_action: str = "push_suggestion"

    # Push lên đầu website: mặc định TẮT tự Push — đẩy gợi ý sang web để admin tự quyết định!
    auto_push_on_dup: bool = False
    auto_push_only_same_price: bool = True
    auto_push_min_age_hours: int = 12
    auto_push_cooldown_hours: int = 12

    # Tự động bổ sung SĐT (chỉ trường landlordPhoneNumber — Số liên hệ hiển thị)
    auto_backfill_missing_phone: bool = True
    auto_overwrite_different_phone: bool = False

    # Bộ lọc thống kê KPI bền vững ở tab Đồng bộ: session | today | 7d | 30d | all
    kpi_period: str = "today"

    # Lưu kho tri thức Raw-to-Structured cho tự động hóa sau này
    save_training_samples: bool = True

    # v2.4.0: Tối ưu ngày xác minh, tiết kiệm Firebase reads (SQLite delta mirror) & tự điền phí thông minh
    auto_verify_date_from_source: bool = True
    use_local_delta_cache: bool = True
    cache_full_refresh_hours: int = 168  # 7 ngày đối soát lại full 1 lần
    auto_reload_inbox_after_sync: bool = False  # Tắt mặc định để không đọc lại ~550+ nháp sau mỗi đợt
    apply_smart_fee_defaults: bool = False  # Giữ tương thích ngược config cũ (đã bỏ 4 ô điện/nước/mạng/dịch vụ)

    # Quy tắc chuẩn hóa nội dung khi lưu nháp
    strip_house_number: bool = True
    strip_ngach_to_ngo: bool = True
    strip_address_in_details: bool = True
    strip_phone_in_details: bool = True
    keep_source_code_in_details: bool = True
    include_room_in_exact_address: bool = False

    # Căn chỉnh thao tác lướt & tọa độ bấm thẻ trên LDPlayer (Calibration)
    auto_scroll_to_top_on_start: bool = True
    scroll_fraction: float = 0.56
    fast_scroll_fraction: float = 0.75
    tap_x_ratio: float = 0.62
    tap_y_offset: int = 90
    scroll_settle_ms: int = 850
    too_old_stop_threshold: int = 3
    retry_on_mismatch: bool = True

    # Ghi nhớ bộ lọc chạy gần nhất
    use_native_app_filter: bool = True
    last_source_tab: str = "chdv"
    last_limit: int = 10
    last_max_scrolls: int = 0
    last_stop_after_seen: int = 10
    last_districts: List[str] = field(default_factory=list)
    last_room_labels: List[str] = field(default_factory=list)

    # Đồng bộ từ Google Sheets + Google Drive
    gsheets_url: str = (
        "https://docs.google.com/spreadsheets/d/"
        "1KOT1rIn-UWTWIlKmbAJNposur8wBYnKwaWVlBE1MVgQ/edit?gid=0#gid=0"
    )
    gsheets_usd_rate: int = 25500
    gsheets_default_phone: str = ""
    gsheets_publish_mode: str = "draft"  # draft | direct_live
    gsheets_skip_no_images: bool = True

    def fill_auto_defaults(self) -> "AppConfig":
        if not self.adb_path or (
            self.adb_path != "adb" and not Path(self.adb_path).is_file()
        ):
            self.adb_path = detect_adb_path()
        if not self.service_account_path or not Path(self.service_account_path).is_file():
            detected_sa = detect_service_account_path()
            if detected_sa:
                self.service_account_path = detected_sa
        if not self.storage_bucket:
            self.storage_bucket = detect_storage_bucket(self.service_account_path)
        if not self.media_dir or not Path(self.media_dir).exists():
            self.media_dir = detect_media_dir()
        if not self.web_admin_path:
            self.web_admin_path = detect_admin_path()
        if not self.revalidate_secret:
            self.revalidate_secret = detect_revalidate_secret()
        self.media_mode = (
            self.media_mode if self.media_mode in ("move", "keep", "delete") else "move"
        )
        self.duplicate_policy = (
            self.duplicate_policy
            if self.duplicate_policy in ("skip_high", "skip_any", "warn_only")
            else "warn_only"
        )
        self.image_format = (
            self.image_format if self.image_format in ("webp", "jpeg") else "webp"
        )
        self.image_dup_action = (
            self.image_dup_action
            if self.image_dup_action
            in ("push_suggestion", "upload_with_warning", "skip_pending_suggest_live")
            else "push_suggestion"
        )
        self.kpi_period = (
            self.kpi_period
            if self.kpi_period in ("session", "today", "7d", "30d", "all")
            else "today"
        )
        self.max_images = max(1, min(20, int(self.max_images or 20)))
        self.max_image_width = max(800, min(3840, int(self.max_image_width or 1600)))
        self.webp_quality = max(45, min(95, int(self.webp_quality or 78)))
        self.jpeg_quality = max(50, min(95, int(self.jpeg_quality or 82)))
        raw_mb = int(self.max_storage_mb if self.max_storage_mb is not None else 20480)
        self.max_storage_mb = 0 if raw_mb <= 0 else max(100, min(512000, raw_mb))
        self.image_dup_min_matches = max(1, min(20, int(self.image_dup_min_matches or 3)))
        self.image_dhash_max_dist = max(0, min(20, int(self.image_dhash_max_dist if self.image_dhash_max_dist is not None else 6)))
        self.auto_push_min_age_hours = max(1, min(720, int(self.auto_push_min_age_hours or 12)))
        self.auto_push_cooldown_hours = max(1, min(720, int(self.auto_push_cooldown_hours or 12)))
        self.scroll_fraction = round(max(0.25, min(0.85, float(self.scroll_fraction or 0.56))), 2)
        self.fast_scroll_fraction = round(max(0.40, min(0.88, float(self.fast_scroll_fraction or 0.75))), 2)
        self.tap_x_ratio = round(max(0.15, min(0.90, float(self.tap_x_ratio or 0.62))), 2)
        self.tap_y_offset = max(30, min(260, int(self.tap_y_offset or 90)))
        self.scroll_settle_ms = max(250, min(3000, int(self.scroll_settle_ms or 850)))
        self.too_old_stop_threshold = max(1, min(20, int(self.too_old_stop_threshold or 3)))
        self.cache_full_refresh_hours = max(
            12, min(720, int(self.cache_full_refresh_hours or 168))
        )
        self.last_limit = max(1, min(1000, int(self.last_limit or 10)))
        self.last_max_scrolls = 0
        try:
            self.gsheets_usd_rate = max(
                15000, min(40000, int(self.gsheets_usd_rate or 25500))
            )
        except (TypeError, ValueError):
            self.gsheets_usd_rate = 25500
        self.gsheets_publish_mode = (
            self.gsheets_publish_mode
            if self.gsheets_publish_mode in ("draft", "direct_live")
            else "draft"
        )
        self.gsheets_url = str(self.gsheets_url or "").strip()
        self.gsheets_default_phone = str(self.gsheets_default_phone or "").strip()
        self.gsheets_skip_no_images = bool(self.gsheets_skip_no_images)
        return self

    def draft_inbox_url(self) -> str:
        base = self.web_base_url.rstrip("/")
        admin = self.web_admin_path.strip("/")
        return f"{base}/{admin}/drafts" if admin else f"{base}/drafts"

    def draft_review_url(self, draft_id: str) -> str:
        base = self.web_base_url.rstrip("/")
        admin = self.web_admin_path.strip("/")
        prefix = f"{base}/{admin}" if admin else base
        return f"{prefix}/apartments/new?draftId={draft_id}"

    def web_apartments_url(self) -> str:
        base = self.web_base_url.rstrip("/")
        admin = self.web_admin_path.strip("/")
        return f"{base}/{admin}/apartments" if admin else f"{base}/apartments"

    def apartment_public_url(self, apartment_id: str) -> str:
        base = self.web_base_url.rstrip("/")
        return f"{base}/apartments/{apartment_id}"

    def apartment_edit_url(self, apartment_id: str) -> str:
        base = self.web_base_url.rstrip("/")
        admin = self.web_admin_path.strip("/")
        prefix = f"{base}/{admin}" if admin else base
        return f"{prefix}/apartments/{apartment_id}/edit"

    def save(self, config_path: Optional[Path] = None) -> None:
        path = config_path or get_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, config_path: Optional[Path] = None) -> "AppConfig":
        path = config_path or get_config_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                valid_keys = set(cls.__dataclass_fields__.keys())
                filtered = {k: v for k, v in raw.items() if k in valid_keys}
                loaded_ver = int(raw.get("config_version") or 1)
                migrated = False
                if loaded_ver < 2:
                    # v2.2+: không ghép tên phòng / dạng phòng vào Địa chỉ chính xác
                    filtered["include_room_in_exact_address"] = False
                    migrated = True
                if loaded_ver < 3:
                    # v2.3+: tắt Auto-Push (đẩy gợi ý lên web), nới lỏng check trùng (warn_only),
                    # chuyển WebP tiết kiệm ~40%, nâng ngưỡng mềm 300 MB -> 20 GB, bật tự điền SĐT thiếu.
                    filtered["auto_push_on_dup"] = False
                    filtered["duplicate_policy"] = "warn_only"
                    filtered["dedup_inbox_by_room"] = False
                    filtered["auto_backfill_missing_phone"] = True
                    filtered["image_format"] = "webp"
                    if int(filtered.get("max_storage_mb") or 300) <= 500:
                        filtered["max_storage_mb"] = 20480
                    if int(filtered.get("max_image_width") or 1920) == 1920:
                        filtered["max_image_width"] = 1600
                    migrated = True
                if loaded_ver < 4:
                    # v2.4+: tự lấy ngày xác nhận còn trống từ ngày đăng TP Source, bật cache SQLite + Delta Sync,
                    # tắt auto-reload Hộp thư nháp sau mỗi đợt để tiết kiệm >95% Firebase reads, bật auto điền phí thiếu.
                    filtered.setdefault("auto_verify_date_from_source", True)
                    filtered.setdefault("use_local_delta_cache", True)
                    filtered.setdefault("cache_full_refresh_hours", 168)
                    filtered["auto_reload_inbox_after_sync"] = False
                    filtered.setdefault("apply_smart_fee_defaults", True)
                    migrated = True
                if loaded_ver < 5:
                    # v2.7+: nâng giới hạn ảnh tối đa mỗi căn lên 20 ảnh (đồng bộ với Website)
                    if int(filtered.get("max_images") or 15) == 15:
                        filtered["max_images"] = 20
                    migrated = True
                if migrated:
                    filtered["config_version"] = CURRENT_CONFIG_VERSION
                cfg = cls(**filtered).fill_auto_defaults()
                if migrated:
                    cfg.save(path)
                return cfg
            except Exception:
                pass
        cfg = cls().fill_auto_defaults()
        cfg.save(path)
        return cfg
