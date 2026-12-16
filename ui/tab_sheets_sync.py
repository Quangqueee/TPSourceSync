from __future__ import annotations

import html
import os
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from PyQt6.QtCore import QDate, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.firebase_client import format_bytes
from core.google_sheets import (
    SheetApartmentRow,
    fetch_google_sheet_xlsx,
    matches_check_date_range,
    parse_xlsx_bytes,
    row_to_apartment_dict,
    write_template_xlsx,
)
from core.parser import matches_slash_search
from core.sheets_sync_worker import SheetsSyncOptions, SheetsSyncWorker


class _SheetLoadWorker(QThread):
    loaded = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, url: str, usd_rate: int, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.url = url
        self.usd_rate = usd_rate
        self.db = db

    def run(self) -> None:
        try:
            sid, xlsx_bytes = fetch_google_sheet_xlsx(self.url)
            sheets, rows = parse_xlsx_bytes(
                xlsx_bytes, sid, usd_to_vnd=float(self.usd_rate)
            )
            scanned_status = self.db.get_scanned_done_statuses(
                [r.dedupe_key for r in rows]
            )
            self.loaded.emit(
                {
                    "spreadsheet_id": sid,
                    "sheets": sheets,
                    "rows": rows,
                    "scanned_status": scanned_status,
                }
            )
        except Exception as exc:
            self.failed.emit(str(exc))


class _SheetRowPreviewDialog(QDialog):
    """Hộp thoại xem trước đầy đủ thông tin sẽ đẩy lên Website từ 1 dòng Google Sheets."""

    def __init__(
        self,
        row: SheetApartmentRow,
        default_phone: str = "",
        default_verify_date: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.row = row
        apt, conf, missing, _raw = row_to_apartment_dict(
            row,
            default_phone=default_phone,
            default_verify_date=default_verify_date,
        )
        self.setWindowTitle(
            f"Chi tiết căn hộ — {row.source_code or f'Dòng {row.row_number}'}"
        )
        self.resize(720, 520)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        missing_txt = ", ".join(missing) if missing else "Đủ thông tin"
        head = QLabel(
            f"<b>Tiêu đề công khai:</b> {html.escape(str(apt.get('title') or '—'))}<br>"
            f"<b>Địa chỉ chính xác (nội bộ):</b> {html.escape(str(apt.get('address') or '—'))}<br>"
            f"<b>Quận:</b> {html.escape(str(apt.get('district') or '—'))} · "
            f"<b>Loại phòng:</b> {html.escape(str(apt.get('roomType') or '—'))} · "
            f"<b>DT:</b> {apt.get('area') or 0} m² · "
            f"<b>Giá:</b> {apt.get('price') or 0} tr/tháng<br>"
            f"<b>Mã nguồn:</b> {html.escape(str(apt.get('sourceCode') or '—'))} · "
            f"<b>Hoa hồng:</b> {html.escape(str(apt.get('commission') or '—'))} · "
            f"<b>SĐT hiển thị:</b> {html.escape(str(apt.get('landlordPhoneNumber') or '—'))}<br>"
            f"<b>Ngày check trống:</b> {html.escape(str(apt.get('availabilityCheckedAt') or '—'))} · "
            f"<b>Độ đủ dữ liệu:</b> {conf}% ({html.escape(missing_txt)})<br>"
            f"<b>Link ảnh Drive:</b> {html.escape(row.image_link or '(Không có)')}"
        )
        head.setWordWrap(True)
        head.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        head.setStyleSheet(
            "background:#ffffff; border:1px solid #e5e7eb; border-radius:8px; padding:10px;"
        )
        lay.addWidget(head)

        lay.addWidget(QLabel("<b>Nội dung mô tả sẽ tạo trên Website:</b>"))
        details_view = QPlainTextEdit()
        details_view.setReadOnly(True)
        details_view.setPlainText(str(apt.get("details") or ""))
        lay.addWidget(details_view, 1)

        btn_row = QHBoxLayout()
        if row.image_link:
            btn_drive = QPushButton("🌐  Mở thư mục ảnh Drive")
            btn_drive.clicked.connect(lambda: webbrowser.open(row.image_link))
            btn_row.addWidget(btn_drive)
        btn_row.addStretch()
        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)


def _make_kpi(label_text: str, value_text: str, color: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setProperty("class", "KpiCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(10, 6, 10, 6)
    lay.setSpacing(1)
    lbl = QLabel(label_text)
    lbl.setStyleSheet("color: #6b7280; font-size: 11px; font-weight: 600;")
    val = QLabel(value_text)
    val.setStyleSheet(f"color: {color}; font-size: 16px; font-weight: 800;")
    lay.addWidget(lbl)
    lay.addWidget(val)
    return card, val


class SheetsSyncTab(QWidget):
    status_signal = pyqtSignal(str)
    sync_completed = pyqtSignal(dict)
    storage_bytes_changed = pyqtSignal(int)

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self._load_worker: Optional[_SheetLoadWorker] = None
        self.worker: Optional[SheetsSyncWorker] = None
        self._is_paused = False

        self._sheet_names: List[str] = []
        self._all_rows: List[SheetApartmentRow] = []
        self._filtered_rows: List[SheetApartmentRow] = []
        self._scanned_status: Dict[str, str] = {}
        self._live_status: Dict[str, tuple[str, str]] = {}
        self._selected_keys: Set[str] = set()
        self._row_index_by_key: Dict[str, int] = {}
        self._row_checkboxes: Dict[str, QCheckBox] = {}
        self._district_buttons: Dict[str, QPushButton] = {}
        self._block_table_check = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_filters)

        self._build_ui()
        self._load_defaults()

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 6)
        root.setSpacing(8)

        # ===== TOP BAR: GOOGLE SHEETS LINK & SETTINGS =====
        top_card = QFrame()
        top_card.setProperty("class", "Card")
        tcl = QVBoxLayout(top_card)
        tcl.setContentsMargins(12, 8, 12, 8)
        tcl.setSpacing(6)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        url_lbl = QLabel("Link Google Sheets:")
        url_lbl.setStyleSheet("font-weight: 700;")
        url_row.addWidget(url_lbl)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(
            "https://docs.google.com/spreadsheets/d/.../edit hoặc đường dẫn file .xlsx"
        )
        url_row.addWidget(self.url_edit, 1)

        self.btn_fetch = QPushButton("📥  Tải && Đọc Sheet")
        self.btn_fetch.setObjectName("PrimaryBtn")
        self.btn_fetch.clicked.connect(self._fetch_sheet)
        url_row.addWidget(self.btn_fetch)

        self.btn_open_sheet = QPushButton("🌐 Mở Sheet")
        self.btn_open_sheet.clicked.connect(self._open_sheet_in_browser)
        url_row.addWidget(self.btn_open_sheet)

        self.btn_template = QPushButton("📄 File mẫu")
        self.btn_template.setToolTip(
            "Xuất file Excel mẫu (.xlsx) đúng cấu trúc cột để dùng cho các link Google Sheets khác"
        )
        self.btn_template.clicked.connect(self._export_template_xlsx)
        url_row.addWidget(self.btn_template)
        tcl.addLayout(url_row)

        # Hàng cấu hình 2: Chế độ đăng + Lọc trạng thái + Tỷ giá + SĐT mặc định + Ngày check
        opt_row = QHBoxLayout()
        opt_row.setSpacing(8)

        opt_row.addWidget(QLabel("Chế độ:"))
        self.publish_mode_combo = QComboBox()
        self.publish_mode_combo.setMinimumWidth(235)
        self.publish_mode_combo.addItem("📥 Gửi Hộp thư nháp (Duyệt trên Web)", "draft")
        self.publish_mode_combo.addItem("🌐 Đăng thẳng Website (Cấp mã HR)", "direct_live")
        opt_row.addWidget(self.publish_mode_combo)

        opt_row.addWidget(QLabel("Lọc TT:"))
        self.status_filter_combo = QComboBox()
        self.status_filter_combo.setMinimumWidth(145)
        self.status_filter_combo.addItem("Chỉ căn Trống", "available")
        self.status_filter_combo.addItem("Trống + Chưa phân loại", "avail_unclassified")
        self.status_filter_combo.addItem("Tất cả dòng", "all")
        self.status_filter_combo.currentIndexChanged.connect(self._apply_filters)
        opt_row.addWidget(self.status_filter_combo)

        opt_row.addWidget(QLabel("Tỷ giá $:"))
        self.usd_rate_spin = QSpinBox()
        self.usd_rate_spin.setRange(15000, 40000)
        self.usd_rate_spin.setSingleStep(100)
        self.usd_rate_spin.setSuffix(" đ")
        self.usd_rate_spin.setMinimumWidth(105)
        opt_row.addWidget(self.usd_rate_spin)

        opt_row.addWidget(QLabel("SĐT mặc định:"))
        self.default_phone_edit = QLineEdit()
        self.default_phone_edit.setPlaceholderText("VD: 0912345678 hoặc mã số")
        self.default_phone_edit.setMinimumWidth(155)
        self.default_phone_edit.setMaximumWidth(210)
        self.default_phone_edit.setToolTip(
            "Dùng làm SĐT liên hệ hiển thị cho các căn lấy từ Sheet.\n"
            "Nếu nhập SĐT 8-15 số sẽ tự chuẩn hóa; nếu nhập chuỗi ngắn hơn sẽ giữ nguyên."
        )
        opt_row.addWidget(self.default_phone_edit)

        opt_row.addWidget(QLabel("Ngày dự phòng:"))
        self.verify_date_edit = QDateEdit(QDate.currentDate())
        self.verify_date_edit.setCalendarPopup(True)
        self.verify_date_edit.setDisplayFormat("dd/MM/yyyy")
        self.verify_date_edit.setMinimumWidth(120)
        self.verify_date_edit.setToolTip("Ngày xác minh dự phòng nếu dòng trên Sheet không có Ngày check.")
        opt_row.addWidget(self.verify_date_edit)

        opt_row.addStretch()
        tcl.addLayout(opt_row)

        # Hàng cấu hình 3: Lọc theo khoảng ngày check + tìm kiếm nhanh
        date_row = QHBoxLayout()
        date_row.setSpacing(6)
        self.use_date_range_cb = QCheckBox("Lọc ngày check:")
        self.use_date_range_cb.setToolTip(
            "Chỉ hiển thị và đồng bộ các căn có Ngày check nằm trong khoảng Từ – Đến."
        )
        self.use_date_range_cb.toggled.connect(self._on_date_range_toggle)
        date_row.addWidget(self.use_date_range_cb)

        date_row.addWidget(QLabel("Từ:"))
        self.date_from_edit = QDateEdit(QDate.currentDate().addDays(-6))
        self.date_from_edit.setCalendarPopup(True)
        self.date_from_edit.setDisplayFormat("dd/MM/yyyy")
        self.date_from_edit.setEnabled(False)
        self.date_from_edit.dateChanged.connect(self._apply_filters)
        date_row.addWidget(self.date_from_edit)

        date_row.addWidget(QLabel("Đến:"))
        self.date_to_edit = QDateEdit(QDate.currentDate())
        self.date_to_edit.setCalendarPopup(True)
        self.date_to_edit.setDisplayFormat("dd/MM/yyyy")
        self.date_to_edit.setEnabled(False)
        self.date_to_edit.dateChanged.connect(self._apply_filters)
        date_row.addWidget(self.date_to_edit)

        for p_lbl, days_back, to_off in [
            ("Hôm nay", 0, 0),
            ("3 ngày", 2, 0),
            ("7 ngày", 6, 0),
            ("30 ngày", 29, 0),
        ]:
            btn_p = QPushButton(p_lbl)
            btn_p.setProperty("class", "QuickDateBtn")
            btn_p.clicked.connect(
                lambda _=False, dbk=days_back, toff=to_off: self._apply_date_preset(dbk, toff)
            )
            date_row.addWidget(btn_p)

        date_row.addStretch()

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("🔍 Tìm mã hàng, dự án, tòa...")
        self.search_edit.setMinimumWidth(210)
        self.search_edit.setMaximumWidth(280)
        self.search_edit.textChanged.connect(self._search_timer.start)
        date_row.addWidget(self.search_edit)
        tcl.addLayout(date_row)

        # Hàng 4: Tab quận
        dist_row = QHBoxLayout()
        dist_row.setSpacing(6)
        dist_lbl = QLabel("Tab Quận:")
        dist_lbl.setStyleSheet("font-weight: 600;")
        dist_row.addWidget(dist_lbl)

        self.district_chips_wrap = QWidget()
        self.district_chips_lay = QHBoxLayout(self.district_chips_wrap)
        self.district_chips_lay.setContentsMargins(0, 0, 0, 0)
        self.district_chips_lay.setSpacing(4)
        self.district_chips_lay.addWidget(
            QLabel("(Bấm 'Tải & Đọc Sheet' để hiện danh sách quận)")
        )
        dist_row.addWidget(self.district_chips_wrap)

        btn_all_tabs = QPushButton("Tất cả tab")
        btn_all_tabs.setProperty("class", "QuickDateBtn")
        btn_all_tabs.clicked.connect(lambda: self._set_all_district_tabs(True))
        dist_row.addWidget(btn_all_tabs)

        btn_none_tabs = QPushButton("Bỏ tab")
        btn_none_tabs.setProperty("class", "QuickDateBtn")
        btn_none_tabs.clicked.connect(lambda: self._set_all_district_tabs(False))
        dist_row.addWidget(btn_none_tabs)

        dist_row.addStretch()
        tcl.addLayout(dist_row)

        # Hàng 4: Các tùy chọn & tổng quan
        flag_row = QHBoxLayout()
        flag_row.setSpacing(14)
        self.skip_no_img_cb = QCheckBox("Bỏ qua dòng không có link ảnh")
        self.skip_no_img_cb.setChecked(True)
        self.skip_sale_cb = QCheckBox("Bỏ qua tin giá bán (>200tr)")
        self.skip_sale_cb.setChecked(True)
        self.dry_run_cb = QCheckBox("Chạy thử (Dry-run)")
        self.ignore_history_cb = QCheckBox("Quét lại cả căn đã sync trước đó")
        flag_row.addWidget(self.skip_no_img_cb)
        flag_row.addWidget(self.skip_sale_cb)
        flag_row.addWidget(self.dry_run_cb)
        flag_row.addWidget(self.ignore_history_cb)
        flag_row.addStretch()

        self.summary_lbl = QLabel("Chưa tải dữ liệu Google Sheets.")
        self.summary_lbl.setStyleSheet("color: #4b5563; font-size: 12px; font-weight: 600;")
        flag_row.addWidget(self.summary_lbl)
        tcl.addLayout(flag_row)

        root.addWidget(top_card)

        # ===== SPLITTER: TABLE (TOP) + EXECUTION / LOG (BOTTOM) =====
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(7)
        root.addWidget(splitter, 1)

        # Table card
        table_card = QFrame()
        table_card.setProperty("class", "Card")
        tbl_lay = QVBoxLayout(table_card)
        tbl_lay.setContentsMargins(10, 7, 10, 7)
        tbl_lay.setSpacing(6)

        sel_bar = QHBoxLayout()
        sel_bar.setSpacing(6)
        btn_sel_all = QPushButton("☑ Chọn tất cả đang lọc")
        btn_sel_all.setProperty("class", "QuickDateBtn")
        btn_sel_all.clicked.connect(self._select_all_visible)
        btn_unsel_all = QPushButton("☐ Bỏ chọn tất cả")
        btn_unsel_all.setProperty("class", "QuickDateBtn")
        btn_unsel_all.clicked.connect(self._unselect_all_visible)
        btn_sel_unsynced = QPushButton("✨ Chỉ chọn căn chưa sync && có ảnh")
        btn_sel_unsynced.setProperty("class", "QuickDateBtn")
        btn_sel_unsynced.clicked.connect(self._select_unsynced_with_images)
        self.btn_preview_row = QPushButton("👁 Xem chi tiết dòng đang chọn")
        self.btn_preview_row.setProperty("class", "QuickDateBtn")
        self.btn_preview_row.clicked.connect(self._preview_selected_row)
        sel_bar.addWidget(btn_sel_all)
        sel_bar.addWidget(btn_unsel_all)
        sel_bar.addWidget(btn_sel_unsynced)
        sel_bar.addWidget(self.btn_preview_row)
        sel_bar.addStretch()
        hint_dbl = QLabel("Mẹo: Nháy đúp dòng để mở Drive · Rê chuột vào trạng thái để xem đủ thông báo.")
        hint_dbl.setStyleSheet("color: #6b7280; font-size: 11px;")
        sel_bar.addWidget(hint_dbl)
        tbl_lay.addLayout(sel_bar)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(
            [
                "Chọn",
                "Quận (Tab)",
                "Mã hàng",
                "Dự án · Tòa · Tầng · Căn",
                "Phòng",
                "DT",
                "Giá (tr)",
                "Nội thất",
                "Ngày check",
                "TT / Ảnh",
                "Trạng thái đồng bộ",
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 46)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(8, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(9, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(10, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(self._on_table_double_click)
        tbl_lay.addWidget(self.table, 1)
        splitter.addWidget(table_card)

        # Bottom execution + KPI + log
        bot_card = QFrame()
        bot_card.setProperty("class", "Card")
        bl = QVBoxLayout(bot_card)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(6)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_start = QPushButton("🚀  Bắt đầu đồng bộ (0 căn)")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self._start_sync)
        act_row.addWidget(self.btn_start)

        self.btn_pause = QPushButton("⏸  Tạm dừng")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._toggle_pause)
        act_row.addWidget(self.btn_pause)

        self.btn_stop = QPushButton("⏹  Dừng")
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_sync)
        act_row.addWidget(self.btn_stop)

        btn_web = QPushButton("🌐  Mở Hộp thư nháp Web")
        btn_web.clicked.connect(lambda: webbrowser.open(self.cfg.draft_inbox_url()))
        act_row.addWidget(btn_web)

        self.progress = QProgressBar()
        self.progress.setMinimumWidth(200)
        self.progress.setValue(0)
        act_row.addWidget(self.progress, 1)

        btn_copy_log = QPushButton("Copy log")
        btn_copy_log.setProperty("class", "QuickDateBtn")
        btn_copy_log.clicked.connect(self._copy_log)
        act_row.addWidget(btn_copy_log)

        btn_clear_log = QPushButton("Xóa log")
        btn_clear_log.setProperty("class", "QuickDateBtn")
        btn_clear_log.clicked.connect(self.log_box_clear)
        act_row.addWidget(btn_clear_log)
        bl.addLayout(act_row)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        c1, self.kpi_created = _make_kpi("Đã đăng / Tạo nháp", "0", "#16a34a")
        c2, self.kpi_push = _make_kpi("Gợi ý Push (0 MB)", "0", "#7c3aed")
        c3, self.kpi_skipped = _make_kpi("Bỏ qua / Trùng", "0", "#d97706")
        c4, self.kpi_images = _make_kpi("Ảnh đã tải lên", "0", "#2563eb")
        c5, self.kpi_errors = _make_kpi("Lỗi", "0", "#dc2626")
        for c in (c1, c2, c3, c4, c5):
            kpi_row.addWidget(c, 1)
        bl.addLayout(kpi_row)

        self.log_box = QTextEdit()
        self.log_box.setObjectName("LogView")
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(95)
        bl.addWidget(self.log_box, 1)

        splitter.addWidget(bot_card)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([430, 210])

    def log_box_clear(self) -> None:
        self.log_box.clear()

    def _copy_log(self) -> None:
        txt = self.log_box.toPlainText().strip()
        if txt:
            QApplication.clipboard().setText(txt)
            self.status_signal.emit("Đã copy nhật ký Google Sheets vào clipboard.")

    def _load_defaults(self) -> None:
        self.url_edit.setText(self.cfg.gsheets_url)
        self.usd_rate_spin.setValue(int(self.cfg.gsheets_usd_rate or 25500))
        self.default_phone_edit.setText(self.cfg.gsheets_default_phone)
        idx = self.publish_mode_combo.findData(self.cfg.gsheets_publish_mode)
        if idx >= 0:
            self.publish_mode_combo.setCurrentIndex(idx)
        self.skip_no_img_cb.setChecked(bool(self.cfg.gsheets_skip_no_images))

    def _save_ui_settings(self) -> None:
        self.cfg.gsheets_url = self.url_edit.text().strip()
        self.cfg.gsheets_usd_rate = int(self.usd_rate_spin.value())
        self.cfg.gsheets_default_phone = self.default_phone_edit.text().strip()
        self.cfg.gsheets_publish_mode = str(
            self.publish_mode_combo.currentData() or "draft"
        )
        self.cfg.gsheets_skip_no_images = self.skip_no_img_cb.isChecked()
        self.cfg.save()

    def _append_log(self, level: str, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        colors = {
            "ok": "#4ade80",
            "warn": "#fbbf24",
            "err": "#f87171",
            "skip": "#94a3b8",
            "info": "#e2e8f0",
        }
        col = colors.get(level, "#e2e8f0")
        safe = html.escape(msg)
        self.log_box.append(
            f'<span style="color:#64748b;">[{ts}]</span> '
            f'<span style="color:{col};">{safe}</span>'
        )

    def _open_sheet_in_browser(self) -> None:
        url = self.url_edit.text().strip()
        if url.startswith(("http://", "https://")):
            webbrowser.open(url)
        elif url and Path(url).is_file():
            os.startfile(url)

    def _export_template_xlsx(self) -> None:
        default_name = str(Path.home() / "Desktop" / "Mau_Google_Sheets_TPSourceSync.xlsx")
        if not Path(default_name).parent.is_dir():
            default_name = "Mau_Google_Sheets_TPSourceSync.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu file mẫu Google Sheets (.xlsx)",
            default_name,
            "Excel Workbook (*.xlsx)",
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".xlsx"):
            file_path += ".xlsx"
        try:
            saved = write_template_xlsx(Path(file_path))
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi tạo file mẫu", str(exc))
            return
        self._append_log("ok", f"Đã xuất file mẫu Google Sheets: {saved}")
        self.status_signal.emit(f"Đã tạo file mẫu: {saved.name}")
        reply = QMessageBox.question(
            self,
            "Đã tạo file mẫu",
            f"Đã lưu file mẫu tại:\n{saved}\n\n"
            "Bạn có muốn mở file này ngay không? (Sau khi nhập dữ liệu và up lên Google Drive/Sheets, chỉ cần dán link vào tool.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                os.startfile(str(saved))
            except Exception:
                webbrowser.open(saved.as_uri())

    def _on_date_range_toggle(self, checked: bool) -> None:
        self.date_from_edit.setEnabled(checked)
        self.date_to_edit.setEnabled(checked)
        self._apply_filters()

    def _apply_date_preset(self, days_back: int, to_offset: int) -> None:
        today = QDate.currentDate()
        for w in (self.date_from_edit, self.date_to_edit, self.use_date_range_cb):
            w.blockSignals(True)
        self.date_from_edit.setDate(today.addDays(-days_back))
        self.date_to_edit.setDate(today.addDays(-to_offset))
        self.use_date_range_cb.setChecked(True)
        self.date_from_edit.setEnabled(True)
        self.date_to_edit.setEnabled(True)
        for w in (self.date_from_edit, self.date_to_edit, self.use_date_range_cb):
            w.blockSignals(False)
        self._apply_filters()

    def _current_date_range_iso(self) -> tuple[str, str]:
        if not self.use_date_range_cb.isChecked():
            return "", ""
        q1 = self.date_from_edit.date()
        q2 = self.date_to_edit.date()
        return (
            f"{q1.year():04d}-{q1.month():02d}-{q1.day():02d}",
            f"{q2.year():04d}-{q2.month():02d}-{q2.day():02d}",
        )

    def _fetch_sheet(self) -> None:
        if self._load_worker and self._load_worker.isRunning():
            return
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.warning(self, "Thiếu link", "Vui lòng nhập link Google Sheets.")
            return
        self._save_ui_settings()
        self.btn_fetch.setEnabled(False)
        self.btn_fetch.setText("⏳ Đang tải Sheet...")
        self.status_signal.emit("Đang tải dữ liệu từ Google Sheets...")
        self._append_log("info", "Đang tải Google Sheets...")

        self._load_worker = _SheetLoadWorker(
            url, int(self.usd_rate_spin.value()), self.db, self
        )
        self._load_worker.loaded.connect(self._on_sheet_loaded)
        self._load_worker.failed.connect(self._on_sheet_load_failed)
        self._load_worker.start()

    def _on_sheet_load_failed(self, err: str) -> None:
        self.btn_fetch.setEnabled(True)
        self.btn_fetch.setText("📥  Tải && Đọc Sheet")
        self.status_signal.emit(f"Lỗi đọc Google Sheets: {err}")
        self._append_log("err", f"Không đọc được Google Sheets: {err}")
        QMessageBox.critical(self, "Lỗi đọc Google Sheets", err)

    def _rebuild_district_chips(self, sheet_names: List[str]) -> None:
        while self.district_chips_lay.count():
            item = self.district_chips_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._district_buttons.clear()

        for name in sheet_names:
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setChecked(True)
            btn.setProperty("class", "DistrictChip")
            btn.toggled.connect(self._apply_filters)
            self.district_chips_lay.addWidget(btn)
            self._district_buttons[name] = btn

    def _set_all_district_tabs(self, checked: bool) -> None:
        for btn in self._district_buttons.values():
            btn.blockSignals(True)
            btn.setChecked(checked)
            btn.blockSignals(False)
        self._apply_filters()

    def _on_sheet_loaded(self, data: dict) -> None:
        self.btn_fetch.setEnabled(True)
        self.btn_fetch.setText("📥  Tải && Đọc Sheet")

        self._sheet_names = list(data.get("sheets") or [])
        self._all_rows = list(data.get("rows") or [])
        self._scanned_status = dict(data.get("scanned_status") or {})
        self._live_status.clear()

        self._rebuild_district_chips(self._sheet_names)

        # Mặc định tích sẵn các căn Trống, có link ảnh, chưa sync thành công và không phải giá bán
        self._selected_keys.clear()
        for r in self._all_rows:
            if (
                r.is_available
                and r.image_link
                and not r.is_sale_price
                and r.dedupe_key not in self._scanned_status
            ):
                self._selected_keys.add(r.dedupe_key)

        avail_cnt = sum(1 for r in self._all_rows if r.is_available)
        img_cnt = sum(1 for r in self._all_rows if r.image_link)
        self._append_log(
            "ok",
            f"Đã đọc {len(self._sheet_names)} tab quận, {len(self._all_rows)} căn "
            f"({avail_cnt} căn Trống · {img_cnt} căn có link ảnh).",
        )
        self.status_signal.emit(
            f"Đã tải {len(self._all_rows)} căn từ {len(self._sheet_names)} tab Google Sheets."
        )
        self._apply_filters()

    def _apply_filters(self) -> None:
        active_tabs = {
            name for name, btn in self._district_buttons.items() if btn.isChecked()
        }
        st_mode = str(self.status_filter_combo.currentData() or "available")
        query = self.search_edit.text().strip()
        d_from, d_to = self._current_date_range_iso()

        filtered: List[SheetApartmentRow] = []
        for r in self._all_rows:
            if self._district_buttons and r.sheet_name not in active_tabs:
                continue
            if st_mode == "available" and not r.is_available:
                continue
            if st_mode == "avail_unclassified" and r.is_rented:
                continue
            if (d_from or d_to) and not matches_check_date_range(
                r.check_date_iso, d_from, d_to
            ):
                continue
            if query and not matches_slash_search(
                query, r.source_code, r.project, r.building, r.district, r.unit_number
            ):
                continue
            filtered.append(r)

        self._filtered_rows = filtered
        self._populate_table()

    def _make_checkbox_cell(self, key: str, checked: bool) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cb = QCheckBox()
        cb.setChecked(checked)
        cb.setStyleSheet(
            "QCheckBox { background: transparent; spacing: 0px; }"
            "QCheckBox::indicator { width: 16px; height: 16px; border: 1.5px solid #9ca3af; border-radius: 4px; background: #ffffff; }"
            "QCheckBox::indicator:checked { background: #2563eb; border-color: #1d4ed8; }"
        )
        cb.toggled.connect(lambda state, k=key: self._on_row_checkbox_toggled(k, state))
        lay.addWidget(cb)
        self._row_checkboxes[key] = cb
        return wrap

    def _populate_table(self) -> None:
        self._block_table_check = True
        self.table.setUpdatesEnabled(False)
        try:
            self._row_index_by_key.clear()
            self._row_checkboxes.clear()
            self.table.setRowCount(len(self._filtered_rows))

            for idx, r in enumerate(self._filtered_rows):
                self._row_index_by_key[r.dedupe_key] = idx

                self.table.setCellWidget(
                    idx,
                    0,
                    self._make_checkbox_cell(r.dedupe_key, r.dedupe_key in self._selected_keys),
                )

                dist_disp = r.district if r.district == r.sheet_name else f"{r.district} ({r.sheet_name})"
                self.table.setItem(idx, 1, QTableWidgetItem(dist_disp))
                self.table.setItem(idx, 2, QTableWidgetItem(r.source_code or "—"))

                loc_parts = [r.project]
                if r.building:
                    loc_parts.append(f"Tòa {r.building}")
                if r.floor_label:
                    loc_parts.append(f"T.{r.floor_label}")
                if r.unit_number:
                    loc_parts.append(f"C.{r.unit_number}")
                loc_txt = " · ".join(p for p in loc_parts if p)
                loc_item = QTableWidgetItem(loc_txt)
                loc_item.setToolTip(loc_txt)
                self.table.setItem(idx, 3, loc_item)

                room_txt = r.bedrooms_raw or r.room_type
                self.table.setItem(idx, 4, QTableWidgetItem(room_txt))
                self.table.setItem(idx, 5, QTableWidgetItem(f"{r.area:g} m²" if r.area > 0 else "—"))
                price_txt = f"{r.price_millions:g}" if r.price_millions > 0 else "—"
                if r.price_usd_raw or "$" in r.price_vnd_raw:
                    price_txt += " ($)"
                self.table.setItem(idx, 6, QTableWidgetItem(price_txt))
                self.table.setItem(idx, 7, QTableWidgetItem(r.option_raw or "—"))
                self.table.setItem(idx, 8, QTableWidgetItem(r.check_date_iso or "—"))

                img_flag = "📷 Có ảnh" if r.image_link else "⚠ Không ảnh"
                tt_item = QTableWidgetItem(f"{r.status_label} · {img_flag}")
                if not r.image_link:
                    tt_item.setForeground(QColor("#d97706"))
                elif r.is_rented:
                    tt_item.setForeground(QColor("#dc2626"))
                self.table.setItem(idx, 9, tt_item)

                live = self._live_status.get(r.dedupe_key)
                if live:
                    st_tag, st_note = live
                elif r.dedupe_key in self._scanned_status:
                    st_tag, st_note = "scanned", f"Đã sync ({self._scanned_status[r.dedupe_key]})"
                elif r.warnings:
                    st_tag, st_note = "warn", "Chờ · " + ", ".join(r.warnings)
                else:
                    st_tag, st_note = "ready", "Sẵn sàng"

                st_item = QTableWidgetItem(st_note)
                st_item.setToolTip(st_note)
                self._style_status_item(st_item, st_tag)
                self.table.setItem(idx, 10, st_item)
        finally:
            self.table.setUpdatesEnabled(True)
            self._block_table_check = False
        self._update_selected_counter()

    @staticmethod
    def _style_status_item(item: QTableWidgetItem, tag: str) -> None:
        colors = {
            "done": "#16a34a",
            "dry_ok": "#2563eb",
            "running": "#2563eb",
            "scanned": "#6b7280",
            "skipped": "#d97706",
            "warn": "#d97706",
            "error": "#dc2626",
            "ready": "#111827",
        }
        item.setForeground(QColor(colors.get(tag, "#111827")))

    def _on_row_checkbox_toggled(self, key: str, checked: bool) -> None:
        if self._block_table_check or not key:
            return
        if checked:
            self._selected_keys.add(key)
        else:
            self._selected_keys.discard(key)
        self._update_selected_counter()

    def _on_table_double_click(self, row_idx: int, _col: int) -> None:
        if 0 <= row_idx < len(self._filtered_rows):
            link = self._filtered_rows[row_idx].image_link
            if link:
                webbrowser.open(link)
            else:
                QMessageBox.information(self, "Không có link ảnh", "Dòng này không có đường dẫn ảnh.")

    def _preview_selected_row(self) -> None:
        cur_row = self.table.currentRow()
        if cur_row < 0 or cur_row >= len(self._filtered_rows):
            if self._filtered_rows:
                cur_row = 0
            else:
                QMessageBox.information(self, "Chưa có dữ liệu", "Hãy tải Google Sheets trước.")
                return
        qd = self.verify_date_edit.date()
        verify_iso = f"{qd.year():04d}-{qd.month():02d}-{qd.day():02d}"
        dlg = _SheetRowPreviewDialog(
            self._filtered_rows[cur_row],
            default_phone=self.default_phone_edit.text().strip(),
            default_verify_date=verify_iso,
            parent=self,
        )
        dlg.exec()

    def _update_selected_counter(self) -> None:
        visible_selected = sum(
            1 for r in self._filtered_rows if r.dedupe_key in self._selected_keys
        )
        self.btn_start.setText(f"🚀  Bắt đầu đồng bộ ({visible_selected} căn)")
        self.summary_lbl.setText(
            f"Hiển thị {len(self._filtered_rows)}/{len(self._all_rows)} căn · "
            f"Đã chọn {visible_selected} căn"
        )

    def _sync_checkbox_widgets(self) -> None:
        self._block_table_check = True
        for key, cb in self._row_checkboxes.items():
            cb.setChecked(key in self._selected_keys)
        self._block_table_check = False
        self._update_selected_counter()

    def _select_all_visible(self) -> None:
        for r in self._filtered_rows:
            self._selected_keys.add(r.dedupe_key)
        self._sync_checkbox_widgets()

    def _unselect_all_visible(self) -> None:
        for r in self._filtered_rows:
            self._selected_keys.discard(r.dedupe_key)
        self._sync_checkbox_widgets()

    def _select_unsynced_with_images(self) -> None:
        for r in self._filtered_rows:
            if (
                r.image_link
                and not r.is_sale_price
                and r.dedupe_key not in self._scanned_status
            ):
                self._selected_keys.add(r.dedupe_key)
            else:
                self._selected_keys.discard(r.dedupe_key)
        self._sync_checkbox_widgets()

    def _start_sync(self) -> None:
        if self.is_running():
            return
        selected_rows = [
            r for r in self._filtered_rows if r.dedupe_key in self._selected_keys
        ]
        if not selected_rows:
            QMessageBox.information(
                self, "Chưa chọn căn", "Hãy tải Google Sheets và tích chọn ít nhất 1 căn hộ."
            )
            return

        publish_mode = str(self.publish_mode_combo.currentData() or "draft")
        dry_run = self.dry_run_cb.isChecked()
        if publish_mode == "direct_live" and not dry_run:
            reply = QMessageBox.question(
                self,
                "Xác nhận đăng thẳng lên Website",
                f"Bạn đã chọn chế độ ĐĂNG THẲNG {len(selected_rows)} căn lên trang chính "
                f"(tự cấp mã HR-xxxxxx, bỏ qua bước duyệt nháp).\n\nTiếp tục?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._save_ui_settings()
        self._is_paused = False
        self.btn_start.setEnabled(False)
        self.btn_fetch.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_pause.setText("⏸  Tạm dừng")
        self.btn_stop.setEnabled(True)

        self.progress.setRange(0, len(selected_rows))
        self.progress.setValue(0)
        self.kpi_created.setText("0")
        self.kpi_push.setText("0")
        self.kpi_skipped.setText("0")
        self.kpi_images.setText("0")
        self.kpi_errors.setText("0")

        qd = self.verify_date_edit.date()
        verify_iso = f"{qd.year():04d}-{qd.month():02d}-{qd.day():02d}"
        d_from, d_to = self._current_date_range_iso()
        opts = SheetsSyncOptions(
            publish_mode=publish_mode,
            default_phone=self.default_phone_edit.text().strip(),
            default_verify_date=verify_iso,
            check_date_from=d_from,
            check_date_to=d_to,
            skip_no_images=self.skip_no_img_cb.isChecked(),
            skip_sale_prices=self.skip_sale_cb.isChecked(),
            ignore_local_history=self.ignore_history_cb.isChecked(),
            overwrite_existing=self.ignore_history_cb.isChecked(),
            dry_run=dry_run,
        )

        self.worker = SheetsSyncWorker(self.cfg, selected_rows, opts, self.db, self)
        self.worker.log_emitted.connect(self._append_log)
        self.worker.status_changed.connect(self.status_signal.emit)
        self.worker.stats_updated.connect(self._on_stats_updated)
        self.worker.row_status_updated.connect(self._on_row_status_updated)
        self.worker.finished_summary.connect(self._on_finished)
        self.worker.fatal_error.connect(self._on_fatal_error)
        self.worker.start()

    def _toggle_pause(self) -> None:
        if not self.is_running() or not self.worker:
            return
        self._is_paused = not self._is_paused
        self.worker.set_paused(self._is_paused)
        self.btn_pause.setText("▶  Tiếp tục" if self._is_paused else "⏸  Tạm dừng")

    def stop_sync(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            self._append_log("warn", "Đang dừng an toàn sau khi hoàn tất căn hiện tại...")
            self.btn_stop.setEnabled(False)
            self.btn_pause.setEnabled(False)

    def _on_row_status_updated(self, dedupe_key: str, tag: str, note: str) -> None:
        self._live_status[dedupe_key] = (tag, note)
        if tag == "done":
            self._scanned_status[dedupe_key] = "uploaded"
        idx = self._row_index_by_key.get(dedupe_key)
        if idx is not None and 0 <= idx < self.table.rowCount():
            item = self.table.item(idx, 10)
            if item is None:
                item = QTableWidgetItem(note)
                self.table.setItem(idx, 10, item)
            else:
                item.setText(note)
            item.setToolTip(note)
            self._style_status_item(item, tag)

    def _on_stats_updated(self, stats: dict) -> None:
        self.progress.setValue(int(stats.get("processed") or 0))
        self.kpi_created.setText(str(stats.get("created") or 0))
        self.kpi_push.setText(str(stats.get("push_suggested") or 0))
        self.kpi_skipped.setText(str(stats.get("skipped") or 0))
        self.kpi_images.setText(str(stats.get("uploaded_images") or 0))
        self.kpi_errors.setText(str(stats.get("errors") or 0))
        used_b = int(stats.get("storage_used_bytes") or 0)
        if used_b > 0:
            self.storage_bytes_changed.emit(used_b)

    def _reset_run_buttons(self) -> None:
        self.btn_start.setEnabled(True)
        self.btn_fetch.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("⏸  Tạm dừng")
        self.btn_stop.setEnabled(False)

    def _on_finished(self, stats: dict) -> None:
        self._reset_run_buttons()
        self._on_stats_updated(stats)
        self._append_log(
            "ok",
            f"Xong đợt {stats.get('batch_id')}: {stats.get('created', 0)} thành công · "
            f"{stats.get('push_suggested', 0)} gợi ý Push · {stats.get('skipped', 0)} bỏ qua · "
            f"{stats.get('uploaded_images', 0)} ảnh ({format_bytes(stats.get('uploaded_bytes', 0))}) · "
            f"{stats.get('errors', 0)} lỗi.",
        )
        self.sync_completed.emit(stats)

    def _on_fatal_error(self, err: str) -> None:
        self._reset_run_buttons()
        QMessageBox.critical(self, "Lỗi đồng bộ Google Sheets", err)
