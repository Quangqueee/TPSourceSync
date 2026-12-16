from __future__ import annotations

import html
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PyQt6.QtCore import QDate, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.firebase_client import format_bytes
from core.parser import HANOI_DISTRICTS, TP_SOURCE_ROOM_FILTERS, format_storage_limit_mb
from core.sync_worker import SyncJobOptions, SyncWorker


def _make_kpi(label_text: str, value_text: str, color: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setProperty("class", "KpiCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(2)
    lbl = QLabel(label_text)
    lbl.setStyleSheet("color: #6b7280; font-size: 11px; font-weight: 600;")
    val = QLabel(value_text)
    val.setStyleSheet(f"color: {color}; font-size: 20px; font-weight: 800;")
    lay.addWidget(lbl)
    lay.addWidget(val)
    return card, val


class SyncTab(QWidget):
    status_signal = pyqtSignal(str)
    sync_completed = pyqtSignal(dict)
    storage_bytes_changed = pyqtSignal(int)

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self.worker: Optional[SyncWorker] = None
        self._is_paused = False
        self._district_buttons: Dict[str, QPushButton] = {}
        self._room_buttons: Dict[str, QPushButton] = {}
        self._kpi_period_buttons: Dict[str, QPushButton] = {}
        self._session_stats: Dict[str, int] = {
            "batches": 0,
            "created": 0,
            "pushed_live": 0,
            "push_suggested": 0,
            "phone_updated": 0,
            "skipped_total": 0,
            "uploaded_images": 0,
            "uploaded_bytes": 0,
            "errors": 0,
        }
        self._live_run_stats: Optional[Dict[str, int]] = None
        self._build_ui()
        self._load_defaults()
        self.refresh_kpi_display()

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 8)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)
        root.addWidget(splitter)

        # ===== LEFT PANEL: CONTROLS =====
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setMinimumWidth(365)
        left_scroll.setMaximumWidth(450)

        left_wrap = QWidget()
        left_lay = QVBoxLayout(left_wrap)
        left_lay.setContentsMargins(0, 0, 4, 0)
        left_lay.setSpacing(10)

        # Card 1: Chế độ & giới hạn
        mode_card = QFrame()
        mode_card.setProperty("class", "Card")
        mc = QVBoxLayout(mode_card)
        mc.setContentsMargins(14, 12, 14, 12)
        mc.setSpacing(8)
        t1 = QLabel("1. Chế độ & Số lượng")
        t1.setProperty("class", "SectionTitle")
        mc.addWidget(t1)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Tự cuộn danh sách TP Source", "list")
        self.mode_combo.addItem("Chỉ 1 căn đang mở chi tiết", "single")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mc.addWidget(self.mode_combo)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        grid.addWidget(QLabel("Số căn mới tối đa:"), 0, 0)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 1000)
        self.limit_spin.setValue(10)
        self.limit_spin.setToolTip("Tối đa 1000 căn mới mỗi đợt (không giới hạn số lần cuộn).")
        grid.addWidget(self.limit_spin, 0, 1)

        grid.addWidget(QLabel("Dừng sau N căn trùng:"), 1, 0)
        self.stop_seen_spin = QSpinBox()
        self.stop_seen_spin.setRange(0, 100)
        self.stop_seen_spin.setSpecialValueText("Không tự dừng")
        self.stop_seen_spin.setValue(10)
        grid.addWidget(self.stop_seen_spin, 1, 1)

        mc.addLayout(grid)
        left_lay.addWidget(mode_card)

        # Card 2: Khoảng ngày đăng tải
        date_card = QFrame()
        date_card.setProperty("class", "Card")
        dc = QVBoxLayout(date_card)
        dc.setContentsMargins(14, 12, 14, 12)
        dc.setSpacing(8)
        t2 = QLabel("2. Chọn khoảng ngày đăng tải")
        t2.setProperty("class", "SectionTitle")
        dc.addWidget(t2)

        self.use_date_cb = QCheckBox("Lọc căn trên app TP Source theo khoảng ngày")
        self.use_date_cb.toggled.connect(self._on_date_toggle)
        dc.addWidget(self.use_date_cb)

        dr_row = QHBoxLayout()
        dr_row.setSpacing(6)
        self.date_from = QDateEdit(QDate.currentDate().addDays(-2))
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("dd/MM/yyyy")
        self.date_to = QDateEdit(QDate.currentDate())
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("dd/MM/yyyy")
        dr_row.addWidget(QLabel("Từ:"))
        dr_row.addWidget(self.date_from, 1)
        dr_row.addWidget(QLabel("Đến:"))
        dr_row.addWidget(self.date_to, 1)
        dc.addLayout(dr_row)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        for label, days_back, to_offset in [
            ("Hôm nay", 0, 0),
            ("Hôm qua", 1, 1),
            ("3 ngày", 2, 0),
            ("7 ngày", 6, 0),
            ("30 ngày", 29, 0),
        ]:
            btn = QPushButton(label)
            btn.setProperty("class", "QuickDateBtn")
            btn.clicked.connect(
                lambda _=False, dbk=days_back, toff=to_offset: self._apply_date_preset(dbk, toff)
            )
            preset_row.addWidget(btn)
        dc.addLayout(preset_row)

        verify_tip = (
            "Gán vào trường 'Ngày xác minh còn trống' (availabilityCheckedAt) trên website.\n"
            "• Khuyên dùng: Tự lấy đúng ngày đăng của từng căn trên app TP Source.\n"
            "• Trong vòng 30 ngày kể từ mốc này: web hiển thị trạng thái 'Đang trống'.\n"
            "• Sau 30 ngày chưa xác nhận/push lại: web tự chuyển sang 'Cần xác nhận còn trống'."
        )
        self.auto_verify_date_cb = QCheckBox(
            "Tự lấy ngày xác nhận theo ngày đăng TP Source"
        )
        self.auto_verify_date_cb.setToolTip(verify_tip)
        self.auto_verify_date_cb.toggled.connect(self._on_auto_verify_toggle)
        dc.addWidget(self.auto_verify_date_cb)

        verify_row = QHBoxLayout()
        verify_lbl = QLabel("Ngày dự phòng / thủ công:")
        verify_lbl.setToolTip(verify_tip)
        verify_row.addWidget(verify_lbl)
        self.verify_date = QDateEdit(QDate.currentDate())
        self.verify_date.setCalendarPopup(True)
        self.verify_date.setDisplayFormat("dd/MM/yyyy")
        self.verify_date.setToolTip(verify_tip)
        verify_row.addWidget(self.verify_date, 1)
        dc.addLayout(verify_row)

        verify_hint = QLabel(
            "Mốc 30 ngày để web hiển thị 'Đang trống' (sau 30 ngày tự chuyển 'Cần xác nhận'). "
            "Khi bật tự động, mỗi căn lấy đúng ngày đăng trên TP Source."
        )
        verify_hint.setWordWrap(True)
        verify_hint.setStyleSheet("font-size: 11px; color: #6b7280;")
        dc.addWidget(verify_hint)

        left_lay.addWidget(date_card)

        # Card 3: Bộ lọc trực tiếp trên TP Source (Quận / Loại phòng / Giá)
        dist_card = QFrame()
        dist_card.setProperty("class", "Card")
        dic = QVBoxLayout(dist_card)
        dic.setContentsMargins(14, 12, 14, 12)
        dic.setSpacing(8)
        dh = QHBoxLayout()
        t3 = QLabel("3. Lọc Quận, Loại phòng & Giá")
        t3.setProperty("class", "SectionTitle")
        dh.addWidget(t3)
        dh.addStretch()
        btn_clear_d = QPushButton("Xóa lọc")
        btn_clear_d.setProperty("class", "QuickDateBtn")
        btn_clear_d.clicked.connect(self._clear_districts)
        dh.addWidget(btn_clear_d)
        dic.addLayout(dh)

        src_row = QHBoxLayout()
        src_row.addWidget(QLabel("Tab app:"))
        self.source_tab_combo = QComboBox()
        self.source_tab_combo.addItem("CHDV (mặc định)", "chdv")
        self.source_tab_combo.addItem("8s", "8s")
        self.source_tab_combo.addItem("Yêu thích", "yeu thich")
        self.source_tab_combo.addItem("Giữ nguyên trên app", "keep")
        src_row.addWidget(self.source_tab_combo, 1)
        dic.addLayout(src_row)

        self.use_native_filter_cb = QCheckBox(
            "Tự bấm nút Bộ lọc gốc góc trên phải app TP Source"
        )
        self.use_native_filter_cb.setToolTip(
            "Tool tự mở popup Bộ lọc trên TP Source, tick các quận/loại phòng/giá bạn chọn và bấm Áp dụng trước khi quét."
        )
        dic.addWidget(self.use_native_filter_cb)

        d_grid = QGridLayout()
        d_grid.setSpacing(5)
        for idx, dist_name in enumerate(HANOI_DISTRICTS):
            chip = QPushButton(dist_name)
            chip.setCheckable(True)
            chip.setProperty("class", "DistrictChip")
            self._district_buttons[dist_name] = chip
            d_grid.addWidget(chip, idx // 3, idx % 3)
        dic.addLayout(d_grid)

        room_lbl = QLabel("Loại phòng (trống = tất cả):")
        room_lbl.setProperty("class", "Muted")
        dic.addWidget(room_lbl)
        r_grid = QGridLayout()
        r_grid.setSpacing(4)
        for idx, (r_label, _) in enumerate(TP_SOURCE_ROOM_FILTERS):
            r_chip = QPushButton(r_label)
            r_chip.setCheckable(True)
            r_chip.setProperty("class", "DistrictChip")
            self._room_buttons[r_label] = r_chip
            r_grid.addWidget(r_chip, idx // 4, idx % 4)
        dic.addLayout(r_grid)

        pr_row = QHBoxLayout()
        pr_row.addWidget(QLabel("Giá (tr):"))
        self.price_from_edit = QLineEdit()
        self.price_from_edit.setPlaceholderText("Từ (VD: 5)")
        self.price_to_edit = QLineEdit()
        self.price_to_edit.setPlaceholderText("Đến (VD: 12)")
        pr_row.addWidget(self.price_from_edit, 1)
        pr_row.addWidget(QLabel("–"))
        pr_row.addWidget(self.price_to_edit, 1)
        dic.addLayout(pr_row)

        left_lay.addWidget(dist_card)

        # Card 4: Tùy chọn & Nút chạy
        run_card = QFrame()
        run_card.setProperty("class", "Card")
        rc = QVBoxLayout(run_card)
        rc.setContentsMargins(14, 12, 14, 12)
        rc.setSpacing(7)

        self.dry_run_cb = QCheckBox("Chạy thử (Dry-run — không tải ảnh, không ghi Firebase)")
        self.ignore_hist_cb = QCheckBox("Bỏ qua lịch sử quét local (vẫn check trùng Firestore)")
        rc.addWidget(self.dry_run_cb)
        rc.addWidget(self.ignore_hist_cb)

        self.policy_hint = QLabel("")
        self.policy_hint.setWordWrap(True)
        self.policy_hint.setStyleSheet(
            "background:#f8fafc; border:1px solid #e2e8f0; border-radius:6px; padding:6px 8px; color:#475569; font-size:11px;"
        )
        rc.addWidget(self.policy_hint)

        self.start_btn = QPushButton("▶  Bắt đầu đồng bộ")
        self.start_btn.setObjectName("PrimaryBtn")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.start_sync)
        rc.addWidget(self.start_btn)

        ctrl_row = QHBoxLayout()
        self.pause_btn = QPushButton("⏸  Tạm dừng")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn = QPushButton("■  Dừng an toàn")
        self.stop_btn.setObjectName("DangerOutlineBtn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_sync)
        ctrl_row.addWidget(self.pause_btn, 1)
        ctrl_row.addWidget(self.stop_btn, 1)
        rc.addLayout(ctrl_row)

        self.open_web_btn = QPushButton("🌐  Mở Hộp thư nháp trên web")
        self.open_web_btn.clicked.connect(
            lambda: webbrowser.open(self.cfg.draft_inbox_url())
        )
        rc.addWidget(self.open_web_btn)

        left_lay.addWidget(run_card)
        left_lay.addStretch()
        left_scroll.setWidget(left_wrap)
        splitter.addWidget(left_scroll)

        # ===== RIGHT PANEL: KPI + LIVE PREVIEW + LOG =====
        right_widget = QWidget()
        right_lay = QVBoxLayout(right_widget)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(10)

        # KPI timeframe bar (bền vững qua SQLite, không bị mất khi tắt app)
        kpi_bar = QHBoxLayout()
        kpi_bar.setSpacing(6)
        kb_lbl = QLabel("Thống kê:")
        kb_lbl.setStyleSheet("color:#4b5563; font-size:11px; font-weight:700;")
        kpi_bar.addWidget(kb_lbl)
        for p_key, p_lbl in [
            ("session", "Lần mở này"),
            ("today", "Hôm nay"),
            ("7d", "7 ngày qua"),
            ("30d", "30 ngày qua"),
            ("all", "Tất cả"),
        ]:
            pb = QPushButton(p_lbl)
            pb.setCheckable(True)
            pb.setProperty("class", "DistrictChip")
            pb.setStyleSheet(
                "QPushButton { padding: 3px 10px; font-size: 11px; border-radius: 12px; }"
            )
            pb.clicked.connect(lambda _=False, k=p_key: self._set_kpi_period(k))
            self._kpi_period_buttons[p_key] = pb
            kpi_bar.addWidget(pb)
        kpi_bar.addStretch()
        self.kpi_meta_lbl = QLabel("")
        self.kpi_meta_lbl.setStyleSheet("color:#6b7280; font-size:11px;")
        kpi_bar.addWidget(self.kpi_meta_lbl)
        right_lay.addLayout(kpi_bar)

        # KPI row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        c1, self.kpi_created = _make_kpi("NHÁP MỚI", "0", "#059669")
        c2, self.kpi_pushed = _make_kpi("GỢI Ý PUSH / PUSH", "0", "#7c3aed")
        c3, self.kpi_skipped = _make_kpi("BỎ QUA / TRÙNG", "0", "#2563eb")
        c4, self.kpi_media = _make_kpi("ẢNH ĐÃ UPLOAD", "0 (0 B)", "#b88f1d")
        c5, self.kpi_errors = _make_kpi("LỖI", "0", "#dc2626")
        for c in (c1, c2, c3, c4, c5):
            kpi_row.addWidget(c, 1)
        right_lay.addLayout(kpi_row)

        # Progress card
        prog_card = QFrame()
        prog_card.setProperty("class", "Card")
        pl = QVBoxLayout(prog_card)
        pl.setContentsMargins(14, 10, 14, 10)
        pl.setSpacing(6)
        pr_head = QHBoxLayout()
        self.prog_label = QLabel("Sẵn sàng đồng bộ — mở app TP Source trên LDPlayer 9 rồi bấm Bắt đầu.")
        self.prog_label.setStyleSheet("font-weight: 600; color: #1f2937; font-size: 12px;")
        self.batch_label = QLabel("")
        self.batch_label.setStyleSheet("color: #6b7280; font-family: Consolas, monospace; font-size: 11px;")
        pr_head.addWidget(self.prog_label, 1)
        pr_head.addWidget(self.batch_label)
        pl.addLayout(pr_head)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 10)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m căn")
        pl.addWidget(self.progress_bar)
        right_lay.addWidget(prog_card)

        # Live Current Apartment Preview Card
        prev_card = QFrame()
        prev_card.setProperty("class", "Card")
        pvl = QHBoxLayout(prev_card)
        pvl.setContentsMargins(14, 12, 14, 12)
        pvl.setSpacing(14)

        self.thumb_label = QLabel("Chưa có\nảnh xem trước")
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setFixedSize(168, 126)
        self.thumb_label.setStyleSheet(
            "background:#f3f4f6; border:1px solid #e5e7eb; border-radius:8px; color:#9ca3af; font-size:11px;"
        )
        pvl.addWidget(self.thumb_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        self.prev_step = QLabel("Đang chờ chạy...")
        self.prev_step.setStyleSheet(
            "color:#92400e; background:#fef3c7; border-radius:4px; padding:2px 8px; font-size:11px; font-weight:700;"
        )
        self.prev_step.setSizePolicy(
            self.prev_step.sizePolicy().horizontalPolicy(),
            self.prev_step.sizePolicy().verticalPolicy(),
        )
        step_row = QHBoxLayout()
        step_row.addWidget(self.prev_step)
        step_row.addStretch()
        self.prev_code = QLabel("")
        self.prev_code.setStyleSheet(
            "font-family: Consolas, monospace; font-weight:700; color:#111827; font-size:12px;"
        )
        step_row.addWidget(self.prev_code)
        info_col.addLayout(step_row)

        self.prev_title = QLabel("Địa chỉ hiển thị: —")
        self.prev_title.setStyleSheet("font-size: 14px; font-weight: 700; color: #111827;")
        self.prev_title.setWordWrap(True)
        info_col.addWidget(self.prev_title)

        self.prev_exact = QLabel("Địa chỉ chính xác: —")
        self.prev_exact.setStyleSheet("font-size: 12px; color: #4b5563;")
        self.prev_exact.setWordWrap(True)
        info_col.addWidget(self.prev_exact)

        self.prev_specs = QLabel("Giá: — · DT: — · Loại: — · Quận: — · SĐT: —")
        self.prev_specs.setStyleSheet("font-size: 12px; color: #1f2937; font-weight: 600;")
        info_col.addWidget(self.prev_specs)

        self.prev_dup = QLabel("")
        self.prev_dup.setStyleSheet("font-size: 11px; color: #c2410c; font-weight: 600;")
        self.prev_dup.setVisible(False)
        info_col.addWidget(self.prev_dup)

        img_bar_row = QHBoxLayout()
        self.img_prog_label = QLabel("Ảnh căn hiện tại: 0/0")
        self.img_prog_label.setStyleSheet("font-size: 11px; color: #6b7280;")
        self.img_prog_bar = QProgressBar()
        self.img_prog_bar.setMaximumHeight(12)
        self.img_prog_bar.setTextVisible(False)
        self.img_prog_bar.setRange(0, 1)
        self.img_prog_bar.setValue(0)
        img_bar_row.addWidget(self.img_prog_label)
        img_bar_row.addWidget(self.img_prog_bar, 1)
        info_col.addLayout(img_bar_row)

        pvl.addLayout(info_col, 1)
        right_lay.addWidget(prev_card)

        # Live Log Console
        log_card = QFrame()
        log_card.setProperty("class", "Card")
        ll = QVBoxLayout(log_card)
        ll.setContentsMargins(12, 10, 12, 10)
        ll.setSpacing(6)
        lh = QHBoxLayout()
        tl = QLabel("Nhật ký hoạt động (Realtime)")
        tl.setProperty("class", "SectionTitle")
        lh.addWidget(tl)
        lh.addStretch()
        note_clip = QLabel("⚠ Không copy text khác trên Windows khi tool đang chạy")
        note_clip.setStyleSheet("color:#b45309; font-size:11px;")
        lh.addWidget(note_clip)
        self.log_view = QTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)

        btn_copy_log = QPushButton("Copy log")
        btn_copy_log.setProperty("class", "QuickDateBtn")
        btn_copy_log.clicked.connect(
            lambda: QApplication.clipboard().setText(self.log_view.toPlainText())
        )
        btn_clear_log = QPushButton("Xóa log")
        btn_clear_log.setProperty("class", "QuickDateBtn")
        btn_clear_log.clicked.connect(lambda: self.log_view.clear())
        lh.addWidget(btn_copy_log)
        lh.addWidget(btn_clear_log)
        ll.addLayout(lh)

        ll.addWidget(self.log_view, 1)
        right_lay.addWidget(log_card, 1)

        splitter.addWidget(right_widget)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

    def _load_defaults(self) -> None:
        self.limit_spin.setValue(self.cfg.last_limit)
        self.stop_seen_spin.setValue(self.cfg.last_stop_after_seen)
        idx_tab = self.source_tab_combo.findData(self.cfg.last_source_tab)
        self.source_tab_combo.setCurrentIndex(idx_tab if idx_tab >= 0 else 0)
        self.use_native_filter_cb.setChecked(self.cfg.use_native_app_filter)
        self.auto_verify_date_cb.setChecked(self.cfg.auto_verify_date_from_source)
        self._on_auto_verify_toggle(self.cfg.auto_verify_date_from_source)
        for name, btn in self._district_buttons.items():
            btn.setChecked(name in self.cfg.last_districts)
        for r_lbl, btn in self._room_buttons.items():
            btn.setChecked(r_lbl in self.cfg.last_room_labels)
        self._on_date_toggle(False)
        self.refresh_policy_hint()

    def refresh_policy_hint(self) -> None:
        pol_map = {
            "skip_high": "Tự bỏ qua nếu trùng CAO với căn live",
            "skip_any": "Tự bỏ qua mọi căn nghi trùng với web",
            "warn_only": "Vẫn tải nháp & gắn cảnh báo trùng trên web",
        }
        mode_map = {
            "move": "chuyển sang _synced",
            "keep": "giữ nguyên",
            "delete": "xóa file tạm",
        }
        push_txt = (
            f"Tự Push BẬT (≥ {self.cfg.auto_push_min_age_hours}h)"
            if self.cfg.auto_push_on_dup
            else "Đẩy sang tab Gợi ý Push (bạn duyệt trên web)"
        )
        phone_txt = (
            "Tự ghi đè + backup"
            if self.cfg.auto_overwrite_different_phone
            else ("Tự điền nếu thiếu; lệch thì hỏi trên web" if self.cfg.auto_backfill_missing_phone else "Chỉ gợi ý trên web")
        )
        fmt_txt = (
            f"WebP q={self.cfg.webp_quality}"
            if self.cfg.image_format == "webp"
            else f"JPEG q={self.cfg.jpeg_quality}"
        )
        lim_txt = format_storage_limit_mb(self.cfg.max_storage_mb)
        cache_txt = (
            "SQLite Delta Sync (tiết kiệm >95% reads)"
            if self.cfg.use_local_delta_cache
            else "Đọc full mỗi đợt"
        )
        vdate_txt = (
            "Theo ngày đăng TP Source (hạn 30 ngày)"
            if self.auto_verify_date_cb.isChecked()
            else f"Cố định {self.verify_date.date().toString('dd/MM/yyyy')} (hạn 30 ngày)"
        )
        self.policy_hint.setText(
            f"• Quét trùng web: {pol_map.get(self.cfg.duplicate_policy, '')}\n"
            f"• Cache Firebase: {cache_txt}\n"
            f"• Ngày xác minh: {vdate_txt}\n"
            f"• Trùng ≥ {self.cfg.image_dup_min_matches} ảnh tool đã quét: "
            f"{'Gửi Gợi ý Push (0 MB)' if self.cfg.image_dup_action != 'upload_with_warning' else 'Vẫn up + cảnh báo'}\n"
            f"• Push lên đầu: {push_txt} · SĐT: {phone_txt}\n"
            f"• Ảnh ({fmt_txt}, ≤{self.cfg.max_image_width}px): {mode_map.get(self.cfg.media_mode, 'move')} · Storage: {lim_txt}"
        )

    def _set_kpi_period(self, period: str) -> None:
        self.cfg.kpi_period = period
        try:
            self.cfg.save()
        except Exception:
            pass
        self.refresh_kpi_display()

    def refresh_kpi_display(self) -> None:
        period = self.cfg.kpi_period if self.cfg.kpi_period in self._kpi_period_buttons else "today"
        for k, btn in self._kpi_period_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == period)
            btn.blockSignals(False)

        if period == "session":
            base = dict(self._session_stats)
        else:
            base = self.db.get_kpi_stats(period)

        live = self._live_run_stats or {}
        created = int(base.get("created", 0)) + int(live.get("created", 0))
        suggested = int(base.get("push_suggested", 0)) + int(live.get("push_suggested", 0))
        pushed = int(base.get("pushed_live", 0)) + int(live.get("pushed_live", 0))
        skipped = int(base.get("skipped_total", 0)) + int(live.get("skipped_total", 0))
        imgs = int(base.get("uploaded_images", 0)) + int(live.get("uploaded_images", 0))
        nbytes = int(base.get("uploaded_bytes", 0)) + int(live.get("uploaded_bytes", 0))
        errs = int(base.get("errors", 0)) + int(live.get("errors", 0))
        phones = int(base.get("phone_updated", 0)) + int(live.get("phone_updated", 0))
        batches = int(base.get("batches", 0))

        self.kpi_created.setText(str(created))
        if suggested > 0 and pushed > 0:
            self.kpi_pushed.setText(f"{suggested} / {pushed}")
        else:
            self.kpi_pushed.setText(str(suggested + pushed))
        self.kpi_pushed.setToolTip(
            f"Gợi ý Push lên web: {suggested} căn · Đã Push trực tiếp: {pushed} căn"
        )
        self.kpi_skipped.setText(str(skipped))
        self.kpi_media.setText(f"{imgs} ({format_bytes(nbytes)})")
        self.kpi_errors.setText(str(errs))

        meta_parts: List[str] = []
        if batches > 0:
            meta_parts.append(f"{batches} đợt")
        if phones > 0:
            meta_parts.append(f"📞 {phones} SĐT tự điền")
        if self._live_run_stats is not None:
            meta_parts.append("đang chạy +realtime")
        self.kpi_meta_lbl.setText(" · ".join(meta_parts))

    def _on_mode_changed(self) -> None:
        is_list = self.mode_combo.currentData() == "list"
        self.limit_spin.setEnabled(is_list)
        self.stop_seen_spin.setEnabled(is_list)
        self.use_date_cb.setEnabled(is_list)
        self._on_date_toggle(is_list and self.use_date_cb.isChecked())

    def _on_date_toggle(self, enabled: bool) -> None:
        self.date_from.setEnabled(enabled)
        self.date_to.setEnabled(enabled)

    def _on_auto_verify_toggle(self, auto_enabled: bool) -> None:
        self.verify_date.setEnabled(not auto_enabled)
        if hasattr(self, "policy_hint"):
            self.refresh_policy_hint()

    def _apply_date_preset(self, days_back: int, to_offset: int) -> None:
        today = QDate.currentDate()
        self.use_date_cb.setChecked(True)
        self.date_from.setDate(today.addDays(-days_back))
        self.date_to.setDate(today.addDays(-to_offset))

    def _clear_districts(self) -> None:
        for btn in self._district_buttons.values():
            btn.setChecked(False)
        for btn in self._room_buttons.values():
            btn.setChecked(False)
        self.price_from_edit.clear()
        self.price_to_edit.clear()

    def _append_log(self, level: str, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        color_map = {
            "ok": "#34d399",
            "warn": "#fbbf24",
            "err": "#f87171",
            "skip": "#60a5fa",
            "info": "#cbd5e1",
        }
        tag_map = {
            "ok": "OK  ",
            "warn": "WARN",
            "err": "ERR ",
            "skip": "SKIP",
            "info": "INFO",
        }
        c = color_map.get(level, "#cbd5e1")
        tag = tag_map.get(level, "INFO")
        safe = html.escape(str(msg))
        self.log_view.append(
            f'<span style="color:#64748b;">{ts}</span> '
            f'<span style="color:{c}; font-weight:700;">[{tag}]</span> '
            f'<span style="color:#f1f5f9;">{safe}</span>'
        )
        sb = self.log_view.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

    def _set_running_ui(self, running: bool) -> None:
        self.start_btn.setEnabled(not running)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        self.mode_combo.setEnabled(not running)
        self.dry_run_cb.setEnabled(not running)
        self.ignore_hist_cb.setEnabled(not running)
        if not running:
            self._is_paused = False
            self.pause_btn.setText("⏸  Tạm dừng")
            self._on_mode_changed()

    def start_sync(self) -> None:
        if self.is_running():
            return

        mode = str(self.mode_combo.currentData() or "list")
        dry_run = self.dry_run_cb.isChecked()
        if not dry_run and (
            not self.cfg.service_account_path
            or not Path(self.cfg.service_account_path).is_file()
        ):
            QMessageBox.warning(
                self,
                "Thiếu Service Account",
                "Chưa cấu hình file serviceAccountKey.json.\nVào tab 'Cài đặt' để chọn file trước khi chạy thật.",
            )
            return

        if not dry_run and (not self.cfg.media_dir or not Path(self.cfg.media_dir).is_dir()):
            QMessageBox.warning(
                self,
                "Thiếu thư mục ảnh",
                f"Thư mục ảnh không tồn tại: {self.cfg.media_dir}\nKiểm tra lại ở tab 'Cài đặt'.",
            )
            return

        use_date = mode == "list" and self.use_date_cb.isChecked()
        d_from = self.date_from.date().toPyDate() if use_date else None
        d_to = self.date_to.date().toPyDate() if use_date else None
        if use_date and d_from and d_to and d_from > d_to:
            QMessageBox.warning(
                self,
                "Khoảng ngày không hợp lệ",
                "'Từ ngày' phải nhỏ hơn hoặc bằng 'Đến ngày'.",
            )
            return

        selected_districts: List[str] = [
            name for name, btn in self._district_buttons.items() if btn.isChecked()
        ]
        selected_rooms: List[str] = [
            r_lbl for r_lbl, btn in self._room_buttons.items() if btn.isChecked()
        ]
        source_tab = str(self.source_tab_combo.currentData() or "chdv")
        use_native_filter = self.use_native_filter_cb.isChecked()

        def _parse_opt_float(txt: str) -> Optional[float]:
            s = txt.strip().replace(",", ".")
            if not s:
                return None
            try:
                v = float(s)
                return v if v >= 0 else None
            except ValueError:
                return None

        p_from = _parse_opt_float(self.price_from_edit.text())
        p_to = _parse_opt_float(self.price_to_edit.text())
        if (self.price_from_edit.text().strip() and p_from is None) or (
            self.price_to_edit.text().strip() and p_to is None
        ):
            QMessageBox.warning(
                self, "Khoảng giá không hợp lệ", "Khoảng giá phải là số (triệu VNĐ), VD: 5 hoặc 12.5"
            )
            return
        if p_from is not None and p_to is not None and p_from > p_to:
            QMessageBox.warning(
                self, "Khoảng giá không hợp lệ", "Giá 'Từ' phải nhỏ hơn hoặc bằng giá 'Đến'."
            )
            return

        # Lưu bộ lọc gần nhất
        self.cfg.use_native_app_filter = use_native_filter
        self.cfg.auto_verify_date_from_source = self.auto_verify_date_cb.isChecked()
        self.cfg.last_source_tab = source_tab
        self.cfg.last_limit = self.limit_spin.value()
        self.cfg.last_max_scrolls = 0
        self.cfg.last_stop_after_seen = self.stop_seen_spin.value()
        self.cfg.last_districts = selected_districts
        self.cfg.last_room_labels = selected_rooms
        self.cfg.save()

        opts = SyncJobOptions(
            mode=mode,
            source_tab=source_tab,
            use_native_filter=use_native_filter,
            limit=1 if mode == "single" else self.limit_spin.value(),
            max_scrolls=0,
            stop_after_seen=self.stop_seen_spin.value(),
            districts=selected_districts,
            room_labels=selected_rooms,
            price_from=p_from,
            price_to=p_to,
            use_date_range=use_date,
            date_from=d_from,
            date_to=d_to,
            use_source_posted_date=self.auto_verify_date_cb.isChecked(),
            availability_checked_at=self.verify_date.date().toString("yyyy-MM-dd"),
            dry_run=dry_run,
            ignore_local_history=self.ignore_hist_cb.isChecked(),
        )

        # Khởi tạo bộ đếm đợt đang chạy (giữ nguyên thống kê lịch sử theo mốc đang chọn)
        self._live_run_stats = {
            "created": 0,
            "pushed_live": 0,
            "push_suggested": 0,
            "phone_updated": 0,
            "skipped_total": 0,
            "uploaded_images": 0,
            "uploaded_bytes": 0,
            "errors": 0,
        }
        self.refresh_kpi_display()
        self.progress_bar.setRange(0, opts.limit)
        self.progress_bar.setValue(0)
        self.prev_dup.setVisible(False)
        self.thumb_label.setPixmap(QPixmap())
        self.thumb_label.setText("Đang chờ ảnh...")

        self._append_log(
            "info",
            f"=== BẮT ĐẦU ĐỒNG BỘ ({'1 căn' if mode == 'single' else f'tối đa {opts.limit} căn'}"
            + (f", quận: {', '.join(selected_districts)}" if selected_districts else ", tất cả quận")
            + (f", ngày {d_from.strftime('%d/%m/%Y')} → {d_to.strftime('%d/%m/%Y')}" if use_date and d_from and d_to else "")
            + (", DRY-RUN" if dry_run else "")
            + ") ===",
        )

        self._set_running_ui(True)
        self.worker = SyncWorker(self.cfg, opts, self.db, self)
        self.worker.log_emitted.connect(self._append_log)
        self.worker.status_changed.connect(self._on_status_changed)
        self.worker.stats_updated.connect(self._on_stats_updated)
        self.worker.current_item_updated.connect(self._on_current_item)
        self.worker.finished_summary.connect(self._on_finished)
        self.worker.fatal_error.connect(self._on_fatal_error)
        self.worker.start()

    def _toggle_pause(self) -> None:
        if not self.worker or not self.worker.isRunning():
            return
        self._is_paused = not self._is_paused
        self.worker.set_paused(self._is_paused)
        self.pause_btn.setText("▶  Tiếp tục" if self._is_paused else "⏸  Tạm dừng")

    def stop_sync(self) -> None:
        if self.worker and self.worker.isRunning():
            self.stop_btn.setEnabled(False)
            self._append_log("warn", "Đang dừng an toàn sau khi xong bước hiện tại...")
            self.worker.request_stop()

    def _on_status_changed(self, text: str) -> None:
        self.prog_label.setText(text)
        self.status_signal.emit(text)

    def _on_stats_updated(self, st: dict) -> None:
        done = int(st.get("dry_run") or 0) if self.dry_run_cb.isChecked() else int(st.get("created") or 0)
        skipped = (
            int(st.get("skipped_scanned") or 0)
            + int(st.get("skipped_inbox") or 0)
            + int(st.get("skipped_live_dup") or 0)
            + int(st.get("skipped_filter") or 0)
        )
        self._live_run_stats = {
            "created": done,
            "pushed_live": int(st.get("pushed_live") or 0),
            "push_suggested": int(st.get("push_suggested") or 0),
            "phone_updated": int(st.get("phone_updated") or 0),
            "skipped_total": skipped,
            "uploaded_images": int(st.get("uploaded_images") or 0),
            "uploaded_bytes": int(st.get("uploaded_bytes") or 0),
            "errors": int(st.get("errors") or 0),
        }
        self.refresh_kpi_display()
        self.progress_bar.setValue(min(done, self.progress_bar.maximum()))
        self.batch_label.setText(str(st.get("batch_id") or ""))
        used = int(st.get("storage_used_bytes") or 0)
        if used > 0:
            self.storage_bytes_changed.emit(used)

    def _on_current_item(self, item: dict) -> None:
        self.prev_step.setText(str(item.get("step") or ""))
        code = str(item.get("source_code") or "")
        room = str(item.get("room_name") or "")
        self.prev_code.setText(f"{code}" + (f" · P.{room}" if room else ""))
        self.prev_title.setText(f"Hiển thị: {item.get('display_title') or '—'}")
        exact = str(item.get("exact_address") or "")
        self.prev_exact.setText(f"Chính xác: {exact or '—'}")
        price = item.get("price") or 0
        area = item.get("area") or 0
        rtype = item.get("room_type") or "—"
        dist = item.get("district") or "—"
        phone = item.get("phone") or "—"
        self.prev_specs.setText(
            f"Giá: {price} tr · DT: {area} m² · {rtype} · {dist} · SĐT: {phone}"
        )

        dup = str(item.get("duplicate_text") or "").strip()
        self.prev_dup.setVisible(bool(dup))
        self.prev_dup.setText(f"⚠ {dup}" if dup else "")

        found = int(item.get("img_found") or 0)
        exp = int(item.get("img_expected") or 0)
        self.img_prog_label.setText(
            f"Ảnh căn hiện tại: {found}" + (f" / {exp}" if exp > 0 else "")
        )
        if exp > 0:
            self.img_prog_bar.setRange(0, exp)
            self.img_prog_bar.setValue(min(found, exp))
        else:
            self.img_prog_bar.setRange(0, max(1, found))
            self.img_prog_bar.setValue(found)

        thumb = str(item.get("thumb_path") or "")
        if thumb and Path(thumb).is_file():
            pm = QPixmap(thumb)
            if not pm.isNull():
                self.thumb_label.setPixmap(
                    pm.scaled(
                        self.thumb_label.size(),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

    def _on_fatal_error(self, msg: str) -> None:
        QMessageBox.critical(self, "Lỗi đồng bộ", msg)

    def _on_finished(self, stats: dict) -> None:
        self._set_running_ui(False)
        done = int(stats.get("dry_run") or 0) if self.dry_run_cb.isChecked() else int(stats.get("created") or 0)
        skipped_no_flt = (
            int(stats.get("skipped_scanned") or 0)
            + int(stats.get("skipped_inbox") or 0)
            + int(stats.get("skipped_live_dup") or 0)
        )
        self._session_stats["batches"] += 1
        self._session_stats["created"] += done
        self._session_stats["pushed_live"] += int(stats.get("pushed_live") or 0)
        self._session_stats["push_suggested"] += int(stats.get("push_suggested") or 0)
        self._session_stats["phone_updated"] += int(stats.get("phone_updated") or 0)
        self._session_stats["skipped_total"] += skipped_no_flt
        self._session_stats["uploaded_images"] += int(stats.get("uploaded_images") or 0)
        self._session_stats["uploaded_bytes"] += int(stats.get("uploaded_bytes") or 0)
        self._session_stats["errors"] += int(stats.get("errors") or 0)
        self._live_run_stats = None
        self.refresh_kpi_display()
        self.progress_bar.setValue(min(done, self.progress_bar.maximum()))
        reason = stats.get("stopped_reason") or "Hoàn tất"
        self.prog_label.setText(f"Xong — {reason}")
        reads_used = int(stats.get("firestore_reads") or 0)
        reads_saved = int(stats.get("firestore_reads_saved") or 0)
        reads_part = (
            f" · Reads≈{reads_used}"
            + (f" (tiết kiệm ~{reads_saved:,})" if reads_saved > 0 else "")
            if reads_used > 0 or reads_saved > 0
            else ""
        )
        self._append_log(
            "ok",
            f"=== KẾT THÚC ({stats.get('batch_id')}): "
            f"Mới={stats.get('created', 0)} · GợiÝPush={stats.get('push_suggested', 0)} · "
            f"PushWeb={stats.get('pushed_live', 0)} · TựĐiềnSĐT={stats.get('phone_updated', 0)} · "
            f"DryRun={stats.get('dry_run', 0)} · "
            f"Trùng local={stats.get('skipped_scanned', 0)} · "
            f"Trùng inbox={stats.get('skipped_inbox', 0)} · "
            f"Trùng web={stats.get('skipped_live_dup', 0)} · "
            f"Ảnh={stats.get('uploaded_images', 0)} ({format_bytes(stats.get('uploaded_bytes', 0))}) · "
            f"Lỗi={stats.get('errors', 0)}{reads_part} ===",
        )
        self.sync_completed.emit(stats)
