from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.adb_client import AdbClient
from core.config import AppConfig, detect_adb_path, detect_storage_bucket
from core.database import LocalDatabase
from core.firebase_client import FirebaseRestClient
from core.media_manager import backfill_local_media_fingerprints
from core.parser import format_iso_vn, sanitize_display_address, sanitize_exact_address


class _CacheSyncThread(QThread):
    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, sa_path: str, bucket: str, db: LocalDatabase, parent=None) -> None:
        super().__init__(parent)
        self._sa = sa_path
        self._bucket = bucket
        self._db = db

    def run(self) -> None:
        try:
            fb = FirebaseRestClient(self._sa, self._bucket)
            try:
                _live, lm = fb.sync_live_cache(self._db, force_full=True, limit=6000)
                _inb, im = fb.sync_inbox_cache(self._db, force_full=True, limit=1500)
                self.done.emit(
                    {
                        "live": lm["total"],
                        "inbox": im["total"],
                        "reads": fb.read_count,
                    }
                )
            finally:
                fb.close()
        except Exception as exc:
            self.failed.emit(str(exc))


class SettingsTab(QWidget):
    config_saved = pyqtSignal()

    def __init__(
        self,
        config: AppConfig,
        db: Optional[LocalDatabase] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config
        self.db = db
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(12)

        # Card 1: Kết nối Firebase & Website
        c_fb = QFrame()
        c_fb.setProperty("class", "Card")
        gf = QGridLayout(c_fb)
        gf.setContentsMargins(14, 12, 14, 12)
        gf.setSpacing(8)
        t1 = QLabel("1. Kết nối Firebase & Website Apartment01")
        t1.setProperty("class", "SectionTitle")
        gf.addWidget(t1, 0, 0, 1, 3)

        gf.addWidget(QLabel("File serviceAccountKey.json:"), 1, 0)
        self.sa_edit = QLineEdit()
        gf.addWidget(self.sa_edit, 1, 1)
        btn_sa = QPushButton("Chọn file...")
        btn_sa.clicked.connect(self._pick_sa)
        gf.addWidget(btn_sa, 1, 2)

        gf.addWidget(QLabel("Firebase Storage Bucket:"), 2, 0)
        self.bucket_edit = QLineEdit()
        gf.addWidget(self.bucket_edit, 2, 1)
        btn_test_fb = QPushButton("Test Firebase")
        btn_test_fb.clicked.connect(self._test_firebase)
        gf.addWidget(btn_test_fb, 2, 2)

        gf.addWidget(QLabel("URL Website (mở duyệt):"), 3, 0)
        self.web_url_edit = QLineEdit()
        self.web_url_edit.setPlaceholderText("http://localhost:9002 hoặc https://hanoiresidences.site")
        gf.addWidget(self.web_url_edit, 3, 1, 1, 2)

        gf.addWidget(QLabel("Đường dẫn Admin bí mật:"), 4, 0)
        self.admin_path_edit = QLineEdit()
        gf.addWidget(self.admin_path_edit, 4, 1, 1, 2)

        gf.addWidget(QLabel("Revalidate Secret (tùy chọn):"), 5, 0)
        self.rev_secret_edit = QLineEdit()
        self.rev_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.rev_secret_edit.setPlaceholderText("Tự động đọc từ .env nếu có (làm mới cache web sau khi Push)")
        gf.addWidget(self.rev_secret_edit, 5, 1, 1, 2)
        lay.addWidget(c_fb)

        # Card 2: LDPlayer 9 & Thư mục ảnh
        c_ld = QFrame()
        c_ld.setProperty("class", "Card")
        gl = QGridLayout(c_ld)
        gl.setContentsMargins(14, 12, 14, 12)
        gl.setSpacing(8)
        t2 = QLabel("2. LDPlayer 9 (ADB) & Thư mục nhận ảnh")
        t2.setProperty("class", "SectionTitle")
        gl.addWidget(t2, 0, 0, 1, 4)

        gl.addWidget(QLabel("Đường dẫn adb.exe:"), 1, 0)
        self.adb_edit = QLineEdit()
        gl.addWidget(self.adb_edit, 1, 1)
        btn_adb = QPushButton("Chọn...")
        btn_adb.clicked.connect(self._pick_adb)
        gl.addWidget(btn_adb, 1, 2)
        btn_auto_adb = QPushButton("Tự tìm")
        btn_auto_adb.clicked.connect(lambda: self.adb_edit.setText(detect_adb_path()))
        gl.addWidget(btn_auto_adb, 1, 3)

        gl.addWidget(QLabel("Thiết bị ADB (trống = tự chọn):"), 2, 0)
        self.serial_combo = QComboBox()
        self.serial_combo.setEditable(True)
        gl.addWidget(self.serial_combo, 2, 1, 1, 2)
        btn_scan_adb = QPushButton("Quét thiết bị")
        btn_scan_adb.clicked.connect(self._scan_adb)
        gl.addWidget(btn_scan_adb, 2, 3)

        gl.addWidget(QLabel("Thư mục ảnh (Shared Pictures):"), 3, 0)
        self.media_edit = QLineEdit()
        gl.addWidget(self.media_edit, 3, 1, 1, 2)
        btn_media = QPushButton("Chọn thư mục...")
        btn_media.clicked.connect(self._pick_media_dir)
        gl.addWidget(btn_media, 3, 3)

        gl.addWidget(QLabel("Sau khi upload ảnh:"), 4, 0)
        self.media_mode_combo = QComboBox()
        self.media_mode_combo.addItem("Chuyển sang _synced\\<đợt>\\<căn>\\ (Khuyên dùng)", "move")
        self.media_mode_combo.addItem("Giữ nguyên file trong thư mục gốc", "keep")
        self.media_mode_combo.addItem("Xóa file gốc trên máy sau khi upload", "delete")
        gl.addWidget(self.media_mode_combo, 4, 1, 1, 3)
        lay.addWidget(c_ld)

        # Card 3: Quy tắc chuẩn hóa địa chỉ & mô tả thô
        c_rules = QFrame()
        c_rules.setProperty("class", "Card")
        rl = QVBoxLayout(c_rules)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(6)
        t3 = QLabel("3. Quy tắc tự động làm sạch Địa chỉ & Mô tả thô")
        t3.setProperty("class", "SectionTitle")
        rl.addWidget(t3)

        self.cb_strip_house = QCheckBox("Xóa số nhà ở ô 'Địa chỉ hiển thị' (VD: số 5 ngõ 523 kim mã → Ngõ 523 Kim Mã)")
        self.cb_strip_ngach = QCheckBox("Ẩn luôn số ngách nếu có 'Ngõ' (VD: Số 12 ngách 25 ngõ 100 Xuân Thủy → Ngõ 100 Xuân Thủy)")
        self.cb_strip_addr_det = QCheckBox("Xóa dòng 'Địa chỉ full' trong ô 'Mô tả thô'")
        self.cb_strip_phone_det = QCheckBox("Xóa dòng SĐT chủ nhà (và SĐT lạc) trong ô 'Mô tả thô'")
        self.cb_keep_code_det = QCheckBox("Giữ lại dòng 'Mã Nguồn' trong ô 'Mô tả thô'")
        self.cb_room_in_addr = QCheckBox(
            "Kèm tên phòng (- P. 301) vào ô 'Địa chỉ chính xác' (mặc định TẮT — bỏ tên phòng & dạng phòng)"
        )
        for cb in (
            self.cb_strip_house,
            self.cb_strip_ngach,
            self.cb_strip_addr_det,
            self.cb_strip_phone_det,
            self.cb_keep_code_det,
            self.cb_room_in_addr,
        ):
            rl.addWidget(cb)
        self.cb_strip_house.toggled.connect(self._update_addr_preview)
        self.cb_strip_ngach.toggled.connect(self._update_addr_preview)

        test_row = QHBoxLayout()
        test_row.addWidget(QLabel("Thử nhanh địa chỉ:"))
        self.addr_test_in = QLineEdit("số 5 ngõ 523 kim mã - 2n1k - P.603")
        self.addr_test_in.textChanged.connect(self._update_addr_preview)
        self.addr_test_out = QLabel("Hiển thị: Ngõ 523 Kim Mã | Chính xác: số 5 ngõ 523 kim mã")
        self.addr_test_out.setWordWrap(True)
        self.addr_test_out.setStyleSheet("font-weight:700; color:#059669; padding-left:6px; font-size:12px;")
        test_row.addWidget(self.addr_test_in, 1)
        test_row.addWidget(self.addr_test_out, 2)
        rl.addLayout(test_row)
        lay.addWidget(c_rules)

        # Card 4: Chống trùng, nén ảnh & tốc độ
        c_perf = QFrame()
        c_perf.setProperty("class", "Card")
        gp = QGridLayout(c_perf)
        gp.setContentsMargins(14, 12, 14, 12)
        gp.setSpacing(8)
        t4 = QLabel("4. Chống trùng web, Dung lượng & Tốc độ tải ảnh")
        t4.setProperty("class", "SectionTitle")
        gp.addWidget(t4, 0, 0, 1, 4)

        gp.addWidget(QLabel("Khi trùng căn đã đăng trên web:"), 1, 0)
        self.dup_combo = QComboBox()
        self.dup_combo.addItem("Vẫn tải lên nháp & gắn cảnh báo trên web (Khuyên dùng)", "warn_only")
        self.dup_combo.addItem("Bỏ qua nếu trùng CAO với căn đã đăng", "skip_high")
        self.dup_combo.addItem("Bỏ qua MỌI căn nghi trùng (cao + trung bình)", "skip_any")
        gp.addWidget(self.dup_combo, 1, 1, 1, 3)

        gp.addWidget(QLabel("Giới hạn Storage mềm (MB):"), 2, 0)
        st_row = QHBoxLayout()
        self.max_storage_spin = QSpinBox()
        self.max_storage_spin.setRange(100, 512000)
        self.max_storage_spin.setSingleStep(1024)
        self.max_storage_spin.setSuffix(" MB")
        self.max_storage_spin.setToolTip("4608 MB = 4.5 GB · 20480 MB = 20 GB · 51200 MB = 50 GB. (Giới hạn thật do gói Firebase Blaze/Spark quyết định.)")
        self.cb_unlimited_storage = QCheckBox("Không giới hạn")
        self.cb_unlimited_storage.toggled.connect(lambda on: self.max_storage_spin.setEnabled(not on))
        st_row.addWidget(self.max_storage_spin, 1)
        st_row.addWidget(self.cb_unlimited_storage)
        gp.addLayout(st_row, 2, 1)

        gp.addWidget(QLabel("Số ảnh tối đa / căn:"), 2, 2)
        self.max_img_spin = QSpinBox()
        self.max_img_spin.setRange(1, 20)
        gp.addWidget(self.max_img_spin, 2, 3)

        gp.addWidget(QLabel("Định dạng nén ảnh:"), 3, 0)
        self.img_fmt_combo = QComboBox()
        self.img_fmt_combo.addItem("WebP — nhẹ hơn ~40% (Khuyên dùng)", "webp")
        self.img_fmt_combo.addItem("JPEG truyền thống", "jpeg")
        gp.addWidget(self.img_fmt_combo, 3, 1)

        gp.addWidget(QLabel("Cạnh ảnh tối đa (px):"), 3, 2)
        self.max_w_spin = QSpinBox()
        self.max_w_spin.setRange(800, 3840)
        self.max_w_spin.setSingleStep(160)
        gp.addWidget(self.max_w_spin, 3, 3)

        gp.addWidget(QLabel("Chất lượng WebP / JPEG:"), 4, 0)
        qrow = QHBoxLayout()
        self.webp_q_spin = QSpinBox()
        self.webp_q_spin.setRange(45, 95)
        self.webp_q_spin.setPrefix("WebP ")
        self.jpeg_q_spin = QSpinBox()
        self.jpeg_q_spin.setRange(50, 95)
        self.jpeg_q_spin.setPrefix("JPG ")
        qrow.addWidget(self.webp_q_spin)
        qrow.addWidget(self.jpeg_q_spin)
        gp.addLayout(qrow, 4, 1)

        gp.addWidget(QLabel("Nghỉ giữa 2 căn (ms):"), 4, 2)
        drow = QHBoxLayout()
        self.delay_min_spin = QSpinBox()
        self.delay_min_spin.setRange(500, 30000)
        self.delay_min_spin.setSingleStep(200)
        self.delay_max_spin = QSpinBox()
        self.delay_max_spin.setRange(800, 60000)
        self.delay_max_spin.setSingleStep(200)
        drow.addWidget(self.delay_min_spin)
        drow.addWidget(QLabel("–"))
        drow.addWidget(self.delay_max_spin)
        gp.addLayout(drow, 4, 3)

        gp.addWidget(QLabel("Timeout tải ảnh tối đa (giây):"), 5, 0)
        self.dl_timeout_spin = QDoubleSpinBox()
        self.dl_timeout_spin.setRange(10, 180)
        self.dl_timeout_spin.setSingleStep(5)
        gp.addWidget(self.dl_timeout_spin, 5, 1)

        gp.addWidget(QLabel("Chờ ổn định / cách ly trễ (giây):"), 5, 2)
        trow = QHBoxLayout()
        self.dl_settle_spin = QDoubleSpinBox()
        self.dl_settle_spin.setRange(2, 30)
        self.dl_settle_spin.setSingleStep(0.5)
        self.drain_spin = QDoubleSpinBox()
        self.drain_spin.setRange(0.5, 10)
        self.drain_spin.setSingleStep(0.2)
        trow.addWidget(self.dl_settle_spin)
        trow.addWidget(QLabel("/"))
        trow.addWidget(self.drain_spin)
        gp.addLayout(trow, 5, 3)

        self.cb_retry_dl = QCheckBox("Tự bấm tải lại 1 lần nếu chưa thấy ảnh nào về")
        self.cb_skip_no_img = QCheckBox("Bỏ qua (không lưu nháp) nếu căn không tải được ảnh")
        self.cb_dedup_inbox_room = QCheckBox("Chặn trùng sớm trong Hộp thư nháp theo (Mã nguồn + Phòng + Giá + DT)")
        self.cb_save_training = QCheckBox("Lưu mẫu tin thô vào Kho tri thức tự học (SQLite) để tự động hóa sau này")
        gp.addWidget(self.cb_retry_dl, 6, 0, 1, 2)
        gp.addWidget(self.cb_skip_no_img, 6, 2, 1, 2)
        gp.addWidget(self.cb_dedup_inbox_room, 7, 0, 1, 2)
        gp.addWidget(self.cb_save_training, 7, 2, 1, 2)
        lay.addWidget(c_perf)

        # Card 5: Gợi ý Push, Đồng bộ SĐT & Nhận diện trùng ảnh 3 lớp
        c_push = QFrame()
        c_push.setProperty("class", "Card")
        gpush = QGridLayout(c_push)
        gpush.setContentsMargins(14, 12, 14, 12)
        gpush.setSpacing(8)
        t5 = QLabel("5. Gợi ý Push, Cập nhật SĐT & Nhận diện ảnh 3 lớp (UUID + SHA-256 + dHash)")
        t5.setProperty("class", "SectionTitle")
        gpush.addWidget(t5, 0, 0, 1, 4)

        self.cb_backfill_phone = QCheckBox(
            "Tự điền 'Số liên hệ hiển thị' nếu căn trùng trên web đang TRỐNG (nếu khác số cũ -> hiện so sánh + nút 1-click trên web)"
        )
        self.cb_overwrite_phone = QCheckBox(
            "Tự động GHI ĐÈ SĐT mới kể cả khi căn cũ đã có số khác (tắt mặc định — luôn lưu backup để hoàn tác)"
        )
        self.cb_auto_push = QCheckBox(
            "Tự động Push lên đầu web KHÔNG cần duyệt tay (khuyên TẮT — để bạn tự quyết định trên web)"
        )
        self.cb_push_same_price = QCheckBox("Nếu bật tự Push: chỉ Push khi giá không đổi")
        gpush.addWidget(self.cb_backfill_phone, 1, 0, 1, 4)
        gpush.addWidget(self.cb_overwrite_phone, 2, 0, 1, 4)
        gpush.addWidget(self.cb_auto_push, 3, 0, 1, 4)
        gpush.addWidget(self.cb_push_same_price, 4, 0, 1, 4)

        gpush.addWidget(QLabel("Khi trùng ảnh với căn tool đã quét:"), 5, 0)
        self.img_dup_action_combo = QComboBox()
        self.img_dup_action_combo.addItem(
            "Không up lại ảnh — đẩy thẻ 'Gợi ý Push' (0 MB) sang web (Khuyên dùng)",
            "push_suggestion",
        )
        self.img_dup_action_combo.addItem(
            "Bỏ qua nếu trùng nháp chờ duyệt; gửi 'Gợi ý Push' nếu trùng căn live",
            "skip_pending_suggest_live",
        )
        self.img_dup_action_combo.addItem(
            "Vẫn up toàn bộ ảnh thành nháp mới + gắn nhãn cảnh báo",
            "upload_with_warning",
        )
        gpush.addWidget(self.img_dup_action_combo, 5, 1, 1, 3)

        gpush.addWidget(QLabel("Ngưỡng số ảnh trùng tối thiểu:"), 6, 0)
        self.img_dup_min_spin = QSpinBox()
        self.img_dup_min_spin.setRange(1, 20)
        self.img_dup_min_spin.setSuffix(" ảnh")
        gpush.addWidget(self.img_dup_min_spin, 6, 1)

        gpush.addWidget(QLabel("Độ lệch dHash thị giác (0–20):"), 6, 2)
        self.img_dhash_spin = QSpinBox()
        self.img_dhash_spin.setRange(0, 20)
        self.img_dhash_spin.setSuffix(" bits")
        self.img_dhash_spin.setToolTip("Mặc định 6/64 bits: nhận diện được ảnh bị nén lại / gửi qua Zalo mà ít báo nhầm.")
        gpush.addWidget(self.img_dhash_spin, 6, 3)

        gpush.addWidget(QLabel("Tin TP Source mới hơn ít nhất (giờ):"), 7, 0)
        self.push_min_age_spin = QSpinBox()
        self.push_min_age_spin.setRange(1, 720)
        self.push_min_age_spin.setSuffix(" giờ")
        gpush.addWidget(self.push_min_age_spin, 7, 1)

        gpush.addWidget(QLabel("Cooldown chống Push lặp (giờ):"), 7, 2)
        self.push_cooldown_spin = QSpinBox()
        self.push_cooldown_spin.setRange(1, 720)
        self.push_cooldown_spin.setSuffix(" giờ")
        gpush.addWidget(self.push_cooldown_spin, 7, 3)

        fp_row = QHBoxLayout()
        btn_backfill_fp = QPushButton("🖼  Nạp vân tay ảnh cũ từ D:\\Nguon_Hang\\_synced")
        btn_backfill_fp.clicked.connect(self._backfill_fingerprints)
        self.fp_count_lbl = QLabel("")
        self.fp_count_lbl.setProperty("class", "Muted")
        fp_row.addWidget(btn_backfill_fp)
        fp_row.addWidget(self.fp_count_lbl)
        fp_row.addStretch()
        gpush.addLayout(fp_row, 8, 0, 1, 4)
        lay.addWidget(c_push)

        # Card 6: Căn chỉnh thao tác lướt & tọa độ bấm thẻ (Calibration)
        c_cal = QFrame()
        c_cal.setProperty("class", "Card")
        gcal = QGridLayout(c_cal)
        gcal.setContentsMargins(14, 12, 14, 12)
        gcal.setSpacing(8)
        t6 = QLabel("6. Căn chỉnh thao tác lướt & tọa độ bấm thẻ (Calibration)")
        t6.setProperty("class", "SectionTitle")
        gcal.addWidget(t6, 0, 0, 1, 4)

        self.cb_auto_top = QCheckBox(
            "Tự cuộn về đầu danh sách khi bắt đầu chạy (tránh dừng sớm khi app đang cuộn dở ở tin cũ)"
        )
        self.cb_retry_mismatch = QCheckBox(
            "Tự căn giữa & thử bấm lại 1 lần nếu mở chưa khớp căn hộ"
        )
        gcal.addWidget(self.cb_auto_top, 1, 0, 1, 4)
        gcal.addWidget(self.cb_retry_mismatch, 2, 0, 1, 4)

        gcal.addWidget(QLabel("Tỉ lệ cuộn thường (màn hình):"), 3, 0)
        self.scroll_frac_spin = QDoubleSpinBox()
        self.scroll_frac_spin.setRange(0.25, 0.85)
        self.scroll_frac_spin.setSingleStep(0.03)
        self.scroll_frac_spin.setDecimals(2)
        self.scroll_frac_spin.setToolTip("Mặc định 0.56 (mỗi lần vuốt 56% chiều cao màn hình để không bỏ sót thẻ).")
        gcal.addWidget(self.scroll_frac_spin, 3, 1)

        gcal.addWidget(QLabel("Tỉ lệ cuộn nhanh tìm ngày:"), 3, 2)
        self.fast_scroll_frac_spin = QDoubleSpinBox()
        self.fast_scroll_frac_spin.setRange(0.40, 0.88)
        self.fast_scroll_frac_spin.setSingleStep(0.03)
        self.fast_scroll_frac_spin.setDecimals(2)
        self.fast_scroll_frac_spin.setToolTip("Dùng khi toàn bộ thẻ trên màn hình mới hơn ngày 'Đến' (VD: lướt nhanh từ 06/12 xuống 01/12).")
        gcal.addWidget(self.fast_scroll_frac_spin, 3, 3)

        gcal.addWidget(QLabel("Vị trí X khi bấm thẻ (%):"), 4, 0)
        self.tap_x_pct_spin = QSpinBox()
        self.tap_x_pct_spin.setRange(15, 90)
        self.tap_x_pct_spin.setSuffix(" %")
        self.tap_x_pct_spin.setToolTip("Mặc định 62% — bấm vào vùng chữ thông tin bên phải để tránh nút tim / ảnh nhỏ bên trái.")
        gcal.addWidget(self.tap_x_pct_spin, 4, 1)

        gcal.addWidget(QLabel("Độ lệch Y từ mép trên thẻ (px):"), 4, 2)
        self.tap_y_off_spin = QSpinBox()
        self.tap_y_off_spin.setRange(30, 260)
        self.tap_y_off_spin.setSingleStep(10)
        self.tap_y_off_spin.setSuffix(" px")
        self.tap_y_off_spin.setToolTip("Mặc định 90 px tính từ mép trên phần hiển thị của thẻ.")
        gcal.addWidget(self.tap_y_off_spin, 4, 3)

        gcal.addWidget(QLabel("Chờ ổn định sau khi cuộn (ms):"), 5, 0)
        self.scroll_settle_spin = QSpinBox()
        self.scroll_settle_spin.setRange(250, 3000)
        self.scroll_settle_spin.setSingleStep(50)
        self.scroll_settle_spin.setSuffix(" ms")
        gcal.addWidget(self.scroll_settle_spin, 5, 1)

        gcal.addWidget(QLabel("Số căn cũ liên tiếp để tự dừng:"), 5, 2)
        self.too_old_thresh_spin = QSpinBox()
        self.too_old_thresh_spin.setRange(1, 20)
        self.too_old_thresh_spin.setSuffix(" căn")
        self.too_old_thresh_spin.setToolTip("Mặc định 3 — tránh dừng nhầm nếu gặp 1 tin ghim/lệch ngày cũ xen giữa danh sách.")
        gcal.addWidget(self.too_old_thresh_spin, 5, 3)

        cal_btn_row = QHBoxLayout()
        btn_inspect_cal = QPushButton("🎯  Kiểm tra tọa độ trực tiếp trên LDPlayer")
        btn_inspect_cal.clicked.connect(self._inspect_ldplayer_calibration)
        btn_reset_cal = QPushButton("↩ Khôi phục mặc định")
        btn_reset_cal.clicked.connect(self._reset_calibration_defaults)
        cal_btn_row.addWidget(btn_inspect_cal)
        cal_btn_row.addWidget(btn_reset_cal)
        cal_btn_row.addStretch()
        gcal.addLayout(cal_btn_row, 6, 0, 1, 4)
        lay.addWidget(c_cal)

        # Card 6: Cache Local SQLite, Delta Sync & Tự điền phí (v2.4.0)
        c_cache = QFrame()
        c_cache.setProperty("class", "Card")
        gca = QGridLayout(c_cache)
        gca.setContentsMargins(14, 12, 14, 12)
        gca.setSpacing(8)
        t_cache = QLabel("6. Cache Local & Tiết kiệm Firebase Reads (v2.4)")
        t_cache.setProperty("class", "SectionTitle")
        gca.addWidget(t_cache, 0, 0, 1, 4)

        self.cb_delta_cache = QCheckBox(
            "Dùng cache SQLite local + Delta Sync (chỉ đọc căn mới/sửa — tiết kiệm >95% Firebase reads)"
        )
        gca.addWidget(self.cb_delta_cache, 1, 0, 1, 4)

        self.cb_auto_reload_inbox = QCheckBox(
            "Tự tải lại Hộp thư nháp từ Firebase sau mỗi đợt chạy (nên TẮT — mặc định cập nhật từ cache local 0 reads)"
        )
        gca.addWidget(self.cb_auto_reload_inbox, 2, 0, 1, 4)

        gca.addWidget(QLabel("Đối soát Full Cache định kỳ mỗi:"), 3, 0)
        self.cache_refresh_hours_spin = QSpinBox()
        self.cache_refresh_hours_spin.setRange(12, 720)
        self.cache_refresh_hours_spin.setSuffix(" giờ")
        self.cache_refresh_hours_spin.setToolTip("Mặc định 168 giờ (7 ngày) mới quét full lại 1 lần.")
        gca.addWidget(self.cache_refresh_hours_spin, 3, 1)

        self.btn_full_cache_sync = QPushButton("🔄  Đồng bộ lại toàn bộ cache (Full Sync)")
        self.btn_full_cache_sync.clicked.connect(self._force_full_cache_sync)
        gca.addWidget(self.btn_full_cache_sync, 3, 2, 1, 2)

        self.cache_status_lbl = QLabel("")
        self.cache_status_lbl.setWordWrap(True)
        self.cache_status_lbl.setStyleSheet(
            "font-size: 11px; color: #0f766e; background:#f0fdfa; border:1px solid #99f6e4; border-radius:6px; padding:6px 8px;"
        )
        gca.addWidget(self.cache_status_lbl, 4, 0, 1, 4)
        lay.addWidget(c_cache)
        self._cache_sync_thread: Optional[_CacheSyncThread] = None

        lay.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # Save bar
        bar = QHBoxLayout()
        bar.addStretch()
        btn_save = QPushButton("💾  Lưu cài đặt")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self.save_settings)
        bar.addWidget(btn_save)
        outer.addLayout(bar)

    def _populate(self) -> None:
        self.sa_edit.setText(self.cfg.service_account_path)
        self.bucket_edit.setText(self.cfg.storage_bucket)
        self.web_url_edit.setText(self.cfg.web_base_url)
        self.admin_path_edit.setText(self.cfg.web_admin_path)
        self.rev_secret_edit.setText(self.cfg.revalidate_secret)

        self.adb_edit.setText(self.cfg.adb_path)
        self.serial_combo.clear()
        self.serial_combo.addItem(self.cfg.device_serial)
        self.media_edit.setText(self.cfg.media_dir)
        idx_m = self.media_mode_combo.findData(self.cfg.media_mode)
        self.media_mode_combo.setCurrentIndex(max(0, idx_m))

        self.cb_strip_house.setChecked(self.cfg.strip_house_number)
        self.cb_strip_ngach.setChecked(self.cfg.strip_ngach_to_ngo)
        self.cb_strip_addr_det.setChecked(self.cfg.strip_address_in_details)
        self.cb_strip_phone_det.setChecked(self.cfg.strip_phone_in_details)
        self.cb_keep_code_det.setChecked(self.cfg.keep_source_code_in_details)
        self.cb_room_in_addr.setChecked(self.cfg.include_room_in_exact_address)

        idx_d = self.dup_combo.findData(self.cfg.duplicate_policy)
        self.dup_combo.setCurrentIndex(max(0, idx_d))
        is_unlim = int(self.cfg.max_storage_mb or 0) <= 0
        self.cb_unlimited_storage.setChecked(is_unlim)
        self.max_storage_spin.setValue(20480 if is_unlim else int(self.cfg.max_storage_mb))
        self.max_storage_spin.setEnabled(not is_unlim)
        self.max_img_spin.setValue(self.cfg.max_images)
        idx_fmt = self.img_fmt_combo.findData(self.cfg.image_format)
        self.img_fmt_combo.setCurrentIndex(max(0, idx_fmt))
        self.max_w_spin.setValue(self.cfg.max_image_width)
        self.webp_q_spin.setValue(self.cfg.webp_quality)
        self.jpeg_q_spin.setValue(self.cfg.jpeg_quality)
        self.delay_min_spin.setValue(self.cfg.delay_min_ms)
        self.delay_max_spin.setValue(self.cfg.delay_max_ms)
        self.dl_timeout_spin.setValue(self.cfg.download_timeout_s)
        self.dl_settle_spin.setValue(self.cfg.download_settle_s)
        self.drain_spin.setValue(self.cfg.drain_wait_s)
        self.cb_retry_dl.setChecked(self.cfg.retry_download_if_zero)
        self.cb_skip_no_img.setChecked(self.cfg.skip_if_no_images)
        self.cb_dedup_inbox_room.setChecked(self.cfg.dedup_inbox_by_room)
        self.cb_save_training.setChecked(self.cfg.save_training_samples)
        self.cb_backfill_phone.setChecked(self.cfg.auto_backfill_missing_phone)
        self.cb_overwrite_phone.setChecked(self.cfg.auto_overwrite_different_phone)
        self.cb_auto_push.setChecked(self.cfg.auto_push_on_dup)
        self.cb_push_same_price.setChecked(self.cfg.auto_push_only_same_price)
        idx_ida = self.img_dup_action_combo.findData(self.cfg.image_dup_action)
        self.img_dup_action_combo.setCurrentIndex(max(0, idx_ida))
        self.img_dup_min_spin.setValue(self.cfg.image_dup_min_matches)
        self.img_dhash_spin.setValue(self.cfg.image_dhash_max_dist)
        self.push_min_age_spin.setValue(self.cfg.auto_push_min_age_hours)
        self.push_cooldown_spin.setValue(self.cfg.auto_push_cooldown_hours)
        self._refresh_fp_label()

        self.cb_auto_top.setChecked(self.cfg.auto_scroll_to_top_on_start)
        self.cb_retry_mismatch.setChecked(self.cfg.retry_on_mismatch)
        self.scroll_frac_spin.setValue(self.cfg.scroll_fraction)
        self.fast_scroll_frac_spin.setValue(self.cfg.fast_scroll_fraction)
        self.tap_x_pct_spin.setValue(round(self.cfg.tap_x_ratio * 100))
        self.tap_y_off_spin.setValue(self.cfg.tap_y_offset)
        self.scroll_settle_spin.setValue(self.cfg.scroll_settle_ms)
        self.too_old_thresh_spin.setValue(self.cfg.too_old_stop_threshold)
        self.cb_delta_cache.setChecked(self.cfg.use_local_delta_cache)
        self.cb_auto_reload_inbox.setChecked(self.cfg.auto_reload_inbox_after_sync)
        self.cache_refresh_hours_spin.setValue(self.cfg.cache_full_refresh_hours)
        self.refresh_cache_label()
        self._update_addr_preview()

    def _update_addr_preview(self) -> None:
        raw = self.addr_test_in.text()
        disp = sanitize_display_address(
            raw,
            strip_house_number=self.cb_strip_house.isChecked(),
            strip_ngach_to_ngo=self.cb_strip_ngach.isChecked(),
        )
        exact = sanitize_exact_address(raw)
        self.addr_test_out.setText(f"Hiển thị: {disp or '—'}   |   Chính xác: {exact or '—'}")

    def refresh_cache_label(self) -> None:
        if self.db is None or not hasattr(self, "cache_status_lbl"):
            return
        try:
            s = self.db.get_cache_summary()
            live_t = format_iso_vn(s["live_synced_at"]) or "Chưa đồng bộ"
            inb_t = format_iso_vn(s["inbox_synced_at"]) or "Chưa đồng bộ"
            saved = int(s.get("reads_saved_total") or 0)
            self.cache_status_lbl.setText(
                f"📦 Cache local hiện có: {s['live_count']} căn live (đồng bộ: {live_t}) · "
                f"{s['inbox_count']} bản nháp (đồng bộ: {inb_t}) · "
                f"Ước tính đã tiết kiệm ~{saved:,} Firestore reads."
            )
        except Exception:
            self.cache_status_lbl.setText("")

    def _force_full_cache_sync(self) -> None:
        if self.db is None:
            return
        if self._cache_sync_thread and self._cache_sync_thread.isRunning():
            return
        sa = self.sa_edit.text().strip() or self.cfg.service_account_path
        bucket = self.bucket_edit.text().strip() or self.cfg.storage_bucket
        if not sa:
            QMessageBox.warning(self, "Thiếu Service Account", "Vui lòng chọn file serviceAccountKey.json trước.")
            return
        self.btn_full_cache_sync.setEnabled(False)
        self.btn_full_cache_sync.setText("⏳ Đang đồng bộ full...")
        th = _CacheSyncThread(sa, bucket, self.db, self)

        def _ok(res: dict) -> None:
            self.btn_full_cache_sync.setEnabled(True)
            self.btn_full_cache_sync.setText("🔄  Đồng bộ lại toàn bộ cache (Full Sync)")
            self.refresh_cache_label()
            QMessageBox.information(
                self,
                "Đã làm mới cache local",
                f"Đã lưu {res['live']} căn hộ live + {res['inbox']} bản nháp vào SQLite local "
                f"(~{res['reads']} reads). Từ các đợt chạy sau tool chỉ đọc phần thay đổi mới!",
            )

        def _err(msg: str) -> None:
            self.btn_full_cache_sync.setEnabled(True)
            self.btn_full_cache_sync.setText("🔄  Đồng bộ lại toàn bộ cache (Full Sync)")
            QMessageBox.critical(self, "Lỗi đồng bộ cache", msg)

        th.done.connect(_ok)
        th.failed.connect(_err)
        self._cache_sync_thread = th
        th.start()

    def _refresh_fp_label(self) -> None:
        if self.db is None:
            self.fp_count_lbl.setText("")
            return
        try:
            c = self.db.get_fingerprint_counts()
            self.fp_count_lbl.setText(f"Đang lưu: {c['images']} vân tay ảnh ({c['apartments']} căn)")
        except Exception:
            self.fp_count_lbl.setText("")

    def _backfill_fingerprints(self) -> None:
        if self.db is None:
            return
        media_dir = self.media_edit.text().strip() or self.cfg.media_dir
        try:
            apts, imgs = backfill_local_media_fingerprints(media_dir, self.db)
            self._refresh_fp_label()
            QMessageBox.information(
                self,
                "Đã nạp vân tay ảnh",
                f"Đã quét thư mục _synced và nạp thêm {imgs} ảnh từ {apts} căn hộ mới vào kho nhận diện 3 lớp.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi nạp vân tay ảnh", str(exc))

    def _reset_calibration_defaults(self) -> None:
        self.cb_auto_top.setChecked(True)
        self.cb_retry_mismatch.setChecked(True)
        self.scroll_frac_spin.setValue(0.56)
        self.fast_scroll_frac_spin.setValue(0.75)
        self.tap_x_pct_spin.setValue(62)
        self.tap_y_off_spin.setValue(90)
        self.scroll_settle_spin.setValue(850)
        self.too_old_thresh_spin.setValue(3)

    def _inspect_ldplayer_calibration(self) -> None:
        try:
            client = AdbClient(
                self.adb_edit.text().strip() or "adb",
                self.serial_combo.currentText().strip(),
            )
            info = client.inspect_viewport_calibration(
                tap_x_ratio=self.tap_x_pct_spin.value() / 100.0,
                tap_y_offset=self.tap_y_off_spin.value(),
            )
        except Exception as exc:
            QMessageBox.critical(self, "Không đọc được LDPlayer", str(exc))
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Kiểm tra tọa độ bấm trên LDPlayer")
        dlg.resize(820, 440)
        lay = QVBoxLayout(dlg)
        flt_txt = (
            f"Thấy ({info['filter_btn_pos'][0]}, {info['filter_btn_pos'][1]})"
            if info.get("filter_btn_pos")
            else "Đang ẩn (app đang cuộn xuống)"
        )
        screen_mode = "Màn hình CHI TIẾT" if info.get("is_detail_screen") else "Màn hình DANH SÁCH"
        summary = QLabel(
            f"<b>Thiết bị:</b> {info['serial']} · <b>Độ phân giải:</b> {info['width']}×{info['height']} · "
            f"<b>Trạng thái:</b> {screen_mode}<br>"
            f"<b>Khung ScrollView:</b> {info['scroll_bounds']} · <b>Nút Bộ lọc:</b> {flt_txt}<br>"
            f"<b>Tham số đang thử:</b> X = {self.tap_x_pct_spin.value()}% · Y lệch = {self.tap_y_off_spin.value()} px · "
            f"Tìm thấy <b>{len(info['cards'])}</b> thẻ căn hộ."
        )
        summary.setWordWrap(True)
        summary.setStyleSheet(
            "background:#ffffff; border:1px solid #e5e7eb; border-radius:8px; padding:10px;"
        )
        lay.addWidget(summary)

        tbl = QTableWidget(len(info["cards"]), 7)
        tbl.setHorizontalHeaderLabels(
            ["Mã nguồn", "Tiêu đề thẻ", "Phòng", "Ngày đăng", "Khung (bounds)", "Điểm bấm (X, Y)", "Trạng thái"]
        )
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for r, c in enumerate(info["cards"]):
            tbl.setItem(r, 0, QTableWidgetItem(c["source_code"]))
            tbl.setItem(r, 1, QTableWidgetItem(c["title"]))
            tbl.setItem(r, 2, QTableWidgetItem(c["room_name"]))
            tbl.setItem(r, 3, QTableWidgetItem(c["posted_at"]))
            tbl.setItem(r, 4, QTableWidgetItem(f"{c['bounds']} (h={c['visible_height']}px)"))
            pos_item = QTableWidgetItem(f"({c['tap_x']}, {c['tap_y']})")
            pos_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            tbl.setItem(r, 5, pos_item)
            st_item = QTableWidgetItem("✓ Sẵn sàng bấm" if c["tappable"] else "⏸ Chờ cuộn thêm")
            st_item.setForeground(
                Qt.GlobalColor.darkGreen if c["tappable"] else Qt.GlobalColor.darkGray
            )
            tbl.setItem(r, 6, st_item)
        tbl.resizeColumnsToContents()
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(tbl, 1)

        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(dlg.accept)
        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(btn_close)
        lay.addLayout(foot)
        dlg.exec()

    def _pick_sa(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn serviceAccountKey.json", self.sa_edit.text(), "JSON (*.json)"
        )
        if path:
            self.sa_edit.setText(path)
            self.bucket_edit.setText(detect_storage_bucket(path))

    def _pick_adb(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn adb.exe", self.adb_edit.text(), "Executable (*.exe)"
        )
        if path:
            self.adb_edit.setText(path)

    def _pick_media_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh LDPlayer", self.media_edit.text())
        if d:
            self.media_edit.setText(d)

    def _scan_adb(self) -> None:
        try:
            client = AdbClient(self.adb_edit.text().strip() or "adb")
            devs = client.list_devices()
            self.serial_combo.clear()
            self.serial_combo.addItem("")
            for d in devs:
                self.serial_combo.addItem(d)
            if devs:
                self.serial_combo.setCurrentText(devs[0])
                QMessageBox.information(self, "ADB", f"Tìm thấy thiết bị: {', '.join(devs)}")
            else:
                QMessageBox.warning(
                    self,
                    "ADB",
                    "Không thấy LDPlayer nào online.\nKiểm tra Debug ADB -> Bật kết nối local trong LDPlayer 9.",
                )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi ADB", str(exc))

    def _test_firebase(self) -> None:
        try:
            fb = FirebaseRestClient(self.sa_edit.text().strip(), self.bucket_edit.text().strip())
            try:
                info = fb.test_connection()
            finally:
                fb.close()
            QMessageBox.information(
                self,
                "Kết nối thành công",
                f"Project: {info['project_id']}\nBucket: {info['bucket']}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Kết nối Firebase thất bại", str(exc))

    def save_settings(self) -> None:
        self.cfg.service_account_path = self.sa_edit.text().strip()
        self.cfg.storage_bucket = self.bucket_edit.text().strip()
        self.cfg.web_base_url = self.web_url_edit.text().strip() or "http://localhost:9002"
        self.cfg.web_admin_path = self.admin_path_edit.text().strip().strip("/")
        self.cfg.revalidate_secret = self.rev_secret_edit.text().strip()
        self.cfg.adb_path = self.adb_edit.text().strip() or "adb"
        self.cfg.device_serial = self.serial_combo.currentText().strip()
        self.cfg.media_dir = self.media_edit.text().strip()
        self.cfg.media_mode = str(self.media_mode_combo.currentData() or "move")

        self.cfg.strip_house_number = self.cb_strip_house.isChecked()
        self.cfg.strip_ngach_to_ngo = self.cb_strip_ngach.isChecked()
        self.cfg.strip_address_in_details = self.cb_strip_addr_det.isChecked()
        self.cfg.strip_phone_in_details = self.cb_strip_phone_det.isChecked()
        self.cfg.keep_source_code_in_details = self.cb_keep_code_det.isChecked()
        self.cfg.include_room_in_exact_address = self.cb_room_in_addr.isChecked()

        self.cfg.duplicate_policy = str(self.dup_combo.currentData() or "warn_only")
        self.cfg.max_storage_mb = 0 if self.cb_unlimited_storage.isChecked() else self.max_storage_spin.value()
        self.cfg.max_images = self.max_img_spin.value()
        self.cfg.image_format = str(self.img_fmt_combo.currentData() or "webp")
        self.cfg.max_image_width = self.max_w_spin.value()
        self.cfg.webp_quality = self.webp_q_spin.value()
        self.cfg.jpeg_quality = self.jpeg_q_spin.value()
        self.cfg.delay_min_ms = self.delay_min_spin.value()
        self.cfg.delay_max_ms = max(self.cfg.delay_min_ms, self.delay_max_spin.value())
        self.cfg.download_timeout_s = float(self.dl_timeout_spin.value())
        self.cfg.download_settle_s = float(self.dl_settle_spin.value())
        self.cfg.drain_wait_s = float(self.drain_spin.value())
        self.cfg.retry_download_if_zero = self.cb_retry_dl.isChecked()
        self.cfg.skip_if_no_images = self.cb_skip_no_img.isChecked()
        self.cfg.dedup_inbox_by_room = self.cb_dedup_inbox_room.isChecked()
        self.cfg.save_training_samples = self.cb_save_training.isChecked()
        self.cfg.auto_backfill_missing_phone = self.cb_backfill_phone.isChecked()
        self.cfg.auto_overwrite_different_phone = self.cb_overwrite_phone.isChecked()
        self.cfg.auto_push_on_dup = self.cb_auto_push.isChecked()
        self.cfg.auto_push_only_same_price = self.cb_push_same_price.isChecked()
        self.cfg.image_dup_action = str(self.img_dup_action_combo.currentData() or "push_suggestion")
        self.cfg.image_dup_min_matches = self.img_dup_min_spin.value()
        self.cfg.image_dhash_max_dist = self.img_dhash_spin.value()
        self.cfg.auto_push_min_age_hours = self.push_min_age_spin.value()
        self.cfg.auto_push_cooldown_hours = self.push_cooldown_spin.value()

        self.cfg.auto_scroll_to_top_on_start = self.cb_auto_top.isChecked()
        self.cfg.retry_on_mismatch = self.cb_retry_mismatch.isChecked()
        self.cfg.scroll_fraction = round(float(self.scroll_frac_spin.value()), 2)
        self.cfg.fast_scroll_fraction = round(float(self.fast_scroll_frac_spin.value()), 2)
        self.cfg.tap_x_ratio = round(self.tap_x_pct_spin.value() / 100.0, 2)
        self.cfg.tap_y_offset = self.tap_y_off_spin.value()
        self.cfg.scroll_settle_ms = self.scroll_settle_spin.value()
        self.cfg.too_old_stop_threshold = self.too_old_thresh_spin.value()
        self.cfg.use_local_delta_cache = self.cb_delta_cache.isChecked()
        self.cfg.auto_reload_inbox_after_sync = self.cb_auto_reload_inbox.isChecked()
        self.cfg.apply_smart_fee_defaults = False
        self.cfg.cache_full_refresh_hours = self.cache_refresh_hours_spin.value()

        self.cfg.save()
        self.config_saved.emit()
        QMessageBox.information(self, "Đã lưu", "Đã lưu toàn bộ cài đặt thành công!")
