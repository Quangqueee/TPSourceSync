from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.adb_client import AdbClient
from core.config import APP_TITLE, APP_VERSION, AppConfig
from core.database import LocalDatabase
from core.firebase_client import FirebaseRestClient, format_bytes
from core.media_manager import backfill_local_media_fingerprints
from core.parser import TARGET_PACKAGE, format_storage_limit_mb
from .tab_inbox import InboxTab
from .tab_phone_backfill import PhoneBackfillTab
from .tab_settings import SettingsTab
from .tab_sheets_sync import SheetsSyncTab
from .tab_storage import StorageTab
from .tab_sync import SyncTab
from .tab_web_push import WebPushAndLearningTab
from .theme import resource_path


class _HealthWorker(QThread):
    done = pyqtSignal(dict)

    def __init__(self, cfg: AppConfig, db: Optional[LocalDatabase] = None, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.db = db

    def run(self) -> None:
        res: Dict[str, Any] = {
            "adb_ok": False,
            "adb_text": "ADB: Chưa kết nối",
            "app_ok": False,
            "app_text": "TP Source: Chưa mở",
            "fb_ok": False,
            "fb_text": "Firebase: Chưa cấu hình",
            "storage_bytes": -1,
        }
        try:
            adb = AdbClient(self.cfg.adb_path, self.cfg.device_serial)
            serial, _, _ = adb.connect()
            res["adb_ok"] = True
            res["adb_text"] = f"ADB: {serial}"
            pkg, _ = adb.get_focused_package()
            if pkg == TARGET_PACKAGE:
                res["app_ok"] = True
                res["app_text"] = "TP Source: Sẵn sàng"
            else:
                res["app_text"] = "TP Source: Chưa focus"
        except Exception:
            res["adb_text"] = "ADB: Offline"
            res["app_text"] = "TP Source: —"

        if self.cfg.service_account_path and Path(self.cfg.service_account_path).is_file():
            try:
                fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
                try:
                    objs = fb.list_storage_objects()
                    total_b = sum(int(o["size"]) for o in objs)
                    res["fb_ok"] = True
                    res["fb_text"] = f"Firebase: {fb.project_id}"
                    res["storage_bytes"] = total_b
                finally:
                    fb.close()
            except Exception:
                res["fb_text"] = "Firebase: Lỗi kết nối"

        # Tự nạp vân tay ảnh 3 lớp từ _synced nếu lần đầu nâng cấp lên v2.3.0
        if self.db is not None and self.cfg.media_dir and Path(self.cfg.media_dir).is_dir():
            try:
                cnt = self.db.get_fingerprint_counts()
                if cnt["images"] == 0:
                    backfill_local_media_fingerprints(self.cfg.media_dir, self.db)
            except Exception:
                pass

        self.done.emit(res)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = AppConfig.load()
        self.db = LocalDatabase()
        self._health_worker: Optional[_HealthWorker] = None
        self._inbox_loaded_once = False

        self.setWindowTitle(f"{APP_TITLE} v{APP_VERSION}")
        self.resize(1240, 800)
        self.setMinimumSize(1020, 660)

        ico_path = resource_path("assets/icon.ico")
        if ico_path.is_file():
            self.setWindowIcon(QIcon(str(ico_path)))

        self._build_ui()
        self.check_health()

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header bar
        header = QWidget()
        header.setObjectName("HeaderBar")
        header.setFixedHeight(62)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 8, 18, 8)
        hl.setSpacing(12)

        png_path = resource_path("assets/icon.png")
        if png_path.is_file():
            logo = QLabel()
            logo.setPixmap(QPixmap(str(png_path)).scaled(36, 36))
            hl.addWidget(logo)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        t_lbl = QLabel("TP Source Sync")
        t_lbl.setObjectName("AppTitle")
        s_lbl = QLabel(f"Hanoi Residences · LDPlayer 9 & Google Sheets → Website · v{APP_VERSION}")
        s_lbl.setObjectName("AppSubtitle")
        title_col.addWidget(t_lbl)
        title_col.addWidget(s_lbl)
        hl.addLayout(title_col)
        hl.addStretch()

        self.pill_adb = QLabel("ADB: Đang kiểm tra...")
        self.pill_app = QLabel("TP Source: ...")
        self.pill_fb = QLabel("Firebase: ...")
        self.pill_storage = QLabel("Storage: ...")
        for p in (self.pill_adb, self.pill_app, self.pill_fb, self.pill_storage):
            p.setProperty("class", "PillNeutral")
            hl.addWidget(p)

        btn_recheck = QPushButton("↻ Kiểm tra")
        btn_recheck.clicked.connect(self.check_health)
        hl.addWidget(btn_recheck)
        root.addWidget(header)

        # Tabs
        tab_wrap = QWidget()
        twl = QVBoxLayout(tab_wrap)
        twl.setContentsMargins(12, 10, 12, 4)

        self.tabs = QTabWidget()
        self.tab_sync = SyncTab(self.cfg, self.db, self)
        self.tab_sheets_sync = SheetsSyncTab(self.cfg, self.db, self)
        self.tab_inbox = InboxTab(self.cfg, self.db, self)
        self.tab_phone_backfill = PhoneBackfillTab(self.cfg, self.db, self)
        self.tab_web_push = WebPushAndLearningTab(self.cfg, self.db, self)
        self.tab_storage = StorageTab(self.cfg, self.db, self)
        self.tab_settings = SettingsTab(self.cfg, self.db, self)

        self.tabs.addTab(self.tab_sync, "⚡  Đồng bộ LDPlayer")
        self.tabs.addTab(self.tab_sheets_sync, "📊  Google Sheets")
        self.tabs.addTab(self.tab_inbox, "📥  Hộp thư nháp && Xóa sạch")
        self.tabs.addTab(self.tab_phone_backfill, "📞  Cập nhật SĐT cũ")
        self.tabs.addTab(self.tab_web_push, "🚀  Kiểm soát Web && Push")
        self.tabs.addTab(self.tab_storage, "💾  Dung lượng && Lịch sử")
        self.tabs.addTab(self.tab_settings, "⚙  Cài đặt")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        twl.addWidget(self.tabs)
        root.addWidget(tab_wrap, 1)
        self.setCentralWidget(central)

        # Status bar
        sb = QStatusBar()
        sb.showMessage("Sẵn sàng")
        self.setStatusBar(sb)

        # Wire cross-tab signals
        self.tab_sync.status_signal.connect(sb.showMessage)
        self.tab_sheets_sync.status_signal.connect(sb.showMessage)
        self.tab_inbox.status_signal.connect(sb.showMessage)
        self.tab_phone_backfill.status_signal.connect(sb.showMessage)
        self.tab_web_push.status_signal.connect(sb.showMessage)
        self.tab_storage.status_signal.connect(sb.showMessage)
        self.tab_sync.storage_bytes_changed.connect(self._update_storage_pill)
        self.tab_sheets_sync.storage_bytes_changed.connect(self._update_storage_pill)
        self.tab_storage.storage_bytes_changed.connect(self._update_storage_pill)
        self.tab_sync.sync_completed.connect(self._on_sync_completed)
        self.tab_sheets_sync.sync_completed.connect(self._on_sync_completed)
        self.tab_phone_backfill.phones_updated.connect(self._on_phones_updated)
        self.tab_inbox.data_mutated.connect(self.tab_storage.reload_local_views)
        self.tab_storage.data_mutated.connect(self.tab_inbox.reload_from_firebase)
        self.tab_settings.config_saved.connect(self._on_config_saved)

    def _set_pill(self, label: QLabel, text: str, cls: str) -> None:
        label.setText(text)
        label.setProperty("class", cls)
        label.style().unpolish(label)
        label.style().polish(label)

    def _update_storage_pill(self, total_bytes: int) -> None:
        limit_mb = int(self.cfg.max_storage_mb or 0)
        if limit_mb <= 0:
            self._set_pill(
                self.pill_storage,
                f"Storage: {format_bytes(total_bytes)} (Không giới hạn)",
                "PillOk",
            )
            return
        cap_bytes = limit_mb * 1024 * 1024
        ratio = total_bytes / cap_bytes
        cls = "PillErr" if ratio >= 0.9 else ("PillWarn" if ratio >= 0.7 else "PillOk")
        self._set_pill(
            self.pill_storage,
            f"Storage: {format_bytes(total_bytes)} / {format_storage_limit_mb(limit_mb)}",
            cls,
        )

    def check_health(self) -> None:
        if self._health_worker and self._health_worker.isRunning():
            return
        self._health_worker = _HealthWorker(self.cfg, self.db, self)
        self._health_worker.done.connect(self._on_health_done)
        self._health_worker.start()

    def _on_health_done(self, r: Dict[str, Any]) -> None:
        self._set_pill(self.pill_adb, r["adb_text"], "PillOk" if r["adb_ok"] else "PillErr")
        self._set_pill(
            self.pill_app,
            r["app_text"],
            "PillOk" if r["app_ok"] else ("PillWarn" if r["adb_ok"] else "PillNeutral"),
        )
        self._set_pill(self.pill_fb, r["fb_text"], "PillOk" if r["fb_ok"] else "PillErr")
        if r["storage_bytes"] >= 0:
            self._update_storage_pill(int(r["storage_bytes"]))
        else:
            self._set_pill(self.pill_storage, "Storage: —", "PillNeutral")

    def _on_tab_changed(self, idx: int) -> None:
        cur = self.tabs.widget(idx)
        if cur is self.tab_inbox and not self._inbox_loaded_once:
            self._inbox_loaded_once = True
            self.tab_inbox.reload_from_firebase()
        elif cur is self.tab_web_push:
            self.tab_web_push.reload_local_tables()
        elif cur is self.tab_storage:
            self.tab_storage.reload_local_views()

    def _on_phones_updated(self, _summary: dict) -> None:
        self.tab_web_push.reload_local_tables()
        self.tab_settings.refresh_cache_label()

    def _on_sync_completed(self, stats: dict) -> None:
        self.tab_storage.reload_local_views()
        self.tab_web_push.reload_local_tables()
        self.tab_settings.refresh_cache_label()
        if int(stats.get("created") or 0) > 0 or int(stats.get("push_suggested") or 0) > 0:
            if self.cfg.auto_reload_inbox_after_sync:
                self._inbox_loaded_once = True
                self.tab_inbox.reload_from_firebase()
            elif self._inbox_loaded_once:
                # Cập nhật ngay từ SQLite inbox_cache (0 Firestore reads!)
                self.tab_inbox.reload_from_local_cache()

    def _on_config_saved(self) -> None:
        self.tab_sync.refresh_policy_hint()
        self.check_health()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            self.tab_sync.is_running()
            or self.tab_sheets_sync.is_running()
            or self.tab_phone_backfill.is_running()
        ):
            reply = QMessageBox.question(
                self,
                "Đang chạy tác vụ",
                "Tool đang chạy đồng bộ hoặc cập nhật SĐT. Bạn có chắc muốn dừng an toàn và thoát?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if self.tab_sync.is_running():
                self.tab_sync.stop_sync()
                if self.tab_sync.worker:
                    self.tab_sync.worker.wait(4000)
            if self.tab_sheets_sync.is_running():
                self.tab_sheets_sync.stop_sync()
                if self.tab_sheets_sync.worker:
                    self.tab_sheets_sync.worker.wait(4000)
            if self.tab_phone_backfill.is_running():
                self.tab_phone_backfill.stop_job()
                if self.tab_phone_backfill.worker:
                    self.tab_phone_backfill.worker.wait(4000)
        event.accept()
