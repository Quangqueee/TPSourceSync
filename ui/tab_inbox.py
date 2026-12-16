from __future__ import annotations

import re
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QDate, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.firebase_client import FirebaseRestClient, format_bytes
from core.parser import HANOI_DISTRICTS, matches_slash_search, normalize_phone_list


class _AsyncTask(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.succeeded.emit(self._fn())
        except Exception as exc:
            self.failed.emit(str(exc))


def _extract_iso_date(item: Dict[str, Any]) -> str:
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(item.get("sourcePostedAt") or ""))
    if m:
        return f"{m.group(3)}-{m.group(2).zfill(2)}-{m.group(1).zfill(2)}"
    created = str(item.get("createdAt") or "")
    return created[:10] if len(created) >= 10 else ""


class _DraftDetailDialog(QDialog):
    def __init__(
        self,
        item: Dict[str, Any],
        cfg: AppConfig,
        db: Optional[LocalDatabase] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.db = db
        self.item = item
        self._push_tasks: List[_AsyncTask] = []
        apt = item.get("apartment") or {}
        self.setWindowTitle(f"Chi tiết nháp — {apt.get('sourceCode') or item.get('id')}")
        self.resize(880, 600)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        head = QLabel(
            f"<b>Hiển thị:</b> {apt.get('title') or '—'}<br>"
            f"<b>Chính xác:</b> {apt.get('address') or '—'}<br>"
            f"<b>Thông số:</b> {apt.get('district') or '—'} · {apt.get('roomType') or '—'} · "
            f"{apt.get('area') or 0} m² · <b>{apt.get('price') or 0} tr/tháng</b> · "
            f"HH: {apt.get('commission') or '—'} · SĐT: {apt.get('landlordPhoneNumber') or '—'}<br>"
            f"<b>Điều kiện thuê:</b> Cọc: {apt.get('deposit') or '—'} | "
            f"HĐ tối thiểu: {apt.get('minimumLease') or '—'} | "
            f"Xác minh trống: {apt.get('availabilityCheckedAt') or '—'}<br>"
            f"<b>Ảnh:</b> {len(apt.get('imageUrls') or [])} ảnh ({format_bytes(item.get('uploadedBytes') or 0)}) · "
            f"<b>Đợt chạy:</b> {item.get('syncBatchId') or '—'} · "
            f"<b>App đăng:</b> {item.get('sourcePostedAt') or '—'}"
        )
        head.setWordWrap(True)
        head.setStyleSheet(
            "background:#ffffff; border:1px solid #e5e7eb; border-radius:8px; padding:10px; line-height:1.45;"
        )
        lay.addWidget(head)

        dups = item.get("duplicateWarnings") or []
        if dups:
            dup_box = QFrame()
            dup_box.setStyleSheet(
                "QFrame { background:#fff7ed; border:1px solid #fdba74; border-radius:8px; }"
                "QLabel { border:none; background:transparent; color:#9a3412; font-size:12px; }"
            )
            dl = QVBoxLayout(dup_box)
            dl.setContentsMargins(10, 8, 10, 8)
            dl.setSpacing(6)
            hdr_lbl = QLabel(f"<b>⚠ Cảnh báo nghi trùng với {len(dups)} căn đang có trên web:</b>")
            dl.addWidget(hdr_lbl)

            for d in dups:
                apt_id = str(d.get("id") or "").strip()
                src_code = str(d.get("sourceCode") or "").strip()
                hr_code = (
                    f"HR-{int(d['publicNumber']):06d}"
                    if d.get("publicNumber")
                    else ""
                )
                code_display = (
                    f"<b>{src_code}</b> ({hr_code})"
                    if (src_code and hr_code)
                    else f"<b>{src_code or hr_code or apt_id}</b>"
                )
                conf_txt = "TRÙNG CAO" if d.get("confidence") == "high" else "NGHI TRÙNG"
                row = QHBoxLayout()
                row.setSpacing(6)
                info = QLabel(
                    f"• [{conf_txt}] {code_display} — "
                    f"{d.get('title', '')} ({d.get('price', 0)}tr · {d.get('area', 0)}m²)"
                    + (f" · {d.get('reason', '')}" if d.get("reason") else "")
                )
                info.setWordWrap(True)
                row.addWidget(info, 1)

                if apt_id and not apt_id.startswith("tp_"):
                    btn_view = QPushButton("🌐 Xem web")
                    btn_view.setStyleSheet("padding: 3px 8px; font-size: 11px;")
                    btn_view.clicked.connect(
                        lambda _=False, aid=apt_id: webbrowser.open(cfg.apartment_public_url(aid))
                    )
                    row.addWidget(btn_view)

                    btn_edit = QPushButton("✏ Sửa")
                    btn_edit.setStyleSheet(
                        "padding: 3px 8px; font-size: 11px; background:#1c1917; color:#ffffff; border-radius:5px;"
                    )
                    btn_edit.clicked.connect(
                        lambda _=False, aid=apt_id: webbrowser.open(cfg.apartment_edit_url(aid))
                    )
                    row.addWidget(btn_edit)

                    old_p = normalize_phone_list(str(d.get("landlordPhoneNumber") or ""))
                    new_p = normalize_phone_list(str(apt.get("landlordPhoneNumber") or ""))
                    if new_p and old_p != new_p:
                        btn_ph = QPushButton("📞 Cập nhật SĐT")
                        btn_ph.setToolTip(f"Web: {old_p or '(Trống)'} → Mới: {new_p}")
                        btn_ph.setStyleSheet(
                            "padding: 3px 8px; font-size: 11px; background:#eff6ff; color:#1d4ed8; "
                            "border:1px solid #93c5fd; border-radius:5px; font-weight:600;"
                        )
                        btn_ph.clicked.connect(
                            lambda _=False, dm=d, op=old_p, np=new_p, bp=btn_ph: self._quick_sync_phone(dm, op, np, bp)
                        )
                        row.addWidget(btn_ph)

                    btn_push = QPushButton("🚀 Push lên đầu")
                    btn_push.setStyleSheet(
                        "padding: 3px 8px; font-size: 11px; background:#fdf8e8; color:#8a6a12; "
                        "border:1px solid #cda533; border-radius:5px; font-weight:600;"
                    )
                    btn_push.clicked.connect(
                        lambda _=False, dm=d, bp=btn_push: self._quick_push_dup(dm, bp)
                    )
                    row.addWidget(btn_push)

                    row_btns = [btn_view, btn_edit, btn_push]
                    btn_del = QPushButton("🗑 Xóa căn cũ")
                    btn_del.setToolTip("Xóa vĩnh viễn căn hộ cũ này (kèm ảnh Storage & landlordContacts)")
                    btn_del.setStyleSheet(
                        "padding: 3px 8px; font-size: 11px; background:#fff1f2; color:#be123c; "
                        "border:1px solid #fda4af; border-radius:5px; font-weight:600;"
                    )
                    btn_del.clicked.connect(
                        lambda _=False, dm=d, bd=btn_del, rbs=row_btns: self._quick_delete_dup(dm, bd, rbs)
                    )
                    row.addWidget(btn_del)
                dl.addLayout(row)
            lay.addWidget(dup_box)

        cols = QHBoxLayout()
        c_left = QVBoxLayout()
        c_left.addWidget(QLabel("<b>Mô tả thô gửi vào form (đã ẩn địa chỉ & SĐT):</b>"))
        t_clean = QPlainTextEdit(str(apt.get("details") or ""))
        t_clean.setReadOnly(True)
        c_left.addWidget(t_clean)

        c_right = QVBoxLayout()
        c_right.addWidget(QLabel("<b>Tin gốc copy nguyên văn từ TP Source:</b>"))
        t_raw = QPlainTextEdit(str(item.get("rawText") or ""))
        t_raw.setReadOnly(True)
        c_right.addWidget(t_raw)

        cols.addLayout(c_left, 1)
        cols.addLayout(c_right, 1)
        lay.addLayout(cols, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        if item.get("reviewStatus") == "pending":
            btn_open = QPushButton("🌐  Mở form duyệt đăng trên web")
            btn_open.setObjectName("PrimaryBtn")
            btn_open.clicked.connect(
                lambda: webbrowser.open(cfg.draft_review_url(str(item.get("id") or "")))
            )
            foot.addWidget(btn_open)
        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        lay.addLayout(foot)

    def _quick_push_dup(self, dup: Dict[str, Any], btn: QPushButton) -> None:
        apt_id = str(dup.get("id") or "").strip()
        if not apt_id:
            return
        btn.setEnabled(False)
        btn.setText("Đang push...")
        apt = self.item.get("apartment") or {}

        def _work() -> str:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                fb.push_apartment_to_top(
                    apt_id,
                    web_base_url=self.cfg.web_base_url,
                    revalidate_secret=self.cfg.revalidate_secret,
                )
            finally:
                fb.close()
            if self.db is not None:
                self.db.record_push(
                    apartment_id=apt_id,
                    public_number=dup.get("publicNumber"),
                    source_code=str(dup.get("sourceCode") or apt.get("sourceCode") or ""),
                    room_name=str(apt.get("roomName") or ""),
                    title=str(dup.get("title") or ""),
                    source_posted_at=str(self.item.get("sourcePostedAt") or ""),
                    web_date_before=str(dup.get("webFreshnessStr") or ""),
                    reason="Push nhanh từ cảnh báo trùng trong Hộp thư nháp",
                    trigger_mode="manual",
                    batch_id=str(self.item.get("syncBatchId") or ""),
                )
            return str(dup.get("sourceCode") or apt_id)

        task = _AsyncTask(_work, self)

        def _ok(label: Any) -> None:
            btn.setText("✓ Đã push")
            btn.setStyleSheet(
                "padding: 3px 8px; font-size: 11px; background:#ecfdf5; color:#047857; "
                "border:1px solid #6ee7b7; border-radius:5px; font-weight:600;"
            )
            QMessageBox.information(
                self,
                "Đã push lên đầu",
                f"Đã đẩy căn {label} lên đầu website, chuyển sang Còn trống (làm mới hạn 30 ngày).",
            )

        def _err(msg: str) -> None:
            btn.setEnabled(True)
            btn.setText("🚀 Push lên đầu")
            QMessageBox.critical(self, "Lỗi Push", f"Không thể push căn lên đầu:\n{msg}")

        task.succeeded.connect(_ok)
        task.failed.connect(_err)
        self._push_tasks.append(task)
        task.start()

    def _quick_sync_phone(
        self, dup: Dict[str, Any], old_phone: str, new_phone: str, btn: QPushButton
    ) -> None:
        apt_id = str(dup.get("id") or "").strip()
        if not apt_id or not new_phone:
            return
        btn.setEnabled(False)
        btn.setText("Đang lưu...")

        def _work() -> str:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                fb.update_apartment_phone(
                    apt_id,
                    new_phone,
                    web_base_url=self.cfg.web_base_url,
                    revalidate_secret=self.cfg.revalidate_secret,
                )
            finally:
                fb.close()
            if self.db is not None:
                self.db.record_phone_change(
                    apartment_id=apt_id,
                    public_number=dup.get("publicNumber"),
                    source_code=str(dup.get("sourceCode") or ""),
                    title=str(dup.get("title") or ""),
                    old_phone=old_phone,
                    new_phone=new_phone,
                    mode="manual_sync",
                    batch_id=str(self.item.get("syncBatchId") or ""),
                )
            return str(dup.get("sourceCode") or apt_id)

        task = _AsyncTask(_work, self)

        def _ok(label: Any) -> None:
            btn.setText("✓ Đã sửa SĐT")
            btn.setStyleSheet(
                "padding: 3px 8px; font-size: 11px; background:#ecfdf5; color:#047857; "
                "border:1px solid #6ee7b7; border-radius:5px; font-weight:600;"
            )
            QMessageBox.information(
                self,
                "Đã cập nhật SĐT",
                f"Đã cập nhật SĐT hiển thị căn {label} → {new_phone}\n(Đã lưu backup số cũ để hoàn tác ở tab Kiểm soát Web → Lịch sử SĐT).",
            )

        def _err(msg: str) -> None:
            btn.setEnabled(True)
            btn.setText("📞 Cập nhật SĐT")
            QMessageBox.critical(self, "Lỗi cập nhật SĐT", msg)

        task.succeeded.connect(_ok)
        task.failed.connect(_err)
        self._push_tasks.append(task)
        task.start()

    def _quick_delete_dup(
        self, dup: Dict[str, Any], btn: QPushButton, sibling_btns: List[QPushButton]
    ) -> None:
        apt_id = str(dup.get("id") or "").strip()
        if not apt_id:
            return
        src_code = str(dup.get("sourceCode") or "").strip()
        hr_code = f"HR-{int(dup['publicNumber']):06d}" if dup.get("publicNumber") else ""
        label = f"{src_code} ({hr_code})" if (src_code and hr_code) else (src_code or hr_code or apt_id)
        reply = QMessageBox.question(
            self,
            "Xóa vĩnh viễn căn hộ cũ?",
            f"Bạn có chắc muốn XÓA VĨNH VIỄN căn hộ cũ trên web:\n\n"
            f"• Mã: {label}\n"
            f"• Tiêu đề: {dup.get('title', '')}\n"
            f"• Giá / DT: {dup.get('price', 0)} tr · {dup.get('area', 0)} m²\n\n"
            f"Sẽ xóa sạch apartments/{apt_id}, toàn bộ ảnh trên Storage và landlordContacts.\n"
            f"Bản nháp mới vẫn giữ nguyên. Không thể hoàn tác!",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        btn.setEnabled(False)
        btn.setText("Đang xóa...")

        def _work() -> Dict[str, Any]:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                res = fb.delete_live_apartment_full(
                    apt_id,
                    web_base_url=self.cfg.web_base_url,
                    revalidate_secret=self.cfg.revalidate_secret,
                )
            finally:
                fb.close()
            if self.db is not None:
                self.db.remove_live_cache(apt_id)
            return res

        task = _AsyncTask(_work, self)

        def _ok(res: Any) -> None:
            for sb in sibling_btns:
                sb.setEnabled(False)
                sb.setVisible(False)
            btn.setText("✓ Đã xóa căn cũ")
            btn.setStyleSheet(
                "padding: 3px 8px; font-size: 11px; background:#ecfdf5; color:#047857; "
                "border:1px solid #6ee7b7; border-radius:5px; font-weight:600;"
            )
            imgs = int((res or {}).get("deletedImages") or 0)
            QMessageBox.information(
                self,
                "Đã xóa căn cũ",
                f"Đã xóa vĩnh viễn {label} khỏi website"
                + (f" và dọn {imgs} ảnh Storage." if imgs > 0 else "."),
            )

        def _err(msg: str) -> None:
            btn.setEnabled(True)
            btn.setText("🗑 Xóa căn cũ")
            QMessageBox.critical(self, "Lỗi xóa căn cũ", f"Không thể xóa căn hộ:\n{msg}")

        task.succeeded.connect(_ok)
        task.failed.connect(_err)
        self._push_tasks.append(task)
        task.start()


class InboxTab(QWidget):
    status_signal = pyqtSignal(str)
    data_mutated = pyqtSignal()

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self._items: List[Dict[str, Any]] = []
        self._filtered: List[Dict[str, Any]] = []
        self._task: Optional[_AsyncTask] = None
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 8)
        lay.setSpacing(10)

        # Toolbar card
        top = QFrame()
        top.setProperty("class", "Card")
        tl = QVBoxLayout(top)
        tl.setContentsMargins(12, 10, 12, 10)
        tl.setSpacing(8)

        r1 = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Tìm theo mã nguồn, địa chỉ, phòng, SĐT, mã đợt...")
        self.search_edit.textChanged.connect(self._apply_filters)
        r1.addWidget(self.search_edit, 2)

        self.status_combo = QComboBox()
        self.status_combo.addItem("Chờ duyệt", "pending")
        self.status_combo.addItem("🔔 Gợi ý Push (trùng ảnh)", "push_suggestions")
        self.status_combo.addItem("Đã đăng / Đã xử lý", "published")
        self.status_combo.addItem("Đã bỏ qua", "dismissed")
        self.status_combo.addItem("Tất cả trạng thái", "all")
        self.status_combo.currentIndexChanged.connect(self._apply_filters)
        r1.addWidget(self.status_combo)

        self.dist_combo = QComboBox()
        self.dist_combo.addItem("Tất cả quận", "all")
        for d in HANOI_DISTRICTS:
            self.dist_combo.addItem(d, d)
        self.dist_combo.currentIndexChanged.connect(self._apply_filters)
        r1.addWidget(self.dist_combo)

        self.batch_combo = QComboBox()
        self.batch_combo.addItem("Tất cả đợt chạy", "all")
        self.batch_combo.setMinimumWidth(190)
        self.batch_combo.currentIndexChanged.connect(self._apply_filters)
        r1.addWidget(self.batch_combo)

        self.refresh_btn = QPushButton("🔄  Tải từ Firebase")
        self.refresh_btn.clicked.connect(self.reload_from_firebase)
        r1.addWidget(self.refresh_btn)
        tl.addLayout(r1)

        r2 = QHBoxLayout()
        self.use_date_cb = QCheckBox("Lọc ngày:")
        self.use_date_cb.toggled.connect(self._apply_filters)
        self.d_from = QDateEdit(QDate.currentDate().addDays(-7))
        self.d_from.setCalendarPopup(True)
        self.d_from.setDisplayFormat("dd/MM/yyyy")
        self.d_from.dateChanged.connect(self._apply_filters)
        self.d_to = QDateEdit(QDate.currentDate())
        self.d_to.setCalendarPopup(True)
        self.d_to.setDisplayFormat("dd/MM/yyyy")
        self.d_to.dateChanged.connect(self._apply_filters)
        self.only_dup_cb = QCheckBox("Chỉ hiện nghi trùng")
        self.only_dup_cb.toggled.connect(self._apply_filters)
        r2.addWidget(self.use_date_cb)
        r2.addWidget(self.d_from)
        r2.addWidget(QLabel("→"))
        r2.addWidget(self.d_to)
        r2.addWidget(self.only_dup_cb)
        r2.addStretch()

        self.summary_lbl = QLabel("Chưa tải dữ liệu.")
        self.summary_lbl.setProperty("class", "Muted")
        r2.addWidget(self.summary_lbl)
        tl.addLayout(r2)
        lay.addWidget(top)

        # Action row
        act = QHBoxLayout()
        self.btn_sel_all = QPushButton("☑ Chọn tất cả")
        self.btn_sel_all.clicked.connect(self._toggle_select_all)
        self.btn_preview = QPushButton("👁 Xem chi tiết")
        self.btn_preview.clicked.connect(self._open_selected_preview)
        self.btn_open_web = QPushButton("🌐 Mở form duyệt web")
        self.btn_open_web.clicked.connect(self._open_selected_on_web)
        self.btn_del_sel = QPushButton("🗑 Xóa đã chọn (DB + Ảnh)")
        self.btn_del_sel.setObjectName("DangerOutlineBtn")
        self.btn_del_sel.clicked.connect(self._delete_selected)
        self.btn_del_batch = QPushButton("↩ Xóa trọn đợt đang lọc")
        self.btn_del_batch.setObjectName("WarnOutlineBtn")
        self.btn_del_batch.clicked.connect(self._delete_current_batch)
        self.btn_del_dismissed = QPushButton("🧹 Xóa tất cả đã bỏ qua")
        self.btn_del_dismissed.clicked.connect(self._delete_all_dismissed)
        self.btn_del_live = QPushButton("🔥 Xóa CẢ căn đã lỡ đăng nhầm")
        self.btn_del_live.setObjectName("DangerBtn")
        self.btn_del_live.clicked.connect(self._purge_selected_live_apartments)

        for b in (
            self.btn_sel_all,
            self.btn_preview,
            self.btn_open_web,
            self.btn_del_sel,
            self.btn_del_batch,
            self.btn_del_dismissed,
        ):
            act.addWidget(b)
        act.addStretch()
        act.addWidget(self.btn_del_live)
        lay.addLayout(act)

        # Table
        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels(
            [
                "✓",
                "Mã nguồn",
                "Phòng",
                "Địa chỉ hiển thị",
                "Quận",
                "Giá (tr)",
                "DT (m²)",
                "Ảnh",
                "Dung lượng",
                "SĐT hiển thị",
                "Trùng web",
                "Trạng thái / Đợt",
            ]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(self._open_selected_preview)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 34)
        self.table.setColumnWidth(1, 86)
        self.table.setColumnWidth(2, 74)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(4, 102)
        self.table.setColumnWidth(5, 66)
        self.table.setColumnWidth(6, 62)
        self.table.setColumnWidth(7, 56)
        self.table.setColumnWidth(8, 82)
        self.table.setColumnWidth(9, 118)
        self.table.setColumnWidth(10, 112)
        self.table.setColumnWidth(11, 170)

        lay.addWidget(self.table, 1)

    def _run_task(self, label: str, fn: Callable[[], Any], on_ok: Callable[[Any], None]) -> None:
        if self._task and self._task.isRunning():
            return
        self.refresh_btn.setEnabled(False)
        self.status_signal.emit(label)
        self._task = _AsyncTask(fn, self)

        def done(res: Any) -> None:
            self.refresh_btn.setEnabled(True)
            self.status_signal.emit("Sẵn sàng")
            on_ok(res)

        def err(msg: str) -> None:
            self.refresh_btn.setEnabled(True)
            self.status_signal.emit("Lỗi")
            QMessageBox.critical(self, "Lỗi Firebase", msg)

        self._task.succeeded.connect(done)
        self._task.failed.connect(err)
        self._task.start()

    def _make_fb(self) -> FirebaseRestClient:
        if not self.cfg.service_account_path or not Path(self.cfg.service_account_path).is_file():
            raise RuntimeError("Chưa cấu hình file serviceAccountKey.json ở tab Cài đặt.")
        return FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)

    def _apply_loaded_items(self, rows: List[Dict[str, Any]]) -> None:
        self._items = rows
        # Cập nhật dropdown đợt chạy
        prev_batch = self.batch_combo.currentData()
        batch_counts: Dict[str, int] = {}
        for it in rows:
            bid = str(it.get("syncBatchId") or "")
            if bid:
                batch_counts[bid] = batch_counts.get(bid, 0) + 1
        self.batch_combo.blockSignals(True)
        self.batch_combo.clear()
        self.batch_combo.addItem(f"Tất cả đợt chạy ({len(batch_counts)})", "all")
        for bid in sorted(batch_counts.keys(), reverse=True):
            self.batch_combo.addItem(f"{bid} ({batch_counts[bid]} căn)", bid)
        idx = self.batch_combo.findData(prev_batch)
        self.batch_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.batch_combo.blockSignals(False)
        self._apply_filters()

    def reload_from_local_cache(self) -> None:
        """Nạp Hộp thư nháp từ SQLite inbox_cache (0 Firestore reads!)."""
        rows = self.db.get_all_inbox_cache()
        self._apply_loaded_items(rows)
        self.status_signal.emit(f"Hộp thư nháp: {len(rows)} bản (cache local · 0 reads)")

    def reload_from_firebase(self, _checked: bool = False, *, force_full: bool = False) -> None:
        def fetch() -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
            fb = self._make_fb()
            try:
                if self.cfg.use_local_delta_cache:
                    return fb.sync_inbox_cache(
                        self.db,
                        force_full=force_full,
                        full_refresh_hours=self.cfg.cache_full_refresh_hours,
                        limit=2000,
                    )
                rows = fb.list_drafts(limit=2000)
                return rows, {"mode": "full", "fetched": len(rows), "reads": fb.read_count, "saved": 0}
            finally:
                fb.close()

        def on_ok(payload: tuple[List[Dict[str, Any]], Dict[str, Any]]) -> None:
            rows, meta = payload
            self._apply_loaded_items(rows)
            saved = int(meta.get("saved") or 0)
            note = f" · tiết kiệm ~{saved:,} reads" if saved > 0 else ""
            self.status_signal.emit(
                f"Đã nạp {len(rows)} bản nháp ({meta.get('mode', 'delta')}: {meta.get('reads', 0)} reads{note})"
            )

        self._run_task("Đang đồng bộ Hộp thư nháp (Delta Sync)...", fetch, on_ok)

    def _apply_filters(self) -> None:
        q = self.search_edit.text().strip().lower()
        st_filter = self.status_combo.currentData()
        dist_filter = self.dist_combo.currentData()
        batch_filter = self.batch_combo.currentData()
        only_dup = self.only_dup_cb.isChecked()
        use_date = self.use_date_cb.isChecked()
        f_from = self.d_from.date().toString("yyyy-MM-dd") if use_date else ""
        f_to = self.d_to.date().toString("yyyy-MM-dd") if use_date else ""

        filtered: List[Dict[str, Any]] = []
        for it in self._items:
            is_ps = it.get("entryType") == "push_suggestion"
            r_st = str(it.get("reviewStatus") or "pending")
            if st_filter == "push_suggestions":
                if not (r_st == "pending" and is_ps):
                    continue
            elif st_filter == "pending":
                if not (r_st == "pending" and not is_ps):
                    continue
            elif st_filter != "all" and r_st != st_filter:
                continue
            apt = it.get("apartment") or {}
            if dist_filter != "all" and str(apt.get("district") or "") != dist_filter:
                continue
            if batch_filter != "all" and str(it.get("syncBatchId") or "") != batch_filter:
                continue
            if only_dup and not (it.get("duplicateWarnings") or []):
                continue
            if use_date:
                d_str = _extract_iso_date(it)
                if not d_str or (f_from and d_str < f_from) or (f_to and d_str > f_to):
                    continue
            if q and not matches_slash_search(
                q,
                apt.get("sourceCode"),
                apt.get("roomName"),
                apt.get("title"),
                apt.get("address"),
                apt.get("district"),
                apt.get("landlordPhoneNumber"),
                it.get("syncBatchId"),
                it.get("sourcePostedAt"),
            ):
                continue
            filtered.append(it)

        self._filtered = filtered
        self._render_table()

        pend = sum(1 for i in self._items if i.get("reviewStatus") == "pending" and i.get("entryType") != "push_suggestion")
        ps_cnt = sum(1 for i in self._items if i.get("reviewStatus") == "pending" and i.get("entryType") == "push_suggestion")
        pub = sum(1 for i in self._items if i.get("reviewStatus") == "published")
        dis = sum(1 for i in self._items if i.get("reviewStatus") == "dismissed")
        total_bytes = sum(int(i.get("uploadedBytes") or 0) for i in self._items)
        self.summary_lbl.setText(
            f"Hiển thị {len(filtered)}/{len(self._items)} · "
            f"Chờ: {pend} · Gợi ý Push: {ps_cnt} · Đã đăng: {pub} · Bỏ qua: {dis} · "
            f"Tổng ảnh: {format_bytes(total_bytes)}"
        )

    def _render_table(self) -> None:
        self.table.setRowCount(len(self._filtered))
        status_vn = {
            "pending": "Chờ duyệt",
            "published": "Đã đăng",
            "dismissed": "Đã bỏ qua",
        }
        for row_idx, it in enumerate(self._filtered):
            apt = it.get("apartment") or {}
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(row_idx, 0, chk)

            self.table.setItem(row_idx, 1, QTableWidgetItem(str(apt.get("sourceCode") or "")))
            self.table.setItem(row_idx, 2, QTableWidgetItem(str(apt.get("roomName") or "")))
            title_item = QTableWidgetItem(str(apt.get("title") or ""))
            title_item.setToolTip(f"Chính xác: {apt.get('address') or ''}")
            self.table.setItem(row_idx, 3, title_item)
            self.table.setItem(row_idx, 4, QTableWidgetItem(str(apt.get("district") or "")))
            self.table.setItem(row_idx, 5, QTableWidgetItem(f"{apt.get('price') or 0}"))
            self.table.setItem(row_idx, 6, QTableWidgetItem(f"{apt.get('area') or 0}"))

            img_cnt = len(apt.get("imageUrls") or [])
            exp_cnt = int(it.get("expectedMediaCount") or 0)
            self.table.setItem(
                row_idx, 7, QTableWidgetItem(f"{img_cnt}/{exp_cnt}" if exp_cnt else str(img_cnt))
            )
            self.table.setItem(
                row_idx, 8, QTableWidgetItem(format_bytes(it.get("uploadedBytes") or 0))
            )
            self.table.setItem(
                row_idx, 9, QTableWidgetItem(str(apt.get("landlordPhoneNumber") or ""))
            )

            dups = it.get("duplicateWarnings") or []
            dup_str = ""
            if dups:
                top = dups[0]
                code = top.get("sourceCode") or (
                    f"HR-{int(top['publicNumber']):06d}" if top.get("publicNumber") else "Trùng"
                )
                dup_str = f"⚠ {code}"
            dup_item = QTableWidgetItem(dup_str)
            if dups:
                dup_item.setForeground(Qt.GlobalColor.darkRed)
                dup_item.setToolTip(str(dups[0].get("reason") or ""))
            self.table.setItem(row_idx, 10, dup_item)

            st_text = status_vn.get(str(it.get("reviewStatus") or "pending"), "Chờ duyệt")
            pub_num = it.get("publishedPublicNumber")
            if it.get("reviewStatus") == "published" and pub_num:
                st_text = f"Đã đăng (HR-{int(pub_num):06d})"
            bid = str(it.get("syncBatchId") or "")
            self.table.setItem(row_idx, 11, QTableWidgetItem(f"{st_text}" + (f" · {bid[-6:]}" if bid else "")))

    def _checked_items(self) -> List[Dict[str, Any]]:
        selected: List[Dict[str, Any]] = []
        for r in range(self.table.rowCount()):
            cell = self.table.item(r, 0)
            if cell and cell.checkState() == Qt.CheckState.Checked:
                selected.append(self._filtered[r])
        return selected

    def _active_item(self) -> Optional[Dict[str, Any]]:
        checked = self._checked_items()
        if checked:
            return checked[0]
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered):
            return self._filtered[row]
        return None

    def _toggle_select_all(self) -> None:
        if self.table.rowCount() == 0:
            return
        all_checked = all(
            self.table.item(r, 0).checkState() == Qt.CheckState.Checked
            for r in range(self.table.rowCount())
        )
        target = Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked
        for r in range(self.table.rowCount()):
            self.table.item(r, 0).setCheckState(target)

    def _open_selected_preview(self) -> None:
        it = self._active_item()
        if not it:
            return
        _DraftDetailDialog(it, self.cfg, self.db, self).exec()

    def _open_selected_on_web(self) -> None:
        it = self._active_item()
        if not it:
            QMessageBox.information(self, "Chưa chọn", "Hãy chọn 1 dòng để mở form duyệt trên web.")
            return
        webbrowser.open(self.cfg.draft_review_url(str(it.get("id") or "")))

    def _execute_purge(
        self,
        targets: List[Dict[str, Any]],
        *,
        delete_live: bool = False,
        allow_rescan: bool = True,
        batch_id_rollback: str = "",
    ) -> None:
        def job() -> Dict[str, int]:
            fb = self._make_fb()
            try:
                d_drafts = 0
                d_imgs = 0
                d_apts = 0
                keys: List[str] = []
                for it in targets:
                    res = fb.purge_draft(it, delete_published_apartment=delete_live)
                    d_drafts += 1
                    d_imgs += int(res.get("deletedImages") or 0)
                    if res.get("deletedApartmentId"):
                        d_apts += 1
                        self.db.remove_live_cache(str(res["deletedApartmentId"]))
                    if it.get("id"):
                        keys.append(str(it["id"]))
                if keys:
                    self.db.remove_inbox_cache(keys)
                if batch_id_rollback:
                    self.db.mark_batch_rolled_back(batch_id_rollback, allow_rescan=allow_rescan)
                elif keys:
                    self.db.remove_scanned(keys, keep_ignored=not allow_rescan)
                return {"drafts": d_drafts, "images": d_imgs, "apartments": d_apts}
            finally:
                fb.close()

        def on_ok(res: Dict[str, int]) -> None:
            QMessageBox.information(
                self,
                "Đã xóa sạch",
                f"• Bản nháp đã xóa: {res['drafts']}\n"
                f"• Ảnh đã xóa khỏi Firebase Storage: {res['images']}\n"
                + (f"• Căn hộ LIVE đã xóa khỏi database: {res['apartments']}\n" if res["apartments"] else "")
                + f"• Lịch sử quét local: {'đã xóa (cho phép quét lại)' if allow_rescan else 'đánh dấu bỏ qua vĩnh viễn'}",
            )
            self.data_mutated.emit()
            if self.cfg.use_local_delta_cache:
                self.reload_from_local_cache()
            else:
                self.reload_from_firebase()

        self._run_task(f"Đang xóa {len(targets)} bản nháp & ảnh Storage...", job, on_ok)

    def _ask_rescan_choice(self, title: str, text: str) -> Optional[bool]:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Icon.Warning)
        btn_rescan = box.addButton("Xóa & cho phép quét lại", QMessageBox.ButtonRole.AcceptRole)
        btn_ignore = box.addButton("Xóa & chặn quét lại", QMessageBox.ButtonRole.DestructiveRole)
        btn_cancel = box.addButton("Hủy", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_rescan:
            return True
        if clicked == btn_ignore:
            return False
        return None

    def _delete_selected(self) -> None:
        targets = self._checked_items()
        if not targets:
            QMessageBox.information(self, "Chưa chọn", "Tích chọn các bản nháp cần xóa ở cột đầu tiên.")
            return
        pub_cnt = sum(1 for t in targets if t.get("reviewStatus") == "published")
        note = (
            f"\n(Lưu ý: {pub_cnt} bản nháp 'Đã đăng' chỉ xóa dòng lịch sử nháp, KHÔNG xóa căn hộ đang hiển thị live.)"
            if pub_cnt
            else ""
        )
        choice = self._ask_rescan_choice(
            "Xóa bản nháp đã chọn",
            f"Xóa vĩnh viễn {len(targets)} bản nháp cùng ảnh nháp trên Firebase Storage?{note}",
        )
        if choice is None:
            return
        self._execute_purge(targets, delete_live=False, allow_rescan=choice)

    def _delete_current_batch(self) -> None:
        bid = str(self.batch_combo.currentData() or "all")
        if bid == "all":
            QMessageBox.information(
                self,
                "Chọn đợt chạy",
                "Hãy chọn 1 đợt chạy (batch_...) trong ô lọc phía trên trước khi bấm xóa trọn đợt.",
            )
            return
        targets = [i for i in self._items if str(i.get("syncBatchId") or "") == bid]
        if not targets:
            return
        choice = self._ask_rescan_choice(
            f"Rollback đợt {bid}",
            f"Xóa trọn {len(targets)} bản nháp & ảnh nháp thuộc đợt {bid}?\n"
            f"(Các căn đã đăng live sẽ được giữ nguyên ảnh & tin đăng.)",
        )
        if choice is None:
            return
        self._execute_purge(targets, delete_live=False, allow_rescan=choice, batch_id_rollback=bid)

    def _delete_all_dismissed(self) -> None:
        targets = [i for i in self._items if i.get("reviewStatus") == "dismissed"]
        if not targets:
            QMessageBox.information(self, "Trống", "Không có bản nháp nào ở trạng thái 'Đã bỏ qua'.")
            return
        choice = self._ask_rescan_choice(
            "Dọn mục Đã bỏ qua",
            f"Xóa vĩnh viễn {len(targets)} bản nháp 'Đã bỏ qua' và giải phóng toàn bộ ảnh trên Storage?",
        )
        if choice is None:
            return
        self._execute_purge(targets, delete_live=False, allow_rescan=choice)

    def _purge_selected_live_apartments(self) -> None:
        targets = [t for t in self._checked_items() if t.get("reviewStatus") == "published" and t.get("publishedApartmentId")]
        if not targets:
            QMessageBox.information(
                self,
                "Chưa chọn căn đã đăng",
                "Chuyển bộ lọc sang 'Đã đăng' (hoặc 'Tất cả') và tích chọn các căn đã lỡ đăng nhầm để xóa sạch khỏi database & Storage.",
            )
            return
        codes = ", ".join(
            f"HR-{int(t['publishedPublicNumber']):06d}" if t.get("publishedPublicNumber") else str(t.get("publishedApartmentId"))
            for t in targets[:8]
        )
        txt, ok = QInputDialog.getText(
            self,
            "XÁC NHẬN XÓA CĂN HỘ LIVE",
            f"CẢNH BÁO: Sẽ XÓA VĨNH VIỄN {len(targets)} căn hộ đang hiển thị trên website ({codes})\n"
            f"bao gồm document `apartments`, `landlordContacts`, TOÀN BỘ ảnh trên Storage và bản ghi nháp!\n\n"
            f"Nhập chính xác chữ XOA để tiếp tục:",
        )
        if not ok or txt.strip().upper() != "XOA":
            return
        self._execute_purge(targets, delete_live=True, allow_rescan=True)
