from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig
from core.database import LocalDatabase
from core.firebase_client import FirebaseRestClient, format_bytes
from core.media_manager import clean_local_cache, get_local_cache_stats
from core.parser import format_iso_vn


class _BgJob(QThread):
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


class StorageTab(QWidget):
    status_signal = pyqtSignal(str)
    storage_bytes_changed = pyqtSignal(int)
    data_mutated = pyqtSignal()

    def __init__(self, config: AppConfig, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self._job: Optional[_BgJob] = None
        self._orphan_paths: List[str] = []
        self._batches: List[Dict[str, Any]] = []
        self._history_rows: List[Dict[str, Any]] = []
        self._build_ui()
        self.reload_local_views()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 8)
        lay.setSpacing(10)

        # Card 1: Firebase Storage & Local cache
        scard = QFrame()
        scard.setProperty("class", "Card")
        sl = QVBoxLayout(scard)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(8)

        sh = QHBoxLayout()
        title = QLabel("Kiểm soát dung lượng Firebase Storage (apartments/draft-inbox/)")
        title.setProperty("class", "SectionTitle")
        sh.addWidget(title)
        sh.addStretch()
        self.btn_scan_storage = QPushButton("🔍  Quét Storage thực tế")
        self.btn_scan_storage.clicked.connect(self.scan_storage)
        self.btn_clean_orphans = QPushButton("✨  Dọn ảnh mồ côi")
        self.btn_clean_orphans.setObjectName("WarnOutlineBtn")
        self.btn_clean_orphans.setEnabled(False)
        self.btn_clean_orphans.clicked.connect(self.clean_orphans)
        sh.addWidget(self.btn_scan_storage)
        sh.addWidget(self.btn_clean_orphans)
        sl.addLayout(sh)

        self.storage_bar = QProgressBar()
        self.storage_bar.setRange(0, max(1, self.cfg.max_storage_mb))
        self.storage_bar.setValue(0)
        self.storage_bar.setFormat("Bấm 'Quét Storage thực tế' để đo dung lượng")
        sl.addWidget(self.storage_bar)

        self.storage_detail = QLabel("Ảnh mồ côi = file còn sót trên Storage nhưng không thuộc bất kỳ bản nháp hay căn hộ live nào.")
        self.storage_detail.setProperty("class", "Muted")
        sl.addWidget(self.storage_detail)

        local_row = QHBoxLayout()
        self.local_cache_lbl = QLabel("Ảnh dự phòng trên máy (_synced/_skipped): —")
        self.local_cache_lbl.setStyleSheet("font-size: 12px; color: #374151;")
        local_row.addWidget(self.local_cache_lbl)
        local_row.addStretch()
        btn_open_dir = QPushButton("📂  Mở D:\\Nguon_Hang")
        btn_open_dir.clicked.connect(self._open_media_dir)
        btn_clean_local = QPushButton("🧹  Dọn ảnh dự phòng trên máy")
        btn_clean_local.clicked.connect(self._clean_local_synced)
        local_row.addWidget(btn_open_dir)
        local_row.addWidget(btn_clean_local)
        sl.addLayout(local_row)
        lay.addWidget(scard)

        # Card 2: Lịch sử đợt chạy (Batch Rollback)
        bcard = QFrame()
        bcard.setProperty("class", "Card")
        bl = QVBoxLayout(bcard)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(6)
        bh = QHBoxLayout()
        bt = QLabel("Lịch sử từng đợt chạy (Batch) — Hoàn tác / Xóa trọn đợt nếu chạy nhầm")
        bt.setProperty("class", "SectionTitle")
        bh.addWidget(bt)
        bh.addStretch()
        btn_rollback = QPushButton("↩  Rollback xóa sạch đợt đang chọn trên Firebase")
        btn_rollback.setObjectName("DangerOutlineBtn")
        btn_rollback.clicked.connect(self._rollback_selected_batch)
        bh.addWidget(btn_rollback)
        bl.addLayout(bh)

        self.batch_table = QTableWidget(0, 8)
        self.batch_table.setHorizontalHeaderLabels(
            ["Mã đợt", "Bắt đầu", "Chế độ", "Mới lưu", "Trùng local/inbox", "Trùng web", "Dung lượng", "Trạng thái"]
        )
        self.batch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.batch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.verticalHeader().setVisible(False)
        self.batch_table.setMaximumHeight(195)
        bhdr = self.batch_table.horizontalHeader()
        bhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 140), (2, 72), (3, 72), (4, 115), (5, 82), (6, 92), (7, 98)):
            self.batch_table.setColumnWidth(c, w)
        bl.addWidget(self.batch_table)
        lay.addWidget(bcard)

        # Card 3: Lịch sử mọi căn hộ tool đã từng quét (SQLite)
        hcard = QFrame()
        hcard.setProperty("class", "Card")
        hl = QVBoxLayout(hcard)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(6)
        hh = QHBoxLayout()
        self.hist_title = QLabel("Bộ nhớ chống trùng local (SQLite)")
        self.hist_title.setProperty("class", "SectionTitle")
        hh.addWidget(self.hist_title)
        hh.addStretch()
        self.hist_search = QLineEdit()
        self.hist_search.setPlaceholderText("Tìm mã nguồn, địa chỉ, phòng...")
        self.hist_search.setMaximumWidth(250)
        self.hist_search.textChanged.connect(self._reload_history_table)
        hh.addWidget(self.hist_search)
        btn_del_hist = QPushButton("Xóa dòng chọn (cho quét lại)")
        btn_del_hist.clicked.connect(self._delete_selected_history)
        btn_reset_hist = QPushButton("Reset lịch sử local")
        btn_reset_hist.setObjectName("DangerOutlineBtn")
        btn_reset_hist.clicked.connect(self._reset_all_history)
        hh.addWidget(btn_del_hist)
        hh.addWidget(btn_reset_hist)
        hl.addLayout(hh)

        self.hist_table = QTableWidget(0, 8)
        self.hist_table.setHorizontalHeaderLabels(
            ["Mã nguồn", "Phòng", "Địa chỉ hiển thị", "Quận", "Giá / DT", "Ảnh", "Trạng thái", "Đợt / Ghi chú"]
        )
        self.hist_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hist_table.setAlternatingRowColors(True)
        self.hist_table.verticalHeader().setVisible(False)
        hhdr = self.hist_table.horizontalHeader()
        hhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hhdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 84), (1, 70), (3, 98), (4, 96), (5, 50), (6, 118)):
            self.hist_table.setColumnWidth(c, w)
        hl.addWidget(self.hist_table, 1)
        lay.addWidget(hcard, 1)

    def _run_bg(self, label: str, fn: Callable[[], Any], on_ok: Callable[[Any], None]) -> None:
        if self._job and self._job.isRunning():
            return
        self.btn_scan_storage.setEnabled(False)
        self.status_signal.emit(label)
        self._job = _BgJob(fn, self)

        def done(res: Any) -> None:
            self.btn_scan_storage.setEnabled(True)
            self.status_signal.emit("Sẵn sàng")
            on_ok(res)

        def fail(msg: str) -> None:
            self.btn_scan_storage.setEnabled(True)
            self.status_signal.emit("Lỗi")
            QMessageBox.critical(self, "Lỗi", msg)

        self._job.ok.connect(done)
        self._job.err.connect(fail)
        self._job.start()

    def reload_local_views(self) -> None:
        # Local folder stats
        if self.cfg.media_dir and Path(self.cfg.media_dir).is_dir():
            lc = get_local_cache_stats(self.cfg.media_dir)
            self.local_cache_lbl.setText(
                f"Ảnh dự phòng trên máy (_synced / _skipped / _late): "
                f"{lc['files']} file ({format_bytes(lc['bytes'])})"
            )
        else:
            self.local_cache_lbl.setText("Thư mục ảnh chưa tồn tại.")

        # Batches
        self._batches = self.db.list_batches(limit=100)
        self.batch_table.setRowCount(len(self._batches))
        for r, b in enumerate(self._batches):
            self.batch_table.setItem(r, 0, QTableWidgetItem(str(b.get("batch_id") or "")))
            self.batch_table.setItem(r, 1, QTableWidgetItem(format_iso_vn(str(b.get("started_at") or ""))))
            self.batch_table.setItem(r, 2, QTableWidgetItem(str(b.get("mode") or "")))
            self.batch_table.setItem(r, 3, QTableWidgetItem(str(b.get("created_count") or 0)))
            dup_li = int(b.get("skipped_scanned") or 0) + int(b.get("skipped_inbox") or 0)
            self.batch_table.setItem(r, 4, QTableWidgetItem(str(dup_li)))
            self.batch_table.setItem(r, 5, QTableWidgetItem(str(b.get("skipped_live_dup") or 0)))
            self.batch_table.setItem(r, 6, QTableWidgetItem(format_bytes(b.get("uploaded_bytes") or 0)))
            self.batch_table.setItem(r, 7, QTableWidgetItem(str(b.get("status") or "")))

        counts = self.db.get_summary_counts()
        self.hist_title.setText(
            f"Bộ nhớ chống trùng local (SQLite): {counts['total']} căn đã quét · "
            f"{counts['uploaded']} đã đẩy nháp · {counts['duplicates']} trùng"
        )
        self._reload_history_table()

    def _reload_history_table(self) -> None:
        self._history_rows = self.db.list_scanned(self.hist_search.text(), limit=300)
        self.hist_table.setRowCount(len(self._history_rows))
        st_labels = {
            "uploaded": "Đã đẩy nháp",
            "push_suggested": "🔔 Gợi ý Push (0 MB)",
            "exists_in_inbox": "Có sẵn inbox",
            "skipped_live_dup": "Trùng web (bỏ qua)",
            "auto_pushed_live": "🚀 Đã push web",
            "price_changed_live": "💰 Đổi giá web",
            "deleted_ignore": "Chặn quét lại",
            "error": "Lỗi",
        }
        for r, row in enumerate(self._history_rows):
            self.hist_table.setItem(r, 0, QTableWidgetItem(str(row.get("source_code") or "")))
            self.hist_table.setItem(r, 1, QTableWidgetItem(str(row.get("room_name") or "")))
            self.hist_table.setItem(r, 2, QTableWidgetItem(str(row.get("title") or "")))
            self.hist_table.setItem(r, 3, QTableWidgetItem(str(row.get("district") or "")))
            self.hist_table.setItem(r, 4, QTableWidgetItem(f"{row.get('price') or 0}tr · {row.get('area') or 0}m²"))
            self.hist_table.setItem(r, 5, QTableWidgetItem(str(row.get("image_count") or 0)))
            st = str(row.get("status") or "")
            self.hist_table.setItem(r, 6, QTableWidgetItem(st_labels.get(st, st)))
            note = row.get("duplicate_info") or row.get("error_message") or row.get("batch_id") or ""
            self.hist_table.setItem(r, 7, QTableWidgetItem(str(note)))

    def scan_storage(self) -> None:
        def job() -> Dict[str, Any]:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                return fb.inspect_draft_storage()
            finally:
                fb.close()

        def on_ok(st: Dict[str, Any]) -> None:
            total_b = int(st.get("totalBytes") or 0)
            used_mb = total_b / (1024 * 1024)
            cap_mb = max(1, int(self.cfg.max_storage_mb))
            self.storage_bar.setRange(0, cap_mb * 10)
            self.storage_bar.setValue(min(int(used_mb * 10), cap_mb * 10))
            pct = min(100.0, (used_mb / cap_mb) * 100.0)
            self.storage_bar.setFormat(
                f"{format_bytes(total_b)} / {cap_mb} MB ({pct:.1f}%) — {st['totalFiles']} file"
            )
            self._orphan_paths = list(st.get("orphanPaths") or [])
            orph_n = int(st.get("orphanFiles") or 0)
            orph_b = int(st.get("orphanBytes") or 0)
            self.btn_clean_orphans.setEnabled(orph_n > 0)
            self.btn_clean_orphans.setText(
                f"✨  Dọn {orph_n} ảnh mồ côi ({format_bytes(orph_b)})"
                if orph_n > 0
                else "✨  Dọn ảnh mồ côi"
            )
            self.storage_detail.setText(
                f"Bucket: {st['bucket']} · Đang dùng hợp lệ: {st['referencedFiles']} file ({format_bytes(st['referencedBytes'])}) · "
                f"Ảnh mồ côi: {orph_n} file ({format_bytes(orph_b)})"
            )
            self.storage_bytes_changed.emit(total_b)

        self._run_bg("Đang quét Firebase Storage & đối chiếu Firestore...", job, on_ok)

    def clean_orphans(self) -> None:
        if not self._orphan_paths:
            return
        reply = QMessageBox.question(
            self,
            "Dọn ảnh mồ côi",
            f"Xóa vĩnh viễn {len(self._orphan_paths)} file ảnh mồ côi trong `apartments/draft-inbox/`?\n"
            f"(Không ảnh hưởng tới bất kỳ bản nháp hay căn hộ đang đăng nào.)",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        paths = list(self._orphan_paths)

        def job() -> tuple[int, int]:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                return fb.clean_orphan_storage(paths)
            finally:
                fb.close()

        def on_ok(res: tuple[int, int]) -> None:
            deleted, failed = res
            QMessageBox.information(
                self, "Hoàn tất", f"Đã xóa {deleted} ảnh mồ côi" + (f" ({failed} lỗi)." if failed else ".")
            )
            self.scan_storage()

        self._run_bg("Đang xóa ảnh mồ côi trên Storage...", job, on_ok)

    def _rollback_selected_batch(self) -> None:
        row = self.batch_table.currentRow()
        if not (0 <= row < len(self._batches)):
            QMessageBox.information(self, "Chưa chọn", "Chọn 1 đợt chạy trong bảng để rollback.")
            return
        bid = str(self._batches[row]["batch_id"])
        reply = QMessageBox.warning(
            self,
            f"Rollback đợt {bid}",
            f"Xóa TOÀN BỘ bản nháp & ảnh nháp thuộc đợt `{bid}` trên Firebase?\n"
            f"(Các căn đã duyệt đăng live sẽ KHÔNG bị xóa.)\n"
            f"Đồng thời xóa lịch sử local của đợt này để có thể quét lại.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def job() -> tuple[int, int]:
            fb = FirebaseRestClient(self.cfg.service_account_path, self.cfg.storage_bucket)
            try:
                all_drafts = fb.list_drafts(limit=2000)
                targets = [d for d in all_drafts if str(d.get("syncBatchId") or "") == bid]
                dd = 0
                di = 0
                for d in targets:
                    res = fb.purge_draft(d, delete_published_apartment=False)
                    dd += 1
                    di += int(res.get("deletedImages") or 0)
                self.db.mark_batch_rolled_back(bid, allow_rescan=True)
                return dd, di
            finally:
                fb.close()

        def on_ok(res: tuple[int, int]) -> None:
            QMessageBox.information(
                self,
                "Rollback thành công",
                f"Đợt {bid}: đã xóa {res[0]} bản nháp và {res[1]} ảnh trên Firebase Storage.",
            )
            self.reload_local_views()
            self.data_mutated.emit()

        self._run_bg(f"Đang rollback đợt {bid}...", job, on_ok)

    def _delete_selected_history(self) -> None:
        rows = sorted({idx.row() for idx in self.hist_table.selectedIndexes()})
        if not rows:
            return
        keys = [str(self._history_rows[r]["dedupe_key"]) for r in rows if 0 <= r < len(self._history_rows)]
        removed = self.db.remove_scanned(keys, keep_ignored=False)
        self.reload_local_views()
        self.status_signal.emit(f"Đã xóa {removed} mục khỏi lịch sử local (cho phép quét lại).")

    def _reset_all_history(self) -> None:
        reply = QMessageBox.warning(
            self,
            "Reset lịch sử quét local",
            "Xóa toàn bộ bộ nhớ SQLite các căn đã quét trên máy?\n"
            "(KHÔNG xóa dữ liệu trên Firebase — khi chạy lại tool vẫn check trùng trên Firestore.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        n = self.db.clear_scanned_history()
        self.reload_local_views()
        QMessageBox.information(self, "Đã reset", f"Đã xóa {n} bản ghi khỏi lịch sử local.")

    def _open_media_dir(self) -> None:
        if self.cfg.media_dir and Path(self.cfg.media_dir).exists():
            os.startfile(self.cfg.media_dir)  # type: ignore[attr-defined]

    def _clean_local_synced(self) -> None:
        if not self.cfg.media_dir or not Path(self.cfg.media_dir).is_dir():
            return
        stats = get_local_cache_stats(self.cfg.media_dir)
        if stats["files"] == 0:
            QMessageBox.information(self, "Đã sạch", "Không có file ảnh dự phòng nào cần dọn.")
            return
        reply = QMessageBox.question(
            self,
            "Dọn ảnh dự phòng trên máy",
            f"Xóa {stats['files']} file ({format_bytes(stats['bytes'])}) trong `_synced`, `_skipped`, `_staging`, `_late`?\n"
            f"(Ảnh đã upload lên Firebase Storage KHÔNG bị ảnh hưởng.)",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        f_cnt, b_cnt = clean_local_cache(self.cfg.media_dir)
        self.reload_local_views()
        QMessageBox.information(
            self, "Đã dọn", f"Đã giải phóng {f_cnt} file ({format_bytes(b_cnt)}) trên ổ cứng."
        )
