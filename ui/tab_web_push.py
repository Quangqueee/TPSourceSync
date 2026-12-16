from __future__ import annotations

import json
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.duplicate_checker import get_live_apartment_freshness
from core.firebase_client import APARTMENTS_COLLECTION, FirebaseRestClient
from core.parser import (
    HANOI_DISTRICTS,
    extract_service_breakdown,
    format_iso_vn,
    is_same_fee_number,
    matches_slash_search,
    normalize_fee_snippet_key,
    today_vietnam_iso,
)


class _WebBgTask(QThread):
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


class WebPushAndLearningTab(QWidget):
    """
    Tab kiểm soát các căn hộ đã đăng trên website, đẩy lên đầu (Push to top),
    xem nhật ký Auto-Push và quản lý Kho tri thức tự học (Raw -> Approved).
    """

    status_signal = pyqtSignal(str)

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self._task: Optional[_WebBgTask] = None
        self._live_apts: List[Dict[str, Any]] = []
        self._filtered_live: List[Dict[str, Any]] = []
        self._build_ui()
        self.reload_local_tables()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 8)
        root.setSpacing(8)

        sub_tabs = QTabWidget()
        root.addWidget(sub_tabs)

        # ============ SUB-TAB 1: KHO CĂN HỘ LIVE & PUSH LÊN ĐẦU ============
        live_page = QWidget()
        ll = QVBoxLayout(live_page)
        ll.setContentsMargins(0, 6, 0, 0)
        ll.setSpacing(8)

        bar = QFrame()
        bar.setProperty("class", "Card")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(8)

        self.live_search = QLineEdit()
        self.live_search.setPlaceholderText("Tìm theo Mã nguồn nội bộ (VD: BĐ0042), địa chỉ, mã HR...")
        self.live_search.textChanged.connect(self._apply_live_filters)
        bl.addWidget(self.live_search, 2)

        self.live_dist_combo = QComboBox()
        self.live_dist_combo.addItem("Tất cả quận", "all")
        for d in HANOI_DISTRICTS:
            self.live_dist_combo.addItem(d, d)
        self.live_dist_combo.currentIndexChanged.connect(self._apply_live_filters)
        bl.addWidget(self.live_dist_combo)

        self.live_age_combo = QComboBox()
        self.live_age_combo.addItem("Mọi ngày đăng", 0)
        self.live_age_combo.addItem("Cũ hơn 3 ngày", 3)
        self.live_age_combo.addItem("Cũ hơn 7 ngày", 7)
        self.live_age_combo.addItem("Cũ hơn 14 ngày", 14)
        self.live_age_combo.addItem("Cũ hơn 30 ngày", 30)
        self.live_age_combo.currentIndexChanged.connect(self._apply_live_filters)
        bl.addWidget(self.live_age_combo)

        self.live_status_combo = QComboBox()
        self.live_status_combo.addItem("Còn trống (available)", "available")
        self.live_status_combo.addItem("Tạm hết (rented)", "rented")
        self.live_status_combo.addItem("Tất cả trạng thái", "all")
        self.live_status_combo.currentIndexChanged.connect(self._apply_live_filters)
        bl.addWidget(self.live_status_combo)

        self.btn_load_live = QPushButton("🔄  Tải kho web")
        self.btn_load_live.clicked.connect(self.load_live_apartments)
        bl.addWidget(self.btn_load_live)
        ll.addWidget(bar)

        act_row = QHBoxLayout()
        self.btn_sel_all_live = QPushButton("☑ Chọn tất cả đang hiện")
        self.btn_sel_all_live.clicked.connect(self._toggle_select_all_live)
        self.btn_push_sel = QPushButton("🚀  Push căn đã chọn lên đầu web")
        self.btn_push_sel.setObjectName("PrimaryBtn")
        self.btn_push_sel.clicked.connect(self._push_selected_live)
        self.btn_open_web_apts = QPushButton("🌐  Mở DS căn trên web")
        self.btn_open_web_apts.clicked.connect(
            lambda: webbrowser.open(self.cfg.web_apartments_url())
        )
        self.live_summary_lbl = QLabel("Bấm 'Tải kho web' để kiểm soát ngày đăng & Push lên đầu.")
        self.live_summary_lbl.setProperty("class", "Muted")

        act_row.addWidget(self.btn_sel_all_live)
        act_row.addWidget(self.btn_push_sel)
        act_row.addWidget(self.btn_open_web_apts)
        act_row.addStretch()
        act_row.addWidget(self.live_summary_lbl)
        ll.addLayout(act_row)

        self.live_table = QTableWidget(0, 10)
        self.live_table.setHorizontalHeaderLabels(
            [
                "✓",
                "Mã nội bộ",
                "Mã HR",
                "Địa chỉ hiển thị",
                "Địa chỉ chính xác",
                "Quận",
                "Giá (tr)",
                "DT (m²)",
                "Trạng thái",
                "Cập nhật web",
            ]
        )
        self.live_table.setAlternatingRowColors(True)
        self.live_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.live_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.live_table.verticalHeader().setVisible(False)

        lhdr = self.live_table.horizontalHeader()
        lhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.live_table.setColumnWidth(0, 34)
        self.live_table.setColumnWidth(1, 92)
        self.live_table.setColumnWidth(2, 86)
        lhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.live_table.setColumnWidth(5, 96)
        self.live_table.setColumnWidth(6, 66)
        self.live_table.setColumnWidth(7, 62)
        self.live_table.setColumnWidth(8, 86)
        self.live_table.setColumnWidth(9, 134)
        ll.addWidget(self.live_table, 1)
        sub_tabs.addTab(live_page, "🚀  Kho căn hộ Web & Push lên đầu")

        # ============ SUB-TAB 2: NHẬT KÝ ĐÃ PUSH LÊN ĐẦU ============
        push_page = QWidget()
        pl = QVBoxLayout(push_page)
        pl.setContentsMargins(0, 6, 0, 0)
        pl.setSpacing(8)

        ph = QHBoxLayout()
        ph_lbl = QLabel("Nhật ký các căn đã được tool (hoặc bạn) Push lên đầu website")
        ph_lbl.setProperty("class", "SectionTitle")
        ph.addWidget(ph_lbl)
        ph.addStretch()
        btn_ref_push = QPushButton("↻ Làm mới")
        btn_ref_push.clicked.connect(self.reload_local_tables)
        ph.addWidget(btn_ref_push)
        pl.addLayout(ph)

        self.push_table = QTableWidget(0, 8)
        self.push_table.setHorizontalHeaderLabels(
            ["Thời gian Push", "Mã nội bộ", "Mã HR", "Phòng", "Tiêu đề", "Ngày TP Source", "Ngày web trước Push", "Lý do / Chế độ"]
        )
        self.push_table.setAlternatingRowColors(True)
        self.push_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.push_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.push_table.verticalHeader().setVisible(False)
        phdr = self.push_table.horizontalHeader()
        phdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        phdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 140), (1, 90), (2, 86), (3, 72), (5, 118), (6, 128)):
            self.push_table.setColumnWidth(c, w)
        pl.addWidget(self.push_table, 1)
        sub_tabs.addTab(push_page, "📜  Nhật ký Push lên đầu")

        # ============ SUB-TAB 3: KHO TRI THỨC TỰ HỌC (RAW -> APPROVED) ============
        learn_page = QWidget()
        kl = QVBoxLayout(learn_page)
        kl.setContentsMargins(0, 6, 0, 0)
        kl.setSpacing(8)

        k_card = QFrame()
        k_card.setProperty("class", "Card")
        kcl = QVBoxLayout(k_card)
        kcl.setContentsMargins(14, 10, 14, 10)
        kcl.setSpacing(6)
        k_head = QHBoxLayout()
        self.learn_stats_lbl = QLabel("Kho dữ liệu học máy (Tin thô TP Source ⇄ Dữ liệu chuẩn đã duyệt trên web)")
        self.learn_stats_lbl.setProperty("class", "SectionTitle")
        k_head.addWidget(self.learn_stats_lbl)
        k_head.addStretch()
        self.btn_sync_feedback = QPushButton("🔄  Học từ các căn bạn đã duyệt đăng trên Web")
        self.btn_sync_feedback.setObjectName("PrimaryBtn")
        self.btn_sync_feedback.clicked.connect(self.sync_learning_feedback)
        self.btn_export_jsonl = QPushButton("💾  Xuất Dataset (.JSONL)")
        self.btn_export_jsonl.clicked.connect(self.export_dataset)
        k_head.addWidget(self.btn_sync_feedback)
        k_head.addWidget(self.btn_export_jsonl)
        kcl.addLayout(k_head)

        k_desc = QLabel(
            "Mỗi lần quét, tool tự lưu cặp (Tin thô gốc ↔ Kết quả tự bóc tách + Điểm tin cậy %). "
            "Sau khi bạn sửa & duyệt đăng trên web, bấm nút 'Học từ các căn bạn đã duyệt' để lưu lại đúng cách bạn sửa — làm nền tảng cho chế độ tự đăng hoàn toàn sau này."
        )
        k_desc.setWordWrap(True)
        k_desc.setProperty("class", "Muted")
        kcl.addWidget(k_desc)
        kl.addWidget(k_card)

        self.learn_table = QTableWidget(0, 7)
        self.learn_table.setHorizontalHeaderLabels(
            ["Mã nội bộ", "Phòng", "Quận", "Điểm tự tách", "Các trường còn thiếu", "Đã học từ duyệt Web", "Các trường bạn đã chỉnh sửa"]
        )
        self.learn_table.setAlternatingRowColors(True)
        self.learn_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.learn_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.learn_table.verticalHeader().setVisible(False)
        khdr = self.learn_table.horizontalHeader()
        khdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        khdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 90), (1, 76), (2, 102), (3, 96), (5, 140)):
            self.learn_table.setColumnWidth(c, w)
        kl.addWidget(self.learn_table, 1)
        sub_tabs.addTab(learn_page, "🧠  Kho tri thức tự học")

        # ============ SUB-TAB 4: LỊCH SỬ CẬP NHẬT & BACKUP SĐT ============
        phone_page = QWidget()
        phl = QVBoxLayout(phone_page)
        phl.setContentsMargins(0, 6, 0, 0)
        phl.setSpacing(8)

        pbar = QHBoxLayout()
        p_lbl = QLabel("Lịch sử tự điền / sửa SĐT hiển thị (landlordPhoneNumber) — có backup hoàn tác")
        p_lbl.setProperty("class", "SectionTitle")
        pbar.addWidget(p_lbl)
        pbar.addStretch()
        self.btn_revert_phone = QPushButton("↩ Hoàn tác về SĐT cũ (dòng chọn)")
        self.btn_revert_phone.setObjectName("WarnOutlineBtn")
        self.btn_revert_phone.clicked.connect(self._revert_selected_phone)
        btn_ref_phone = QPushButton("↻ Làm mới")
        btn_ref_phone.clicked.connect(self.reload_local_tables)
        pbar.addWidget(self.btn_revert_phone)
        pbar.addWidget(btn_ref_phone)
        phl.addLayout(pbar)

        self.phone_table = QTableWidget(0, 8)
        self.phone_table.setHorizontalHeaderLabels(
            ["Thời gian (VN)", "Mã nội bộ", "Mã HR", "Tiêu đề", "SĐT cũ (backup)", "SĐT mới", "Chế độ", "Trạng thái"]
        )
        self.phone_table.setAlternatingRowColors(True)
        self.phone_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.phone_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.phone_table.verticalHeader().setVisible(False)
        ph_hdr = self.phone_table.horizontalHeader()
        ph_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 138), (1, 90), (2, 86), (4, 128), (5, 128), (6, 118), (7, 110)):
            self.phone_table.setColumnWidth(c, w)
        phl.addWidget(self.phone_table, 1)
        sub_tabs.addTab(phone_page, "📞  Lịch sử SĐT (Backup)")
        self._phone_rows: List[Dict[str, Any]] = []

    def _run_bg(self, label: str, fn: Callable[[], Any], on_ok: Callable[[Any], None]) -> None:
        if self._task and self._task.isRunning():
            return
        self.btn_load_live.setEnabled(False)
        self.btn_sync_feedback.setEnabled(False)
        self.status_signal.emit(label)
        self._task = _WebBgTask(fn, self)

        def done(res: Any) -> None:
            self.btn_load_live.setEnabled(True)
            self.btn_sync_feedback.setEnabled(True)
            self.status_signal.emit("Sẵn sàng")
            on_ok(res)

        def fail(msg: str) -> None:
            self.btn_load_live.setEnabled(True)
            self.btn_sync_feedback.setEnabled(True)
            self.status_signal.emit("Lỗi")
            QMessageBox.critical(self, "Lỗi", msg)

        self._task.ok.connect(done)
        self._task.err.connect(fail)
        self._task.start()

    def _make_fb(self) -> FirebaseRestClient:
        if not self.cfg.service_account_path or not Path(self.cfg.service_account_path).is_file():
            raise RuntimeError("Chưa cấu hình serviceAccountKey.json ở tab Cài đặt.")
        return FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)

    def load_live_apartments(self, _checked: bool = False, *, force_full: bool = False) -> None:
        def job() -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
            fb = self._make_fb()
            try:
                if self.cfg.use_local_delta_cache:
                    rows, meta = fb.sync_live_cache(
                        self.db,
                        force_full=force_full,
                        full_refresh_hours=self.cfg.cache_full_refresh_hours,
                        limit=6000,
                    )
                else:
                    rows = fb.list_live_apartments_lite(limit=6000, include_images=False)
                    meta = {"mode": "full", "reads": fb.read_count, "saved": 0}
                # Sắp xếp mới -> cũ theo freshness
                def sort_key(x: Dict[str, Any]) -> float:
                    dt, _ = get_live_apartment_freshness(x)
                    return dt.timestamp() if dt else 0.0
                rows.sort(key=sort_key, reverse=True)
                return rows, meta
            finally:
                fb.close()

        def on_ok(payload: tuple[List[Dict[str, Any]], Dict[str, Any]]) -> None:
            rows, meta = payload
            self._live_apts = rows
            self._apply_live_filters()
            saved = int(meta.get("saved") or 0)
            note = f" · tiết kiệm ~{saved:,} reads" if saved > 0 else ""
            self.status_signal.emit(
                f"Kho web: {len(rows)} căn ({meta.get('mode', 'delta')}: {meta.get('reads', 0)} reads{note})"
            )

        self._run_bg("Đang đồng bộ kho căn hộ web (Delta Sync)...", job, on_ok)

    def _apply_live_filters(self) -> None:
        q = self.live_search.text().strip().lower()
        dist = self.live_dist_combo.currentData()
        min_days = int(self.live_age_combo.currentData() or 0)
        st_filter = self.live_status_combo.currentData()
        now_utc = datetime.now(timezone.utc)

        out: List[Dict[str, Any]] = []
        for apt in self._live_apts:
            if st_filter != "all" and str(apt.get("status") or "available") != st_filter:
                continue
            if dist != "all" and str(apt.get("district") or "") != dist:
                continue
            dt, fresh_str = get_live_apartment_freshness(apt)
            if min_days > 0:
                if not dt:
                    continue
                age_days = (now_utc - dt).total_seconds() / 86400.0
                if age_days < float(min_days):
                    continue
            if q:
                pub = apt.get("publicNumber")
                hr = f"HR-{int(pub):06d}" if isinstance(pub, (int, float)) and pub > 0 else ""
                if not matches_slash_search(
                    q,
                    apt.get("sourceCode"),
                    hr,
                    apt.get("title"),
                    apt.get("address"),
                    apt.get("district"),
                    apt.get("landlordPhoneNumber"),
                ):
                    continue
            item = dict(apt)
            item["_freshStr"] = fresh_str
            out.append(item)

        self._filtered_live = out
        self._render_live_table()
        self.live_summary_lbl.setText(f"Hiển thị {len(out)} / {len(self._live_apts)} căn trên web")

    def _render_live_table(self) -> None:
        rows = self._filtered_live[:500]
        self.live_table.setRowCount(len(rows))
        for r, apt in enumerate(rows):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.live_table.setItem(r, 0, chk)

            self.live_table.setItem(r, 1, QTableWidgetItem(str(apt.get("sourceCode") or "")))
            pub = apt.get("publicNumber")
            hr = f"HR-{int(pub):06d}" if isinstance(pub, (int, float)) and pub > 0 else "—"
            self.live_table.setItem(r, 2, QTableWidgetItem(hr))
            self.live_table.setItem(r, 3, QTableWidgetItem(str(apt.get("title") or "")))
            self.live_table.setItem(r, 4, QTableWidgetItem(str(apt.get("address") or "")))
            self.live_table.setItem(r, 5, QTableWidgetItem(str(apt.get("district") or "")))
            self.live_table.setItem(r, 6, QTableWidgetItem(f"{apt.get('price') or 0}"))
            self.live_table.setItem(r, 7, QTableWidgetItem(f"{apt.get('area') or 0}"))
            st = "Còn trống" if apt.get("status") != "rented" else "Tạm hết"
            self.live_table.setItem(r, 8, QTableWidgetItem(st))
            self.live_table.setItem(r, 9, QTableWidgetItem(str(apt.get("_freshStr") or "")))

    def _toggle_select_all_live(self) -> None:
        if self.live_table.rowCount() == 0:
            return
        all_chk = all(
            self.live_table.item(r, 0).checkState() == Qt.CheckState.Checked
            for r in range(self.live_table.rowCount())
        )
        target = Qt.CheckState.Unchecked if all_chk else Qt.CheckState.Checked
        for r in range(self.live_table.rowCount()):
            self.live_table.item(r, 0).setCheckState(target)

    def _push_selected_live(self) -> None:
        targets: List[Dict[str, Any]] = []
        for r in range(self.live_table.rowCount()):
            if self.live_table.item(r, 0).checkState() == Qt.CheckState.Checked:
                targets.append(self._filtered_live[r])
        if not targets:
            QMessageBox.information(self, "Chưa chọn", "Tích chọn ít nhất 1 căn hộ để Push lên đầu website.")
            return
        reply = QMessageBox.question(
            self,
            "Push căn hộ lên đầu website",
            f"Push {len(targets)} căn hộ đã chọn lên đầu trang (chuyển 'Còn trống' + cập nhật ngày xác minh hôm nay + làm mới createdAt)?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def job() -> int:
            fb = self._make_fb()
            try:
                cnt = 0
                for apt in targets:
                    apt_id = str(apt.get("id") or "")
                    if not apt_id:
                        continue
                    now_iso = fb.push_apartment_to_top(
                        apt_id,
                        web_base_url=self.cfg.web_base_url,
                        revalidate_secret=self.cfg.revalidate_secret,
                    )
                    updated_apt = dict(apt)
                    updated_apt.pop("_freshStr", None)
                    updated_apt.update(
                        {
                            "status": "available",
                            "manualUnconfirmed": False,
                            "availabilityCheckedAt": today_vietnam_iso(),
                            "createdAt": now_iso,
                            "updatedAt": now_iso,
                        }
                    )
                    self.db.upsert_live_cache([updated_apt])
                    self.db.record_push(
                        apartment_id=apt_id,
                        public_number=apt.get("publicNumber"),
                        source_code=str(apt.get("sourceCode") or ""),
                        room_name="",
                        title=str(apt.get("title") or ""),
                        source_posted_at="Thủ công trên tool",
                        web_date_before=str(apt.get("_freshStr") or ""),
                        reason="Push thủ công từ tab Kho Web",
                        trigger_mode="manual",
                    )
                    cnt += 1
                return cnt
            finally:
                fb.close()

        def on_ok(cnt: int) -> None:
            QMessageBox.information(self, "Đã Push lên đầu", f"Đã Push thành công {cnt} căn hộ lên đầu website.")
            self.reload_local_tables()
            self.load_live_apartments()

        self._run_bg(f"Đang Push {len(targets)} căn lên đầu web...", job, on_ok)

    def _learn_rules_from_pair(
        self,
        source_code: str,
        raw_text: str,
        draft_apt: Dict[str, Any],
        approved: Dict[str, Any],
    ) -> int:
        """
        Học tự động từ 1 cặp (nháp gốc ↔ căn hộ user đã sửa & duyệt đăng):
          - Lưu `building_knowledge` theo mã nguồn tòa nhà (hạng mục, quận, cọc, thời hạn tối thiểu...).
          - Đã ngừng học 4 trường phí tách riêng (điện/nước/mạng/dịch vụ giữ trực tiếp trong `details`).
        """
        if source_code:
            self.db.upsert_building_knowledge(source_code, approved)
        return 0

    def sync_learning_feedback(self) -> None:
        """
        Delta-sync các bản nháp đã được admin duyệt đăng trên web để học:
          - Tiết kiệm reads: dùng `inbox_cache` delta + bỏ qua các mẫu đã học trước đó!
          - Tự xây `building_knowledge` & `fee_normalization_rules` (có chốt cùng số tiền VND).
        """
        def job() -> Dict[str, int]:
            fb = self._make_fb()
            try:
                if self.cfg.use_local_delta_cache:
                    drafts, _meta = fb.sync_inbox_cache(
                        self.db,
                        full_refresh_hours=self.cfg.cache_full_refresh_hours,
                        limit=2000,
                    )
                else:
                    drafts = fb.list_drafts(limit=2000)

                fb_logged = 0
                for d in drafts:
                    did = str(d.get("id") or "").strip()
                    pub_id = str(d.get("publishedApartmentId") or "").strip()
                    if did and pub_id and d.get("reviewStatus") == "published":
                        self.db.link_fingerprint_apartment(did, pub_id)
                    dec = str(d.get("feedbackDecision") or "").strip()
                    if did and dec:
                        d_apt = d.get("apartment") or {}
                        dups = d.get("duplicateWarnings") or []
                        self.db.save_dup_feedback(
                            draft_id=did,
                            target_apartment_id=str(
                                d.get("matchedLiveApartmentId")
                                or pub_id
                                or (dups[0].get("id") if dups else "")
                                or ""
                            ),
                            source_code=str(d_apt.get("sourceCode") or ""),
                            decision=dec,
                            image_match_count=int(d.get("imageMatchCount") or 0),
                            text_confidence=str(dups[0].get("confidence") if dups else ""),
                        )
                        fb_logged += 1

                # Nạp lại tri thức tòa nhà / quy tắc phí từ các mẫu đã lưu sẵn trong SQLite (0 Firestore reads)
                rules_added = 0
                already_learned = self.db.get_learned_sample_ids()
                if self.db.get_learning_stats().get("buildings_learned", 0) == 0 and already_learned:
                    for s in self.db.list_training_samples(limit=1000):
                        if not s.get("approved_json"):
                            continue
                        try:
                            ap_d = json.loads(s["approved_json"])
                            pr_d = json.loads(s["parsed_json"] or "{}")
                            rules_added += self._learn_rules_from_pair(
                                str(s.get("source_code") or pr_d.get("sourceCode") or ""),
                                str(s.get("raw_text") or ""),
                                pr_d,
                                ap_d,
                            )
                        except Exception:
                            continue

                published_drafts = [
                    d
                    for d in drafts
                    if d.get("reviewStatus") == "published"
                    and d.get("publishedApartmentId")
                    and d.get("entryType") != "push_suggestion"
                ]
                to_fetch = [
                    d for d in published_drafts if str(d.get("id") or "") not in already_learned
                ]
                synced = 0
                compare_keys = [
                    "title", "category", "roomType", "district", "area", "price",
                    "commission", "details", "address", "landlordPhoneNumber",
                    "electricityFee", "waterFee", "internetFee", "serviceFees",
                    "deposit", "minimumLease",
                ]
                for d in to_fetch:
                    apt_id = str(d["publishedApartmentId"])
                    live = fb.get_doc(APARTMENTS_COLLECTION, apt_id)
                    if not live:
                        continue
                    self.db.upsert_live_cache([live])
                    draft_apt = d.get("apartment") or {}
                    edited: List[str] = []
                    for k in compare_keys:
                        v1 = str(draft_apt.get(k) or "").strip()
                        v2 = str(live.get(k) or "").strip()
                        if v1 != v2:
                            edited.append(k)
                    approved_compact = {k: live.get(k) for k in compare_keys}
                    if live.get("aiContent"):
                        approved_compact["aiContent"] = live.get("aiContent")

                    sample_key = str(d.get("id") or "")
                    src_code = str(live.get("sourceCode") or draft_apt.get("sourceCode") or "")
                    self.db.save_training_sample(
                        sample_key=sample_key,
                        draft_id=sample_key,
                        source_code=src_code,
                        room_name=str(draft_apt.get("roomName") or ""),
                        district=str(live.get("district") or draft_apt.get("district") or ""),
                        raw_text=str(d.get("rawText") or ""),
                        parsed_apartment=draft_apt,
                        parse_confidence=int(d.get("parseConfidence") or 0),
                        missing_fields=list(d.get("missingFields") or []),
                    )
                    self.db.attach_approved_feedback(
                        sample_key=sample_key,
                        approved_apartment_id=apt_id,
                        approved_data=approved_compact,
                        edited_fields=edited,
                    )
                    rules_added += self._learn_rules_from_pair(
                        src_code, str(d.get("rawText") or ""), draft_apt, approved_compact
                    )
                    synced += 1

                lstats = self.db.get_learning_stats()
                return {
                    "checked": len(published_drafts),
                    "skipped_old": len(published_drafts) - len(to_fetch),
                    "synced": synced,
                    "fb_logged": fb_logged,
                    "rules_added": rules_added,
                    "buildings_total": lstats.get("buildings_learned", 0),
                    "rules_total": lstats.get("fee_rules_learned", 0),
                    "reads": fb.read_count,
                }
            finally:
                fb.close()

        def on_ok(res: Dict[str, int]) -> None:
            self.reload_local_tables()
            QMessageBox.information(
                self,
                "Đã đồng bộ kho học (Delta)",
                f"• Học mới: {res['synced']} căn đã duyệt đăng (bỏ qua {res.get('skipped_old', 0)} căn đã học trước đó).\n"
                f"• Phản hồi trùng/Push: {res.get('fb_logged', 0)} mục.\n"
                f"• Tri thức tòa nhà: {res.get('buildings_total', 0)} mã nguồn · Quy tắc định dạng phí: {res.get('rules_total', 0)} rule.\n"
                f"• Firebase reads sử dụng: ~{res.get('reads', 0)}.",
            )

        self._run_bg("Đang học từ các căn mới duyệt đăng (Delta)...", job, on_ok)

    def export_dataset(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Xuất dataset học máy (.jsonl)",
            "tp_source_training_dataset.jsonl",
            "JSON Lines (*.jsonl)",
        )
        if not out_path:
            return
        cnt = self.db.export_training_jsonl(Path(out_path))
        QMessageBox.information(
            self, "Xuất thành công", f"Đã xuất {cnt} mẫu dữ liệu ra file:\n{out_path}"
        )

    def _revert_selected_phone(self) -> None:
        row_idx = self.phone_table.currentRow()
        if row_idx < 0 or row_idx >= len(self._phone_rows):
            QMessageBox.information(self, "Chưa chọn", "Hãy bấm chọn 1 dòng trong bảng lịch sử SĐT để hoàn tác.")
            return
        entry = self._phone_rows[row_idx]
        if entry.get("reverted_at"):
            QMessageBox.information(self, "Đã hoàn tác", "Dòng này đã được hoàn tác trước đó.")
            return
        apt_id = str(entry.get("apartment_id") or "")
        old_p = str(entry.get("old_phone") or "")
        new_p = str(entry.get("new_phone") or "")
        reply = QMessageBox.question(
            self,
            "Hoàn tác SĐT hiển thị",
            f"Khôi phục `landlordPhoneNumber` của căn {entry.get('source_code') or apt_id}?\n"
            f"Hiện tại: {new_p}\n"
            f"Khôi phục về: {old_p or '(Trống)'}",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def job() -> None:
            fb = self._make_fb()
            try:
                fb.update_apartment_phone(
                    apt_id,
                    old_p,
                    web_base_url=self.cfg.web_base_url,
                    revalidate_secret=self.cfg.revalidate_secret,
                )
            finally:
                fb.close()
            self.db.mark_phone_change_reverted(int(entry["id"]))

        def on_ok(_: Any) -> None:
            self.reload_local_tables()
            QMessageBox.information(self, "Đã hoàn tác", "Đã khôi phục lại SĐT cũ trên website.")

        self._run_bg("Đang hoàn tác SĐT trên Firestore...", job, on_ok)

    def reload_local_tables(self) -> None:
        # Push history (giờ Việt Nam +07:00)
        pushes = self.db.list_push_history(limit=150)
        self.push_table.setRowCount(len(pushes))
        for r, p in enumerate(pushes):
            self.push_table.setItem(r, 0, QTableWidgetItem(format_iso_vn(str(p.get("pushed_at") or ""))))
            self.push_table.setItem(r, 1, QTableWidgetItem(str(p.get("source_code") or "")))
            pub = p.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else "—"
            self.push_table.setItem(r, 2, QTableWidgetItem(hr))
            self.push_table.setItem(r, 3, QTableWidgetItem(str(p.get("room_name") or "")))
            self.push_table.setItem(r, 4, QTableWidgetItem(str(p.get("title") or "")))
            self.push_table.setItem(r, 5, QTableWidgetItem(str(p.get("source_posted_at") or "")))
            self.push_table.setItem(r, 6, QTableWidgetItem(str(p.get("web_date_before") or "")))
            mode = "Tự động" if p.get("trigger_mode") == "auto" else "Thủ công"
            self.push_table.setItem(r, 7, QTableWidgetItem(f"[{mode}] {p.get('reason') or ''}"))

        # Training samples + learning stats
        samples = self.db.list_training_samples(limit=300)
        counts = self.db.get_summary_counts()
        lstats = self.db.get_learning_stats()
        prec_txt = (
            f" · Chuẩn trùng: {lstats['precision_pct']}% ({lstats['confirmed_dup']}✓/{lstats['false_positive']}✗)"
            if lstats["total_feedback"] > 0
            else ""
        )
        self.learn_stats_lbl.setText(
            f"Kho học: {counts['samples']} mẫu ({counts['learned']} đã duyệt) · "
            f"Tòa nhà: {lstats.get('buildings_learned', 0)} · Quy tắc phí: {lstats.get('fee_rules_learned', 0)} · "
            f"Vân tay ảnh: {lstats['fp_images']} ảnh ({lstats['fp_apartments']} căn){prec_txt}"
        )
        self.learn_table.setRowCount(len(samples))
        for r, s in enumerate(samples):
            self.learn_table.setItem(r, 0, QTableWidgetItem(str(s.get("source_code") or "")))
            self.learn_table.setItem(r, 1, QTableWidgetItem(str(s.get("room_name") or "")))
            self.learn_table.setItem(r, 2, QTableWidgetItem(str(s.get("district") or "")))
            self.learn_table.setItem(r, 3, QTableWidgetItem(f"{s.get('parse_confidence') or 0}%"))
            miss = json.loads(s.get("missing_fields_json") or "[]")
            self.learn_table.setItem(r, 4, QTableWidgetItem(", ".join(miss) if miss else "Đầy đủ"))
            fb_at = format_iso_vn(str(s.get("feedback_synced_at") or ""))
            self.learn_table.setItem(r, 5, QTableWidgetItem(fb_at or "Chưa duyệt web"))
            edited = json.loads(s.get("user_edited_fields_json") or "[]")
            self.learn_table.setItem(r, 6, QTableWidgetItem(", ".join(edited) if edited else "—"))

        # Phone change log (backup & hoàn tác)
        self._phone_rows = self.db.list_phone_changes(limit=150)
        self.phone_table.setRowCount(len(self._phone_rows))
        mode_labels = {
            "auto_backfill_empty": "Tự điền thiếu",
            "auto_overwrite": "Tự ghi đè",
            "manual_sync": "Bấm tay trên tool",
            "batch_source_lookup": "Quét SĐT hàng loạt",
        }
        for r, pr in enumerate(self._phone_rows):
            self.phone_table.setItem(r, 0, QTableWidgetItem(format_iso_vn(str(pr.get("created_at") or ""))))
            self.phone_table.setItem(r, 1, QTableWidgetItem(str(pr.get("source_code") or "")))
            pub = pr.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else "—"
            self.phone_table.setItem(r, 2, QTableWidgetItem(hr))
            self.phone_table.setItem(r, 3, QTableWidgetItem(str(pr.get("title") or "")))
            self.phone_table.setItem(r, 4, QTableWidgetItem(str(pr.get("old_phone") or "(Trống)")))
            self.phone_table.setItem(r, 5, QTableWidgetItem(str(pr.get("new_phone") or "")))
            self.phone_table.setItem(r, 6, QTableWidgetItem(mode_labels.get(str(pr.get("mode") or ""), str(pr.get("mode") or ""))))
            st_p = (
                f"Đã hoàn tác ({format_iso_vn(str(pr.get('reverted_at') or ''))})"
                if pr.get("reverted_at")
                else "Đang áp dụng"
            )
            self.phone_table.setItem(r, 7, QTableWidgetItem(st_p))
