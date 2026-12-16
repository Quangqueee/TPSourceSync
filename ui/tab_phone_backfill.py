from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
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
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.firebase_client import FirebaseRestClient
from core.parser import format_iso_vn
from core.phone_backfill import (
    DEFAULT_STALE_PHONE_PATTERNS,
    PhoneAuditPlan,
    PhoneBackfillJobOptions,
    PhoneBackfillWorker,
    PhoneLookupGroup,
    PhoneSkippedEntry,
    build_phone_audit_plan,
    export_phone_backfill_history_csv,
    export_phone_backfill_report_csv,
)


class _ScanBgTask(QThread):
    ok = pyqtSignal(object)
    err = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.ok.emit(self._fn())
        except Exception as exc:
            self.err.emit(str(exc))


_STATUS_LABELS: Dict[str, tuple[str, str]] = {
    "pending": ("Chờ chạy", "#6b7280"),
    "running": ("Đang tìm...", "#b45309"),
    "updated": ("✅ Đã cập nhật", "#047857"),
    "partial_updated": ("✅ Cập nhật một phần", "#047857"),
    "dry_found": ("🧪 Tìm thấy (Dry-run)", "#1d4ed8"),
    "address_mismatch": ("⚠ Lệch địa chỉ (đã chặn)", "#c2410c"),
    "not_found": ("❌ Không thấy nhà trên app", "#b91c1c"),
    "no_phone": ("📵 App chưa có SĐT", "#c2410c"),
    "skipped": ("📝 Bỏ qua (thiếu mã / không số)", "#6b7280"),
    "sync_failed": ("📦 Tin Sync lỗi / thiếu ĐC", "#9333ea"),
    "error": ("⚠ Lỗi thao tác", "#b91c1c"),
}


class PhoneBackfillTab(QWidget):
    """
    Tab quét Database tìm các căn hộ dính SĐT cũ/mẫu ('Chưa', 0355885851, 0327392110, trống),
    gom nhóm theo Mã nguồn, tự động tìm trên app TP Source qua LDPlayer và cập nhật SĐT chuẩn hàng loạt.
    Các mã nhân sự không có số đằng sau (VD: Việt Hoàng, Nhung...) được tự động ghi chú & bỏ qua.
    """

    status_signal = pyqtSignal(str)
    phones_updated = pyqtSignal(dict)

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self.worker: Optional[PhoneBackfillWorker] = None
        self._scan_task: Optional[_ScanBgTask] = None
        self._paused = False

        self._plan: Optional[PhoneAuditPlan] = None
        self._visible_groups: List[PhoneLookupGroup] = []
        self._group_by_key: Dict[str, PhoneLookupGroup] = {}
        self._group_row_by_key: Dict[str, int] = {}
        self._history_all_rows: List[Dict[str, Any]] = []
        self._history_visible_rows: List[Dict[str, Any]] = []

        self._build_ui()
        self._load_saved_notes_banner()
        self._reload_history_table()

    def is_running(self) -> bool:
        return bool(self.worker and self.worker.isRunning())

    def stop_job(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.request_stop()
            self._append_log("warn", "Đang dừng an toàn sau mã hiện tại...")
            self.status_signal.emit("Đang dừng cập nhật SĐT...")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 8)
        root.setSpacing(8)

        # ============ KHỐI CẤU HÌNH QUÉT & CHẠY ============
        cfg_card = QFrame()
        cfg_card.setProperty("class", "Card")
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        lbl_pat = QLabel("SĐT / từ khóa cần quét:")
        lbl_pat.setProperty("class", "SectionTitle")
        self.patterns_input = QLineEdit(DEFAULT_STALE_PHONE_PATTERNS)
        self.patterns_input.setPlaceholderText("VD: Chưa, 0355885851, 0327392110")
        self.patterns_input.setToolTip(
            "Phân cách bởi dấu phẩy. Khớp cả từ khóa chữ (không phân biệt hoa/dấu) lẫn SĐT mẫu."
        )
        row1.addWidget(lbl_pat)
        row1.addWidget(self.patterns_input, 2)

        self.chk_include_empty = QCheckBox("Gồm căn trống SĐT")
        self.chk_include_empty.setChecked(True)
        row1.addWidget(self.chk_include_empty)

        self.chk_include_staff_num = QCheckBox("Tìm cả mã nhân sự có số (VD: Tiến Anh - 10)")
        self.chk_include_staff_num.setChecked(True)
        row1.addWidget(self.chk_include_staff_num)

        self.chk_force_full = QCheckBox("Tải full DB (bỏ cache)")
        self.chk_force_full.setChecked(False)
        self.chk_force_full.setToolTip(
            "Mặc định dùng Delta Cache để tiết kiệm Firestore reads. Bật nếu vừa đổi file serviceAccountKey sang web khác."
        )
        row1.addWidget(self.chk_force_full)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.chk_copy_paste = QCheckBox("Thử Copy→Paste (tự chuyển ADB siêu tốc)")
        self.chk_copy_paste.setChecked(True)
        self.chk_copy_paste.setToolTip(
            "Thử Paste 1 lần đầu phiên; nếu LDPlayer/Flutter không nhận KEYCODE_PASTE sẽ tự chuyển sang "
            "nhập ADB không dấu có đọc lại xác minh (nhanh gấp 10 lần, TP Source tìm chuẩn cả ĐĐ/BĐ lẫn tên nhân sự)."
        )
        row2.addWidget(self.chk_copy_paste)

        self.chk_verify_address = QCheckBox("Kiểm tra khớp địa chỉ (phố / ngõ) trước khi ghi")
        self.chk_verify_address.setChecked(True)
        self.chk_verify_address.setToolTip(
            "Khớp tên phố & số ngõ/ngách (VD: '32/18/? Tô Ngọc Vân' ↔ 'Ngõ 32 ngách 18 Tô Ngọc Vân'). "
            "Nếu lệch ngõ/phố/quận sẽ TỰ CHẶN không ghi đè và lưu sang tab Ghi chú để kiểm tra tay."
        )
        row2.addWidget(self.chk_verify_address)

        self.chk_clear_filter = QCheckBox("Gỡ bộ lọc TP Source trước khi tìm")
        self.chk_clear_filter.setChecked(True)
        row2.addWidget(self.chk_clear_filter)

        self.chk_fallback_8s = QCheckBox("Tìm thêm tab 8s")
        self.chk_fallback_8s.setChecked(True)
        row2.addWidget(self.chk_fallback_8s)
        row2.addStretch()
        cl.addLayout(row2)

        row2b = QHBoxLayout()
        row2b.setSpacing(10)
        self.chk_update_address = QCheckBox("Cập nhật luôn Địa chỉ chính xác")
        self.chk_update_address.setChecked(True)
        self.chk_update_address.setToolTip(
            "Khi khớp mã & địa chỉ, đồng bộ luôn trường `address` (Địa chỉ chính xác nội bộ) từ TP Source "
            "(đã lọc bỏ tên phòng của tin mẫu; giữ nguyên `title` công khai & không ghi đè hạ cấp)."
        )
        row2b.addWidget(self.chk_update_address)

        self.chk_update_kw = QCheckBox("Làm mới searchKeywords web")
        self.chk_update_kw.setChecked(True)
        self.chk_update_kw.setToolTip(
            "Tự bỏ chữ 'Chưa' / SĐT cũ khỏi searchKeywords và thêm SĐT + Địa chỉ chính xác mới để ô tìm kiếm Admin chuẩn ngay."
        )
        row2b.addWidget(self.chk_update_kw)

        self.chk_dry_run = QCheckBox("Chạy thử (Dry-run)")
        self.chk_dry_run.setChecked(False)
        self.chk_dry_run.setToolTip("Chỉ tra cứu SĐT & địa chỉ chính xác trên TP Source, chưa ghi lên Firestore.")
        row2b.addWidget(self.chk_dry_run)

        row2b.addStretch()

        row2b.addWidget(QLabel("Giới hạn mã:"))
        self.spin_max_groups = QSpinBox()
        self.spin_max_groups.setRange(0, 5000)
        self.spin_max_groups.setValue(0)
        self.spin_max_groups.setSpecialValueText("Tất cả")
        self.spin_max_groups.setFixedWidth(84)
        row2b.addWidget(self.spin_max_groups)

        row2b.addWidget(QLabel("Nghỉ (s):"))
        self.spin_delay = QDoubleSpinBox()
        self.spin_delay.setRange(0.5, 10.0)
        self.spin_delay.setSingleStep(0.2)
        self.spin_delay.setValue(1.4)
        self.spin_delay.setFixedWidth(68)
        row2b.addWidget(self.spin_delay)
        cl.addLayout(row2b)

        # Hàng nút thao tác chính
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_scan = QPushButton("🔍  1. Quét Database")
        self.btn_scan.clicked.connect(self.scan_database)
        btn_row.addWidget(self.btn_scan)

        self.btn_run = QPushButton("▶  2. Chạy cập nhật SĐT")
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.setEnabled(False)
        self.btn_run.clicked.connect(self.start_backfill)
        btn_row.addWidget(self.btn_run)

        self.btn_pause = QPushButton("⏸ Tạm dừng")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self.toggle_pause)
        btn_row.addWidget(self.btn_pause)

        self.btn_stop = QPushButton("⏹ Dừng")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_job)
        btn_row.addWidget(self.btn_stop)

        self.btn_export = QPushButton("📄 Xuất ghi chú & báo cáo (CSV)")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.export_csv)
        btn_row.addWidget(self.btn_export)

        btn_row.addStretch()

        self.progress = QProgressBar()
        self.progress.setFixedWidth(210)
        self.progress.setFixedHeight(20)
        self.progress.setValue(0)
        self.progress.setFormat("%v / %m mã")
        btn_row.addWidget(self.progress)
        cl.addLayout(btn_row)
        root.addWidget(cfg_card)

        # ============ THANH THỐNG KÊ NHANH ============
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self.kpi_stale = QLabel("Căn cần sửa SĐT: —")
        self.kpi_groups = QLabel("Nhóm mã cần tìm: —")
        self.kpi_skipped = QLabel("Ghi chú bỏ qua / Lệch ĐC: —")
        self.kpi_updated = QLabel("Đã cập nhật: 0 mã (0 căn)")
        self.kpi_not_found = QLabel("Không thấy / Lệch ĐC: 0")
        for lbl, cls in (
            (self.kpi_stale, "PillNeutral"),
            (self.kpi_groups, "PillWarn"),
            (self.kpi_skipped, "PillWarn"),
            (self.kpi_updated, "PillOk"),
            (self.kpi_not_found, "PillErr"),
        ):
            lbl.setProperty("class", cls)
            kpi_row.addWidget(lbl)
        kpi_row.addStretch()
        root.addLayout(kpi_row)

        # ============ SUB-TABS: DANH SÁCH MÃ / GHI CHÚ BỎ QUA / NHẬT KÝ ============
        self.sub_tabs = QTabWidget()
        root.addWidget(self.sub_tabs, 1)

        # --- Sub-tab 1: Nhóm mã nguồn sẵn sàng tìm ---
        ready_page = QWidget()
        rl = QVBoxLayout(ready_page)
        rl.setContentsMargins(0, 6, 0, 0)
        rl.setSpacing(6)

        filter_row = QHBoxLayout()
        self.filter_code_input = QLineEdit()
        self.filter_code_input.setPlaceholderText("Lọc nhanh theo mã nguồn, quận, địa chỉ, SĐT cũ...")
        self.filter_code_input.textChanged.connect(self._render_groups_table)
        filter_row.addWidget(self.filter_code_input, 2)

        self.filter_cat_combo = QComboBox()
        self.filter_cat_combo.addItem("Tất cả loại mã", "all")
        self.filter_cat_combo.addItem("Chỉ Mã quận chuẩn (HK, BĐ, ĐĐ...)", "district_code")
        self.filter_cat_combo.addItem("Chỉ Mã nhân sự có số", "staff_code_with_number")
        self.filter_cat_combo.currentIndexChanged.connect(self._render_groups_table)
        filter_row.addWidget(self.filter_cat_combo)

        self.btn_sel_all = QPushButton("☑ Chọn tất cả")
        self.btn_sel_all.clicked.connect(lambda: self._set_all_checked(True))
        filter_row.addWidget(self.btn_sel_all)

        self.btn_desel_all = QPushButton("☐ Bỏ chọn")
        self.btn_desel_all.clicked.connect(lambda: self._set_all_checked(False))
        filter_row.addWidget(self.btn_desel_all)
        rl.addLayout(filter_row)

        self.groups_table = QTableWidget(0, 9)
        self.groups_table.setHorizontalHeaderLabels(
            [
                "✓",
                "Mã nguồn",
                "Phân loại",
                "Số căn",
                "Quận / Địa chỉ mẫu",
                "SĐT cũ hiện tại",
                "SĐT mới tìm được",
                "Trạng thái",
                "Ghi chú / Gợi ý Web",
            ]
        )
        self.groups_table.setAlternatingRowColors(True)
        self.groups_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.groups_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.groups_table.verticalHeader().setVisible(False)
        gh = self.groups_table.horizontalHeader()
        gh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.groups_table.setColumnWidth(0, 34)
        self.groups_table.setColumnWidth(1, 118)
        self.groups_table.setColumnWidth(2, 115)
        self.groups_table.setColumnWidth(3, 56)
        gh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.groups_table.setColumnWidth(5, 130)
        self.groups_table.setColumnWidth(6, 135)
        self.groups_table.setColumnWidth(7, 135)
        gh.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        rl.addWidget(self.groups_table, 1)
        self.sub_tabs.addTab(ready_page, "📋  Danh sách mã cần tìm (0)")

        # --- Sub-tab 2: Ghi chú bỏ qua (mã nhân sự không có số / thiếu mã) ---
        skip_page = QWidget()
        sl = QVBoxLayout(skip_page)
        sl.setContentsMargins(0, 6, 0, 0)
        sl.setSpacing(6)

        skip_bar = QHBoxLayout()
        self.skip_hint_lbl = QLabel(
            "Liệt kê các căn mã nhân sự không có số (VD: Việt Hoàng, Nhung...), thiếu mã nguồn, "
            "hoặc bị CHẶN do lệch địa chỉ phố/ngõ khi đối chiếu TP Source để kiểm tra thủ công."
        )
        self.skip_hint_lbl.setProperty("class", "Muted")
        skip_bar.addWidget(self.skip_hint_lbl, 1)

        self.btn_copy_skipped = QPushButton("📋 Copy danh sách ghi chú")
        self.btn_copy_skipped.clicked.connect(self._copy_skipped_notes)
        skip_bar.addWidget(self.btn_copy_skipped)
        sl.addLayout(skip_bar)

        self.skipped_table = QTableWidget(0, 7)
        self.skipped_table.setHorizontalHeaderLabels(
            [
                "Mã nguồn",
                "Mã HR",
                "Quận",
                "Địa chỉ hiển thị",
                "SĐT cũ",
                "Lý do quét / Phân loại",
                "Ghi chú bỏ qua / Lệch địa chỉ",
            ]
        )
        self.skipped_table.setAlternatingRowColors(True)
        self.skipped_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.skipped_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.skipped_table.verticalHeader().setVisible(False)
        sh = self.skipped_table.horizontalHeader()
        self.skipped_table.setColumnWidth(0, 130)
        self.skipped_table.setColumnWidth(1, 90)
        self.skipped_table.setColumnWidth(2, 105)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.skipped_table.setColumnWidth(4, 110)
        self.skipped_table.setColumnWidth(5, 135)
        sh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        sl.addWidget(self.skipped_table, 1)
        self.sub_tabs.addTab(skip_page, "📝  Ghi chú bỏ qua & Lệch địa chỉ (0)")

        # --- Sub-tab 3: Lịch sử kiểm tra & Ngoại lệ (không thấy nhà / lệch ĐC / lỗi / tin Sync không đăng được) ---
        hist_page = QWidget()
        hl = QVBoxLayout(hist_page)
        hl.setContentsMargins(0, 6, 0, 0)
        hl.setSpacing(6)

        hist_filter_row = QHBoxLayout()
        hist_filter_row.setSpacing(6)
        self.hist_status_combo = QComboBox()
        self.hist_status_combo.addItem("🔍 Cần kiểm tra lại (Không thấy nhà / Lệch ĐC / Lỗi / Bỏ qua)", "needs_review")
        self.hist_status_combo.addItem("❌ Không thấy nhà trên TP Source", "not_found")
        self.hist_status_combo.addItem("⚠ Lệch địa chỉ (đã chặn)", "address_mismatch")
        self.hist_status_combo.addItem("📵 App chưa có SĐT / mẫu cũ", "no_phone")
        self.hist_status_combo.addItem("📝 Bỏ qua — thiếu mã / nhân sự không số", "skipped")
        self.hist_status_combo.addItem("⚠ Lỗi thao tác / không đọc được", "error")
        self.hist_status_combo.addItem("📦 Tin quét Sync lỗi / thiếu địa chỉ / không đăng được", "sync_failed")
        self.hist_status_combo.addItem("✅ Đã cập nhật SĐT thành công", "updated")
        self.hist_status_combo.addItem("Tất cả lịch sử", "all")
        self.hist_status_combo.currentIndexChanged.connect(self._render_history_table)
        hist_filter_row.addWidget(self.hist_status_combo, 2)

        self.hist_search_input = QLineEdit()
        self.hist_search_input.setPlaceholderText("Tìm theo mã nguồn, mã HR, quận, địa chỉ, SĐT, lý do...")
        self.hist_search_input.textChanged.connect(self._render_history_table)
        hist_filter_row.addWidget(self.hist_search_input, 2)

        btn_hist_reload = QPushButton("🔄 Tải lại")
        btn_hist_reload.clicked.connect(self._reload_history_table)
        hist_filter_row.addWidget(btn_hist_reload)

        btn_hist_copy = QPushButton("📋 Copy đang lọc")
        btn_hist_copy.clicked.connect(self._copy_history_rows)
        hist_filter_row.addWidget(btn_hist_copy)

        btn_hist_export = QPushButton("📄 Xuất CSV đang lọc")
        btn_hist_export.clicked.connect(self._export_history_csv)
        hist_filter_row.addWidget(btn_hist_export)
        hl.addLayout(hist_filter_row)

        self.hist_summary_lbl = QLabel(
            "Double-click vào 1 dòng bất kỳ để copy nhanh Mã nguồn kiểm tra trên TP Source."
        )
        self.hist_summary_lbl.setProperty("class", "Muted")
        hl.addWidget(self.hist_summary_lbl)

        self.history_table = QTableWidget(0, 9)
        self.history_table.setHorizontalHeaderLabels(
            [
                "Trạng thái",
                "Mã nguồn",
                "Mã HR / ID",
                "Quận",
                "Địa chỉ hiển thị",
                "SĐT cũ",
                "SĐT mới / gợi ý",
                "Chi tiết / Lý do",
                "Cập nhật lúc",
            ]
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.cellDoubleClicked.connect(self._on_history_row_double_clicked)
        hh = self.history_table.horizontalHeader()
        self.history_table.setColumnWidth(0, 155)
        self.history_table.setColumnWidth(1, 120)
        self.history_table.setColumnWidth(2, 92)
        self.history_table.setColumnWidth(3, 100)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.history_table.setColumnWidth(5, 105)
        self.history_table.setColumnWidth(6, 110)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.history_table.setColumnWidth(8, 125)
        hl.addWidget(self.history_table, 1)
        self.sub_tabs.addTab(hist_page, "🗂  Lịch sử kiểm tra & Ngoại lệ (0)")

        # --- Sub-tab 4: Nhật ký chạy ---
        log_page = QWidget()
        ll = QVBoxLayout(log_page)
        ll.setContentsMargins(0, 6, 0, 0)
        ll.setSpacing(6)
        log_bar = QHBoxLayout()
        log_bar.addWidget(QLabel("Nhật ký tra cứu TP Source & cập nhật Firestore:"))
        log_bar.addStretch()
        btn_clr_log = QPushButton("Xóa log")
        btn_clr_log.clicked.connect(lambda: self.log_box.clear())
        log_bar.addWidget(btn_clr_log)
        ll.addLayout(log_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(1500)
        self.log_box.setStyleSheet(
            "QPlainTextEdit { background: #111827; color: #e5e7eb; font-family: Consolas, monospace; font-size: 12px; border-radius: 8px; padding: 8px; }"
        )
        ll.addWidget(self.log_box, 1)
        self.sub_tabs.addTab(log_page, "📜  Nhật ký chạy")
        self.sub_tabs.currentChanged.connect(
            lambda idx: self._reload_history_table() if idx == 2 else None
        )

    def _load_saved_notes_banner(self) -> None:
        try:
            saved = self.db.list_phone_backfill_notes(limit=500)
            if saved:
                flagged = [r for r in saved if r.get("status") in ("skipped", "address_mismatch")]
                if flagged:
                    self._render_saved_skipped_notes(flagged)
        except Exception:
            pass

    def _render_saved_skipped_notes(self, rows: List[Dict[str, Any]]) -> None:
        self.skipped_table.setRowCount(len(rows))
        for r, it in enumerate(rows):
            pub = it.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else "—"
            is_mm = it.get("status") == "address_mismatch"
            self.skipped_table.setItem(r, 0, QTableWidgetItem(str(it.get("source_code") or "(Trống)")))
            self.skipped_table.setItem(r, 1, QTableWidgetItem(hr))
            self.skipped_table.setItem(r, 2, QTableWidgetItem(str(it.get("district") or "")))
            self.skipped_table.setItem(r, 3, QTableWidgetItem(str(it.get("title") or "")))
            self.skipped_table.setItem(r, 4, QTableWidgetItem(str(it.get("old_phone") or "(Trống)")))
            cat_item = QTableWidgetItem("⚠ Lệch địa chỉ" if is_mm else "Đã lưu lần quét trước")
            if is_mm:
                cat_item.setForeground(QColor("#c2410c"))
            self.skipped_table.setItem(r, 5, cat_item)
            self.skipped_table.setItem(r, 6, QTableWidgetItem(str(it.get("reason") or "")))
        self.sub_tabs.setTabText(1, f"📝  Ghi chú bỏ qua & Lệch địa chỉ ({len(rows)})")

    def _append_log(self, level: str, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        tag = {"ok": "OK  ", "warn": "WARN", "error": "ERR ", "info": "INFO"}.get(level, "INFO")
        self.log_box.appendPlainText(f"[{ts}] [{tag}] {msg}")

    def _make_fb(self) -> FirebaseRestClient:
        if not self.cfg.service_account_path or not Path(self.cfg.service_account_path).is_file():
            raise RuntimeError("Chưa cấu hình file serviceAccountKey.json hợp lệ trong tab Cài đặt.")
        return FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)

    def scan_database(self) -> None:
        if self.is_running():
            QMessageBox.information(self, "Đang chạy", "Hãy dừng đợt cập nhật hiện tại trước khi quét lại DB.")
            return
        if self._scan_task and self._scan_task.isRunning():
            return

        patterns_text = self.patterns_input.text().strip() or DEFAULT_STALE_PHONE_PATTERNS
        include_empty = self.chk_include_empty.isChecked()
        include_staff_num = self.chk_include_staff_num.isChecked()
        force_full = self.chk_force_full.isChecked()

        self.btn_scan.setEnabled(False)
        self.btn_run.setEnabled(False)
        self.status_signal.emit("Đang quét Database căn hộ lỗi SĐT...")
        self._append_log("info", f"Bắt đầu quét Database (mẫu: {patterns_text}, gồm trống={include_empty})...")

        def job() -> Dict[str, Any]:
            fb = self._make_fb()
            try:
                live_items, sync_info = fb.sync_live_cache(
                    self.db,
                    force_full=force_full,
                    full_refresh_hours=self.cfg.cache_full_refresh_hours,
                    limit=6000,
                )
                project_id = fb.project_id
            finally:
                fb.close()

            plan = build_phone_audit_plan(
                live_items,
                patterns_text=patterns_text,
                include_empty=include_empty,
                include_staff_with_number=include_staff_num,
            )
            # Lưu danh sách ghi chú bỏ qua vào SQLite để không mất khi tắt tool
            if plan.skipped_items:
                self.db.upsert_phone_backfill_notes(
                    [
                        {
                            "apartment_id": s.apartment_id,
                            "public_number": s.public_number,
                            "source_code": s.source_code,
                            "district": s.district,
                            "title": s.title,
                            "old_phone": s.old_phone,
                            "new_phone": "",
                            "status": "skipped",
                            "reason": s.skip_reason,
                        }
                        for s in plan.skipped_items
                    ]
                )
            return {"plan": plan, "sync_info": sync_info, "project_id": project_id}

        def on_ok(res: Dict[str, Any]) -> None:
            self.btn_scan.setEnabled(True)
            plan: PhoneAuditPlan = res["plan"]
            sync_info = res["sync_info"]
            project_id = res["project_id"]

            self._plan = plan
            self._group_by_key = {g.normalized_key: g for g in plan.ready_groups}

            ready_apt_cnt = sum(len(g.apartments) for g in plan.ready_groups)
            self.kpi_stale.setText(f"Căn cần sửa SĐT: {plan.total_stale_apartments} / {plan.total_live_apartments}")
            self.kpi_groups.setText(f"Nhóm mã cần tìm: {len(plan.ready_groups)} ({ready_apt_cnt} căn)")
            self.kpi_skipped.setText(f"Ghi chú bỏ qua / Lệch ĐC: {len(plan.skipped_items)} căn")
            self.kpi_updated.setText("Đã cập nhật: 0 mã (0 căn)")
            self.kpi_not_found.setText("Không thấy / Lệch ĐC: 0")

            self._render_groups_table()
            self._render_skipped_table()
            self._reload_history_table()

            self.btn_run.setEnabled(len(plan.ready_groups) > 0)
            self.btn_export.setEnabled(plan.total_stale_apartments > 0)
            self.progress.setMaximum(max(1, len(plan.ready_groups)))
            self.progress.setValue(0)

            mode = sync_info.get("mode", "delta")
            reads = sync_info.get("reads", 0)
            msg = (
                f"Quét xong DB '{project_id}' ({mode}, ~{reads} reads): "
                f"{plan.total_stale_apartments} căn cần cập nhật SĐT -> "
                f"{len(plan.ready_groups)} nhóm mã sẵn sàng tìm, "
                f"{len(plan.skipped_items)} căn ghi chú bỏ qua."
            )
            self._append_log("ok", msg)
            self.status_signal.emit(msg)

        def on_err(err_msg: str) -> None:
            self.btn_scan.setEnabled(True)
            self._append_log("error", f"Quét Database thất bại: {err_msg}")
            self.status_signal.emit(f"Lỗi quét DB: {err_msg}")
            QMessageBox.critical(self, "Lỗi quét Database", err_msg)

        self._scan_task = _ScanBgTask(job, self)
        self._scan_task.ok.connect(on_ok)
        self._scan_task.err.connect(on_err)
        self._scan_task.start()

    def _render_groups_table(self) -> None:
        if not self._plan:
            return
        q = self.filter_code_input.text().strip().lower()
        cat = self.filter_cat_combo.currentData()

        visible: List[PhoneLookupGroup] = []
        for g in self._plan.ready_groups:
            if cat != "all" and g.category != cat:
                continue
            if q:
                hay = " ".join(
                    [
                        g.display_code,
                        g.normalized_key,
                        g.found_phone,
                        g.web_hint_phone,
                        *(f"{a.district} {a.title} {a.old_phone}" for a in g.apartments[:5]),
                    ]
                ).lower()
                if q not in hay:
                    continue
            visible.append(g)

        self._visible_groups = visible
        self._group_row_by_key.clear()
        self.groups_table.setRowCount(len(visible))

        for r, g in enumerate(visible):
            self._group_row_by_key[g.normalized_key] = r
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk_item.setCheckState(
                Qt.CheckState.Unchecked
                if g.status in ("updated",)
                else Qt.CheckState.Checked
            )
            self.groups_table.setItem(r, 0, chk_item)
            self.groups_table.setItem(r, 1, QTableWidgetItem(g.display_code))
            self.groups_table.setItem(r, 2, QTableWidgetItem(g.category_label))
            cnt_item = QTableWidgetItem(str(len(g.apartments)))
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.groups_table.setItem(r, 3, cnt_item)

            sample_a = g.apartments[0]
            loc_str = f"{sample_a.district} · {sample_a.title}" if sample_a.district else sample_a.title
            self.groups_table.setItem(r, 4, QTableWidgetItem(loc_str))

            old_phones = sorted({a.old_phone or "(Trống)" for a in g.apartments})
            self.groups_table.setItem(r, 5, QTableWidgetItem(", ".join(old_phones[:3])))
            self.groups_table.setItem(r, 6, QTableWidgetItem(g.found_phone or "—"))

            st_text, st_color = _STATUS_LABELS.get(g.status, (g.status, "#374151"))
            st_item = QTableWidgetItem(st_text)
            st_item.setForeground(QColor(st_color))
            self.groups_table.setItem(r, 7, st_item)

            note_txt = g.note
            if not note_txt and g.web_hint_phone:
                note_txt = f"Web cùng mã đang có: {g.web_hint_phone}"
            self.groups_table.setItem(r, 8, QTableWidgetItem(note_txt))

        self.sub_tabs.setTabText(0, f"📋  Danh sách mã cần tìm ({len(visible)})")

    def _render_skipped_table(self) -> None:
        if not self._plan:
            return
        items = self._plan.skipped_items
        self.skipped_table.setRowCount(len(items))
        for r, s in enumerate(items):
            hr = f"HR-{s.public_number:06d}" if s.public_number else "—"
            is_mm = s.category == "address_mismatch"
            self.skipped_table.setItem(r, 0, QTableWidgetItem(s.source_code or "(Trống)"))
            self.skipped_table.setItem(r, 1, QTableWidgetItem(hr))
            self.skipped_table.setItem(r, 2, QTableWidgetItem(s.district))
            self.skipped_table.setItem(r, 3, QTableWidgetItem(s.title))
            self.skipped_table.setItem(r, 4, QTableWidgetItem(s.old_phone or "(Trống)"))
            reason_col = QTableWidgetItem(
                f"⚠ Lệch địa chỉ ({s.match_reason})" if is_mm else s.match_reason
            )
            if is_mm:
                reason_col.setForeground(QColor("#c2410c"))
            self.skipped_table.setItem(r, 5, reason_col)
            skip_item = QTableWidgetItem(s.skip_reason)
            if is_mm:
                skip_item.setForeground(QColor("#c2410c"))
            self.skipped_table.setItem(r, 6, skip_item)
        self.sub_tabs.setTabText(1, f"📝  Ghi chú bỏ qua & Lệch địa chỉ ({len(items)})")
        self.kpi_skipped.setText(f"Ghi chú bỏ qua / Lệch ĐC: {len(items)} căn")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for r in range(self.groups_table.rowCount()):
            it = self.groups_table.item(r, 0)
            if it:
                it.setCheckState(state)

    def _selected_groups(self) -> List[PhoneLookupGroup]:
        chosen: List[PhoneLookupGroup] = []
        for r, g in enumerate(self._visible_groups):
            it = self.groups_table.item(r, 0)
            if it and it.checkState() == Qt.CheckState.Checked:
                chosen.append(g)
        return chosen

    def start_backfill(self) -> None:
        if self.is_running() or not self._plan:
            return
        selected = self._selected_groups()
        if not selected:
            QMessageBox.information(self, "Chưa chọn mã", "Hãy tick chọn ít nhất 1 mã nguồn cần tìm SĐT.")
            return

        dry_run = self.chk_dry_run.isChecked()
        max_g = int(self.spin_max_groups.value())
        eff_groups = selected[:max_g] if max_g > 0 else selected
        eff_apts = sum(len(g.apartments) for g in eff_groups)

        if not dry_run:
            verify_txt = (
                "• Bật kiểm tra khớp địa chỉ (phố / ngõ): căn bị lệch địa chỉ sẽ tự chặn & ghi chú.\n"
                if self.chk_verify_address.isChecked()
                else "• Đang TẮT kiểm tra địa chỉ — chỉ đối chiếu theo mã nguồn.\n"
            )
            addr_txt = (
                "• Bật đồng bộ Địa chỉ chính xác (trường `address` nội bộ, không đổi tiêu đề công khai).\n"
                if self.chk_update_address.isChecked()
                else ""
            )
            reply = QMessageBox.question(
                self,
                "Xác nhận cập nhật SĐT",
                f"Tool sẽ tự động tìm {len(eff_groups)} mã nguồn trên app TP Source (LDPlayer 9) "
                f"và cập nhật SĐT chuẩn cho tối đa {eff_apts} căn hộ trên Firestore.\n\n"
                f"{verify_txt}"
                f"{addr_txt}"
                f"• Mọi thay đổi đều được ghi vào Lịch sử SĐT (có thể Hoàn tác 1 chạm).\n"
                f"• Hãy đảm bảo LDPlayer đang mở sẵn app TP Source.\n\n"
                f"Bắt đầu chạy ngay?",
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        opts = PhoneBackfillJobOptions(
            groups=eff_groups,
            stale_keywords=list(self._plan.keywords),
            stale_numbers=list(self._plan.numbers),
            clear_filters_first=self.chk_clear_filter.isChecked(),
            fallback_8s_tab=self.chk_fallback_8s.isChecked(),
            update_search_keywords=self.chk_update_kw.isChecked(),
            update_exact_address=self.chk_update_address.isChecked(),
            verify_address=self.chk_verify_address.isChecked(),
            always_copy_paste_search=self.chk_copy_paste.isChecked(),
            dry_run=dry_run,
            max_groups=max_g,
            delay_between_codes_s=float(self.spin_delay.value()),
        )

        self._paused = False
        self.progress.setMaximum(max(1, len(eff_groups)))
        self.progress.setValue(0)
        self.btn_scan.setEnabled(False)
        self.btn_run.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_pause.setText("⏸ Tạm dừng")
        self.btn_stop.setEnabled(True)

        self.worker = PhoneBackfillWorker(self.cfg, opts, self.db, self)
        self.worker.log_emitted.connect(self._append_log)
        self.worker.status_changed.connect(self.status_signal.emit)
        self.worker.group_updated.connect(self._on_group_updated)
        self.worker.progress_updated.connect(self._on_progress_updated)
        self.worker.finished_summary.connect(self._on_finished)
        self.worker.fatal_error.connect(self._on_fatal_error)
        self.worker.start()

    def toggle_pause(self) -> None:
        if not self.is_running() or not self.worker:
            return
        self._paused = not self._paused
        self.worker.set_paused(self._paused)
        self.btn_pause.setText("▶ Tiếp tục" if self._paused else "⏸ Tạm dừng")

    def _on_group_updated(self, payload: Dict[str, Any]) -> None:
        key = str(payload.get("key") or "")
        st = str(payload.get("status") or "pending")
        phone = str(payload.get("found_phone") or "")
        tp_addr = str(payload.get("tp_address") or "")
        note = str(payload.get("note") or "")
        mismatch_entries = payload.get("mismatch_entries") or []

        grp = self._group_by_key.get(key)
        if grp:
            grp.status = st
            if phone:
                grp.found_phone = phone
            if tp_addr:
                grp.matched_tp_address = tp_addr
            grp.note = note

        row = self._group_row_by_key.get(key)
        if row is not None and row < self.groups_table.rowCount():
            if phone:
                phone_label = f"{phone} (chặn)" if st == "address_mismatch" else phone
                self.groups_table.setItem(row, 6, QTableWidgetItem(phone_label))
            st_text, st_color = _STATUS_LABELS.get(st, (st, "#374151"))
            st_item = QTableWidgetItem(st_text)
            st_item.setForeground(QColor(st_color))
            self.groups_table.setItem(row, 7, st_item)
            self.groups_table.setItem(row, 8, QTableWidgetItem(note))
            if st in ("updated", "partial_updated"):
                chk = self.groups_table.item(row, 0)
                if chk:
                    chk.setCheckState(Qt.CheckState.Unchecked)
            if st == "running":
                self.groups_table.scrollToItem(st_item)

        if mismatch_entries and self._plan is not None:
            existing_ids = {s.apartment_id for s in self._plan.skipped_items}
            added = False
            for m in mismatch_entries:
                aid = str(m.get("apartment_id") or "")
                if not aid or aid in existing_ids:
                    continue
                existing_ids.add(aid)
                self._plan.skipped_items.insert(
                    0,
                    PhoneSkippedEntry(
                        apartment_id=aid,
                        public_number=m.get("public_number"),
                        source_code=str(m.get("source_code") or ""),
                        district=str(m.get("district") or ""),
                        title=str(m.get("title") or ""),
                        old_phone=str(m.get("old_phone") or ""),
                        match_reason=str(m.get("match_reason") or ""),
                        skip_reason=str(m.get("skip_reason") or ""),
                        category="address_mismatch",
                        suggested_phone=str(m.get("suggested_phone") or ""),
                        tp_address=str(m.get("tp_address") or ""),
                    ),
                )
                added = True
            if added:
                self._render_skipped_table()

    def _on_progress_updated(self, summary: Dict[str, Any]) -> None:
        self.progress.setValue(int(summary.get("processed_groups") or 0))
        addr_cnt = int(summary.get("updated_addresses") or 0)
        addr_part = f" · ĐC: {addr_cnt}" if addr_cnt > 0 else ""
        self.kpi_updated.setText(
            f"Đã cập nhật: {summary.get('updated_groups', 0)} mã ({summary.get('updated_apartments', 0)} căn{addr_part})"
        )
        miss = int(summary.get("not_found_groups") or 0) + int(summary.get("no_phone_groups") or 0)
        mm_g = int(summary.get("mismatch_groups") or 0)
        mm_a = int(summary.get("mismatch_apartments") or 0)
        if mm_a > 0:
            self.kpi_not_found.setText(f"Không thấy: {miss} · Lệch ĐC: {mm_g} mã ({mm_a} căn)")
        else:
            self.kpi_not_found.setText(f"Không thấy / Lệch ĐC: {miss}")

    def _restore_buttons(self) -> None:
        self.btn_scan.setEnabled(True)
        self.btn_run.setEnabled(bool(self._plan and self._plan.ready_groups))
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("⏸ Tạm dừng")
        self.btn_stop.setEnabled(False)
        self._paused = False

    def _on_finished(self, summary: Dict[str, Any]) -> None:
        self._restore_buttons()
        self._on_progress_updated(summary)
        self._reload_history_table()
        self.phones_updated.emit(summary)

        prefix = "[CHẠY THỬ] " if summary.get("dry_run") else ""
        tail = " (đã dừng theo yêu cầu)" if summary.get("stopped") else ""
        QMessageBox.information(
            self,
            f"{prefix}Hoàn tất cập nhật SĐT",
            f"• Đã xử lý: {summary.get('processed_groups', 0)} / {summary.get('total_groups', 0)} mã nguồn{tail}\n"
            f"• Thành công: {summary.get('updated_groups', 0)} mã ({summary.get('updated_apartments', 0)} căn hộ)\n"
            f"• Đã cập nhật Địa chỉ chính xác: {summary.get('updated_addresses', 0)} căn hộ\n"
            f"• Lệch địa chỉ (đã chặn & lưu ghi chú): {summary.get('mismatch_groups', 0)} mã ({summary.get('mismatch_apartments', 0)} căn)\n"
            f"• Không tìm thấy trên TP Source: {summary.get('not_found_groups', 0)} mã\n"
            f"• App không có SĐT / vẫn là mẫu cũ: {summary.get('no_phone_groups', 0)} mã\n"
            f"• Lỗi thao tác: {summary.get('error_groups', 0)} mã\n\n"
            f"Bạn có thể xem danh sách lệch địa chỉ ở tab 'Ghi chú bỏ qua & Lệch địa chỉ', xuất CSV hoặc hoàn tác trong tab 'Kiểm soát Web & Push -> Lịch sử SĐT'.",
        )

    def _on_fatal_error(self, err_msg: str) -> None:
        self._restore_buttons()
        QMessageBox.critical(self, "Lỗi cập nhật SĐT", err_msg)

    def _reload_history_table(self) -> None:
        """Tải toàn bộ lịch sử kiểm tra SĐT (không thấy nhà, lệch ĐC, thiếu SĐT, lỗi, bỏ qua, đã sửa)
        cùng các tin quét Sync bị lỗi / thiếu địa chỉ / không đăng được từ SQLite."""
        rows: List[Dict[str, Any]] = []
        try:
            bf_notes = self.db.list_phone_backfill_notes(limit=3000)
            for it in bf_notes:
                st = str(it.get("status") or "skipped")
                lbl, _ = _STATUS_LABELS.get(st, (st, "#374151"))
                rows.append(
                    {
                        "status": st,
                        "status_label": lbl,
                        "apartment_id": str(it.get("apartment_id") or ""),
                        "public_number": it.get("public_number"),
                        "source_code": str(it.get("source_code") or ""),
                        "district": str(it.get("district") or ""),
                        "title": str(it.get("title") or ""),
                        "old_phone": str(it.get("old_phone") or ""),
                        "new_phone": str(it.get("new_phone") or ""),
                        "reason": str(it.get("reason") or ""),
                        "updated_at": str(it.get("updated_at") or ""),
                        "updated_at_vn": format_iso_vn(str(it.get("updated_at") or "")),
                    }
                )
        except Exception:
            pass

        # Bổ sung thêm các tin quét Sync bị lỗi / không đăng được / thiếu địa chỉ từ `scanned_items`
        try:
            scanned = self.db.list_scanned(limit=1000)
            for sc in scanned:
                sc_status = str(sc.get("status") or "").strip().lower()
                err_msg = str(sc.get("error_message") or "").strip()
                addr_val = str(sc.get("address") or sc.get("title") or "").strip()
                is_failed = sc_status in ("error", "failed", "skipped", "missing_address") or bool(err_msg)
                is_missing_addr = not addr_val or len(addr_val) < 4
                if not (is_failed or is_missing_addr):
                    continue
                reason_parts = []
                if err_msg:
                    reason_parts.append(err_msg)
                if is_missing_addr:
                    reason_parts.append("Thiếu địa chỉ")
                if not reason_parts:
                    reason_parts.append(f"Trạng thái Sync: {sc_status}")
                lbl, _ = _STATUS_LABELS["sync_failed"]
                rows.append(
                    {
                        "status": "sync_failed",
                        "status_label": lbl,
                        "apartment_id": str(sc.get("dedupe_key") or ""),
                        "public_number": None,
                        "source_code": str(sc.get("source_code") or ""),
                        "district": str(sc.get("district") or ""),
                        "title": addr_val or "(Thiếu địa chỉ)",
                        "old_phone": str(sc.get("phone") or ""),
                        "new_phone": "",
                        "reason": " · ".join(reason_parts),
                        "updated_at": str(sc.get("updated_at") or ""),
                        "updated_at_vn": format_iso_vn(str(sc.get("updated_at") or "")),
                    }
                )
        except Exception:
            pass

        rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        self._history_all_rows = rows
        self._render_history_table()

    def _render_history_table(self) -> None:
        if not hasattr(self, "history_table"):
            return
        st_filter = str(self.hist_status_combo.currentData() or "needs_review")
        q = self.hist_search_input.text().strip().lower()

        counts: Dict[str, int] = {}
        for r in self._history_all_rows:
            s = r["status"]
            counts[s] = counts.get(s, 0) + 1

        needs_review_set = {"not_found", "address_mismatch", "no_phone", "skipped", "error", "sync_failed"}
        needs_review_total = sum(counts.get(k, 0) for k in needs_review_set)

        visible: List[Dict[str, Any]] = []
        for r in self._history_all_rows:
            st = r["status"]
            if st_filter == "needs_review":
                if st not in needs_review_set:
                    continue
            elif st_filter != "all" and st != st_filter:
                continue

            if q:
                pub = r.get("public_number")
                hr = f"hr-{int(pub):06d}" if pub else ""
                hay = " ".join(
                    [
                        r.get("status_label", ""),
                        r.get("source_code", ""),
                        hr,
                        r.get("apartment_id", ""),
                        r.get("district", ""),
                        r.get("title", ""),
                        r.get("old_phone", ""),
                        r.get("new_phone", ""),
                        r.get("reason", ""),
                    ]
                ).lower()
                if q not in hay:
                    continue
            visible.append(r)

        self._history_visible_rows = visible
        self.history_table.setRowCount(len(visible))
        for idx, it in enumerate(visible):
            st = it["status"]
            st_lbl, st_color = _STATUS_LABELS.get(st, (st, "#374151"))
            st_item = QTableWidgetItem(st_lbl)
            st_item.setForeground(QColor(st_color))
            self.history_table.setItem(idx, 0, st_item)

            pub = it.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else (it.get("apartment_id") or "—")[:16]
            self.history_table.setItem(idx, 1, QTableWidgetItem(it.get("source_code") or "(Trống)"))
            self.history_table.setItem(idx, 2, QTableWidgetItem(hr))
            self.history_table.setItem(idx, 3, QTableWidgetItem(it.get("district") or ""))
            self.history_table.setItem(idx, 4, QTableWidgetItem(it.get("title") or ""))
            self.history_table.setItem(idx, 5, QTableWidgetItem(it.get("old_phone") or "(Trống)"))
            self.history_table.setItem(idx, 6, QTableWidgetItem(it.get("new_phone") or "—"))
            self.history_table.setItem(idx, 7, QTableWidgetItem(it.get("reason") or ""))
            self.history_table.setItem(idx, 8, QTableWidgetItem(it.get("updated_at_vn") or ""))

        self.sub_tabs.setTabText(2, f"🗂  Lịch sử kiểm tra & Ngoại lệ ({needs_review_total})")
        self.hist_summary_lbl.setText(
            f"Đang hiện {len(visible)} dòng  ·  Không thấy nhà: {counts.get('not_found', 0)}  ·  "
            f"Lệch địa chỉ: {counts.get('address_mismatch', 0)}  ·  Chưa có SĐT: {counts.get('no_phone', 0)}  ·  "
            f"Bỏ qua: {counts.get('skipped', 0)}  ·  Lỗi: {counts.get('error', 0)}  ·  "
            f"Sync lỗi/thiếu ĐC: {counts.get('sync_failed', 0)}  ·  Đã cập nhật: {counts.get('updated', 0)}  "
            f"(Double-click dòng để copy nhanh Mã nguồn)"
        )

    def _on_history_row_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._history_visible_rows):
            code = str(self._history_visible_rows[row].get("source_code") or "").strip()
            if code:
                QApplication.clipboard().setText(code)
                self.status_signal.emit(f"Đã copy mã nguồn '{code}' vào clipboard để kiểm tra tay.")

    def _copy_history_rows(self) -> None:
        if not self._history_visible_rows:
            QMessageBox.information(self, "Trống", "Không có dòng lịch sử nào trong bộ lọc hiện tại.")
            return
        lines: List[str] = []
        for it in self._history_visible_rows:
            pub = it.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else str(it.get("apartment_id") or "")
            lines.append(
                " | ".join(
                    [
                        it.get("status_label", ""),
                        it.get("source_code") or "(Trống)",
                        hr,
                        it.get("district", ""),
                        it.get("title", ""),
                        it.get("old_phone") or "(Trống)",
                        it.get("new_phone") or "",
                        it.get("reason", ""),
                    ]
                )
            )
        QApplication.clipboard().setText("\n".join(lines))
        self.status_signal.emit(f"Đã copy {len(lines)} dòng lịch sử kiểm tra vào clipboard.")

    def _export_history_csv(self) -> None:
        if not self._history_visible_rows:
            QMessageBox.information(self, "Trống", "Không có dữ liệu lịch sử đang lọc để xuất CSV.")
            return
        default_name = f"lich_su_kiem_tra_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Xuất bảng Lịch sử kiểm tra & Ngoại lệ (.csv)",
            default_name,
            "CSV Files (*.csv)",
        )
        if not out_path:
            return
        cnt = export_phone_backfill_history_csv(Path(out_path), self._history_visible_rows)
        QMessageBox.information(
            self,
            "Xuất lịch sử thành công",
            f"Đã xuất {cnt} dòng lịch sử đang lọc ra:\n{out_path}",
        )

    def _copy_skipped_notes(self) -> None:
        rows: List[str] = []
        for r in range(self.skipped_table.rowCount()):
            vals = [
                (self.skipped_table.item(r, c).text() if self.skipped_table.item(r, c) else "")
                for c in range(self.skipped_table.columnCount())
            ]
            rows.append(" | ".join(vals))
        if not rows:
            QMessageBox.information(self, "Trống", "Không có mục ghi chú bỏ qua nào.")
            return
        QApplication.clipboard().setText("\n".join(rows))
        self.status_signal.emit(f"Đã copy {len(rows)} dòng ghi chú bỏ qua vào clipboard.")

    def export_csv(self) -> None:
        if not self._plan:
            return
        default_name = f"cap_nhat_sdt_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Xuất báo cáo cập nhật SĐT & ghi chú bỏ qua (.csv)",
            default_name,
            "CSV Files (*.csv)",
        )
        if not out_path:
            return
        cnt = export_phone_backfill_report_csv(
            Path(out_path),
            self._plan.ready_groups,
            self._plan.skipped_items,
        )
        QMessageBox.information(
            self,
            "Xuất báo cáo thành công",
            f"Đã xuất {cnt} dòng (gồm cả mã đã chạy và mã nhân sự không có số bị bỏ qua) ra:\n{out_path}",
        )
