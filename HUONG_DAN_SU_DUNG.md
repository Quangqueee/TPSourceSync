# HƯỚNG DẪN CÀI ĐẶT & SỬ DỤNG TP SOURCE SYNC (v2.7.0)

**TP Source Sync** là ứng dụng Windows giúp tự động đồng bộ nguồn căn hộ từ **app TP Source trên LDPlayer 9** và **Google Sheets / file Excel (.xlsx)** lên hệ thống Website bất động sản (Firestore + Firebase Storage), kèm chống trùng đa lớp, nén ảnh WebP/JPEG song song và các công cụ quản trị dữ liệu.

---

## Yêu cầu hệ thống

- **Hệ điều hành:** Windows 10 / Windows 11 (64-bit).
- **Không cần cài Python** (bản `.zip` portable đã đóng gói sẵn mọi thư viện).
- **Internet ổn định** để đọc Google Sheets, tải ảnh Google Drive và đồng bộ lên Firebase.
- **LDPlayer 9** (chỉ bắt buộc nếu bạn dùng tính năng lấy nguồn từ app TP Source hoặc cập nhật SĐT từ TP Source; nếu chỉ dùng nguồn Google Sheets thì không cần LDPlayer).
- **Tài khoản Firebase & Website tương thích** của riêng bạn (có file khóa `serviceAccountKey.json`).

---

## Phần 1 — Cài đặt từ file `.zip` Portable

1. **Giải nén trọn bộ thư mục:**
   - Nhấp chuột phải vào file `.zip` nhận được → chọn **Extract All...** (hoặc dùng WinRAR / 7-Zip).
   - Giải nén vào đường dẫn ngắn, **không có dấu tiếng Việt** (khuyên dùng: `D:\TPSourceSync\`).
   - **Quan trọng:** Giữ nguyên toàn bộ cấu trúc bên trong thư mục (gồm `TPSourceSync.exe`, thư mục `_internal\`, các script shortcut và hướng dẫn). **Không** copy lẻ 1 mình file `TPSourceSync.exe` sang nơi khác vì sẽ thiếu thư viện chạy.
2. **Tạo lối tắt ngoài Desktop & Start Menu (tùy chọn nhưng nên làm):**
   - Nhấp đúp file `Tao-Shortcut-Desktop.bat` nằm trong thư mục vừa giải nén.
   - Mở biểu tượng **TP Source Sync** trên màn hình Desktop (hoặc mở trực tiếp `TPSourceSync.exe`).
3. **Nếu Windows hiện cảnh báo "Windows protected your PC" (SmartScreen):**
   - Bấm **`More info`** → chọn **`Run anyway`** (do ứng dụng nội bộ chưa ký chứng chỉ thương mại của Microsoft).
4. **Nơi lưu cấu hình & lịch sử trên máy:**
   - Tool tự lưu cấu hình (`config.json`) và bộ nhớ chống trùng cục bộ (`history.db`) tại `%APPDATA%\TPSourceSync\`. Bạn có thể cập nhật bản mới sau này mà không bị mất lịch sử đã quét.

---

## Phần 2 — Cấu hình lần đầu sang Firebase & Website riêng của bạn

Để tool ghi dữ liệu vào hệ thống của bạn, thực hiện 1 lần duy nhất như sau:

### Bước 1: Lấy file `serviceAccountKey.json` từ Firebase Console
1. Đăng nhập [Firebase Console](https://console.firebase.google.com/) → mở đúng Project Firebase của Website bạn.
2. Bấm biểu tượng bánh răng **⚙ Project Settings** → chuyển sang tab **Service accounts**.
3. Chọn **Firebase Admin SDK** → bấm **`Generate new private key`** → lưu file `.json` về máy (nên đổi tên thành `serviceAccountKey.json`).
   - *Bảo mật:* File này chứa quyền quản trị Firebase. Tuyệt đối không gửi lên nhóm chat công khai hoặc đẩy lên GitHub.
   - *Mẹo nhanh:* Nếu đặt `serviceAccountKey.json` nằm cạnh `TPSourceSync.exe` (hoặc chọn từ tab Cài đặt), tool sẽ tự nhận diện.

### Bước 2: Điền thông tin kết nối trong Tab `⚙ Cài đặt`
Mở tool → chọn tab **`⚙ Cài đặt`** → **Mục `1. Kết nối Firebase & Website`**:
1. **File `serviceAccountKey.json`:** bấm **`Chọn file...`** và trỏ tới file JSON vừa tải về.
2. **Firebase Storage Bucket:** hệ thống tự gợi ý dạng `<project-id>.firebasestorage.app` (nếu project bạn dùng đuôi `.appspot.com`, hãy sửa lại đúng tên bucket trong Firebase Storage).
3. **URL Website (mở duyệt):** nhập địa chỉ website của bạn (VD: `https://tenmiencuaban.com` hoặc `http://localhost:9002`).
4. **Đường dẫn Admin bí mật:** nhập phần đường dẫn trang quản trị trên website (VD: `admin` hoặc chuỗi bí mật tương ứng `NEXT_PUBLIC_ADMIN_SECRET_PATH` trên web của bạn).
5. **Revalidate Secret (tùy chọn):** nhập mã `REVALIDATE_SECRET` nếu website hỗ trợ API `/api/revalidate` để làm mới cache tức thì sau khi đăng căn, Push lên đầu hoặc cập nhật SĐT.
6. Bấm **`Test Firebase`** → thấy thông báo kết nối thành công → kéo xuống dưới bấm **`💾 Lưu cài đặt`**.

> **Lưu ý về cấu trúc Firestore:** Tool làm việc với các collection chuẩn `apartments`, `apartment_draft_inbox`, `listingCounters/apartments` (cấp mã `HR-xxxxxx`) và `landlordContacts`.

---

## Phần 3 — Cài đặt & kết nối LDPlayer 9 (nếu dùng nguồn app TP Source)

Nếu chỉ đồng bộ từ Google Sheets, bạn có thể bỏ qua phần này.

1. **Bật Debug ADB trên LDPlayer 9:**
   - Mở **LDPlayer 9** → bấm biểu tượng bánh răng **Cài đặt** → vào **Mục khác** → mục **Debug ADB** chọn **`Bật kết nối local`** → bấm **Lưu cài đặt** và khởi động lại LDPlayer.
2. **Kiểm tra cấu hình tại Tab `⚙ Cài đặt` → Mục `2. LDPlayer 9 (ADB) & Thư mục nhận ảnh`:**
   - **Đường dẫn `adb.exe`:** bấm **`Tự tìm`** hoặc **`Chọn...`** để trỏ tới `adb.exe` trong thư mục cài LDPlayer 9.
   - **Thiết bị ADB:** để trống để tool tự chọn, hoặc bấm **`Quét thiết bị`** nếu mở nhiều giả lập cùng lúc.
   - **Thư mục ảnh (Shared Pictures):** chọn đúng thư mục chia sẻ ảnh giữa Windows và LDPlayer (mặc định tool tự đọc từ cấu hình LDPlayer hoặc dùng `D:\Nguon_Hang`).
   - Bấm **`💾 Lưu cài đặt`** nếu có thay đổi.

### Kiểm tra 4 nhãn trạng thái góc trên bên phải
Bất kỳ lúc nào bạn có thể bấm **`↻ Kiểm tra`** để xem tình trạng kết nối:
- **`ADB: ...`** (xanh): đã kết nối được LDPlayer 9.
- **`TP Source: Sẵn sàng`** (xanh): app TP Source đang mở trên màn hình giả lập.
- **`Firebase: <project-id>`** (xanh): đã kết nối đúng database & Storage của bạn.
- **`Storage: ... / 20 GB`**: dung lượng ảnh nháp đang chiếm trên Firebase Storage.

---

## Phần 4 — Sử dụng Tab 1: `⚡ Đồng bộ LDPlayer`

### 1. Chuẩn bị trên LDPlayer 9
- Mở app **TP Source** và để ở màn hình **Danh sách căn hộ** (hoặc mở sẵn **Chi tiết 1 căn** nếu chỉ muốn lấy 1 căn).
- **Quan trọng:** Trong lúc tool đang chạy quét LDPlayer, **không copy văn bản khác trên Windows** vì tool sử dụng clipboard dùng chung với LDPlayer để lấy tin thô.

### 2. Thiết lập bộ lọc & chạy
1. **Chế độ & Số lượng:** chọn *Tự cuộn danh sách TP Source* (hoặc *Chỉ 1 căn đang mở chi tiết*), đặt `Số căn mới tối đa` và `Dừng sau N căn trùng` (VD `10` để tự dừng khi gặp 10 căn trùng liên tiếp).
2. **Khoảng ngày đăng tải:** tích **`Lọc căn trên app TP Source theo khoảng ngày`**, chọn `Từ – Đến` hoặc bấm nhanh `Hôm nay`, `Hôm qua`, `3 ngày`, `7 ngày`, `30 ngày`.
   - Khuyên giữ bật **`Tự lấy ngày xác nhận theo ngày đăng TP Source`** để website hiển thị đúng hạn `Đang trống` (30 ngày kể từ mốc xác nhận).
3. **Lọc Quận, Loại phòng & Giá:** chọn Tab app (`CHDV`, `8s`, `Yêu thích`, hoặc `Giữ nguyên trên app`), chọn các Quận / Loại phòng / khoảng Giá, bật **`Tự bấm nút Bộ lọc gốc góc trên phải app TP Source`** để tool tự áp dụng bộ lọc ngay trên app.
4. Bấm **`▶ Bắt đầu đồng bộ`**. Trong quá trình chạy có thể dùng **`⏸ Tạm dừng`**, **`■ Dừng an toàn`**, hoặc tích **`Chạy thử (Dry-run)`** để kiểm tra trước mà không ghi dữ liệu.

### 3. Cơ chế xử lý tự động
- **Chống trùng 3 lớp:** kiểm tra SQLite local → Hộp thư nháp → kho căn live trên web (theo **Mã nguồn nội bộ** và số phòng để không nhầm các phòng khác nhau trong cùng tòa nhà).
- **Nhận diện trùng ảnh 3 lớp (UUID + SHA-256 + dHash):** nếu trùng **≥ 3 ảnh** với căn tool đã từng quét, mặc định tool **không tải ảnh trùng lên Storage (0 MB)** mà gửi thẻ sang tab **Gợi ý Push** trong Hộp thư nháp trên web để bạn duyệt 1-click.
- **Tự động làm sạch dữ liệu & nén ảnh:** ẩn số nhà nhạy cảm ở tiêu đề công khai, bỏ SĐT chủ nhà khỏi mô tả thô, chuẩn hóa SĐT liên hệ, nén ảnh sang **WebP** (mặc định) và upload song song lên Firebase Storage.

---

## Phần 5 — Sử dụng Tab 2: `📊 Google Sheets`

Tab này dùng để đồng bộ hàng loạt căn hộ từ bảng tính Google Sheets (kèm link thư mục/file ảnh Google Drive) lên Website với tốc độ cao (tải ảnh đa luồng, tải trước căn kế tiếp, upload song song).

### 1. Dùng File mẫu để áp dụng nhanh cho nhiều link Google Sheets khác nhau
1. Trên thanh trên cùng của tab **`📊 Google Sheets`**, bấm **`📄 File mẫu`**.
2. Chọn nơi lưu file **`Mau_Google_Sheets_TPSourceSync.xlsx`**.
3. File mẫu gồm 3 tab:
   - **`Cầu Giấy`** & **`Nam Từ Liêm`**: các cột chuẩn (`Mã hàng`, `Dự Án`, `Tòa`, `Tầng`, `Số căn hộ`, `Phòng ngủ`, `Vệ sinh`, `Diện tích (m2)`, `Option`, `Giá (VND)`, `Giá ($)`, `Hoa hồng`, `HD`, `Ngày check`, `TT`, `Ảnh`, `Note`, `Trạng thái`) kèm dòng ví dụ.
   - **`Hướng dẫn`**: hướng dẫn nhanh ngay trong file (tool **tự động bỏ qua** tab này khi đọc).
4. **Áp dụng cho bảng tính mới:**
   - Nhập dữ liệu của bạn vào bản sao file mẫu (mỗi tab đặt tên là 1 **Quận**, hoặc nếu gộp chung 1 tab thì thêm cột **`Quận`**).
   - Cột **`Ảnh`** hỗ trợ: link thư mục Google Drive (`drive.google.com/drive/folders/...`), link 1 file Drive, link ảnh trực tiếp, hoặc chèn Hyperlink vào ô chữ.
   - Đưa file lên Google Drive / Google Sheets, bật chia sẻ **`Bất kỳ ai có đường liên kết đều có thể xem`** (thư mục ảnh Drive cũng cần bật quyền xem công khai tương tự).
   - **Xóa link mẫu cũ trong ô `Link Google Sheets`**, dán link Google Sheets của bạn vào (hoặc dán trực tiếp đường dẫn file `.xlsx` trên máy để đọc thử offline) → bấm **`📥 Tải & Đọc Sheet`**.

> **Hỗ trợ linh hoạt bảng tính có sẵn:** Ngoài file mẫu, tool có thể đọc nhiều mẫu Google Sheets khác nhau nhờ tự dò dòng tiêu đề trong 5 dòng đầu, nhận diện cột theo cả tiếng Việt/Anh và không bị lỗi khi đổi thứ tự cột.

### 2. Lọc theo khoảng ngày check & Chọn căn đồng bộ
1. **Cấu hình hàng 2:**
   - **Chế độ:** `📥 Gửi Hộp thư nháp (Duyệt trên Web)` (nên dùng để kiểm tra trước) hoặc `🌐 Đăng thẳng Website (Cấp mã HR)` (cấp thẳng mã `HR-xxxxxx` và đẩy live ngay).
   - **Lọc TT:** `Chỉ căn Trống`, `Trống + Chưa phân loại`, hoặc `Tất cả dòng`.
   - **Tỷ giá `$`:** dùng quy đổi nếu bảng tính ghi giá USD (VD `1100$`).
   - **SĐT mặc định:** SĐT hiển thị áp dụng cho các căn lấy từ Sheet.
   - **Ngày dự phòng:** ngày xác minh gán cho những dòng không có cột `Ngày check`.
2. **Đăng theo khoảng ngày check (hàng 3):**
   - Tích **`Lọc ngày check:`** rồi chọn **`Từ`** – **`Đến`**, hoặc bấm nhanh **`Hôm nay`**, **`3 ngày`**, **`7 ngày`**, **`30 ngày`**.
   - Chỉ các dòng có `Ngày check` nằm trong khoảng đã chọn mới hiển thị trên bảng và được phép đồng bộ (những dòng trống ngày hoặc ngoài khoảng sẽ tự động bỏ qua).
3. **Chọn Tab Quận & Tìm kiếm:** bật/tắt chip từng Quận, gõ từ khóa vào ô **`🔍 Tìm mã hàng, dự án, tòa...`** (hỗ trợ tìm nhiều điều kiện cách nhau bằng `/`).
4. **Kiểm tra & Chạy:**
   - Dùng các nút chọn nhanh: `☑ Chọn tất cả đang lọc`, `☐ Bỏ chọn tất cả`, `✨ Chỉ chọn căn chưa sync & có ảnh`.
   - Bấm **`👁 Xem chi tiết dòng đang chọn`** để kiểm tra nội dung trước khi đẩy, hoặc **nháy đúp** một dòng để mở nhanh thư mục ảnh Drive.
   - Nên tích **`Chạy thử (Dry-run)`** cho lần đầu chạy link mới, sau đó bỏ tích và bấm **`🚀 Bắt đầu đồng bộ (... căn)`**.

---

## Phần 6 — Các tab quản trị nâng cao

| Tab | Chức năng chính |
| :--- | :--- |
| **`📥 Hộp thư nháp & Xóa sạch`** | Tải và duyệt danh sách bản nháp (`Chờ duyệt`, `Đã đăng`, `Đã bỏ qua`), lọc căn **nghi trùng**; xem đối chiếu tin gốc; mở form duyệt trên web; xóa chọn lọc hoặc xóa trọn đợt (**DB + Ảnh**); xóa cả căn đã lỡ đăng nhầm (xác nhận nhập `XOA`). |
| **`📞 Cập nhật SĐT cũ`** | Quét Database tìm các căn đang trống hoặc dính SĐT mẫu/cũ, gom nhóm theo Mã nguồn, tự tìm lại trên app TP Source qua LDPlayer (có kiểm tra khớp địa chỉ tiếng Việt để tránh cập nhật nhầm), cập nhật hàng loạt và xuất báo cáo CSV. |
| **`🚀 Kiểm soát Web & Push`** | Tải kho căn đang live trên web, lọc các căn cũ hơn `3 / 7 / 14 / 30` ngày để **Push lên đầu web**; xem **Nhật ký Push**; **Hoàn tác SĐT** nếu cần; và **Kho tri thức tự học** (học từ các căn đã duyệt trên web, xuất `.jsonl`). |
| **`💾 Dung lượng & Lịch sử`** | **Quét Storage thực tế** & **Dọn ảnh mồ côi** trên Firebase; dọn thư mục ảnh tạm trên máy (`_synced`, `_skipped`, `_late`); **Rollback xóa sạch trọn đợt**; xem/xóa dòng trong bộ nhớ chống trùng SQLite để cho phép quét lại. |
| **`⚙ Cài đặt`** | Cấu hình kết nối Firebase/Web, LDPlayer/ADB, quy tắc làm sạch địa chỉ (có ô thử nhanh trực tiếp), định dạng WebP/JPEG & giới hạn Storage, chính sách Gợi ý Push/Vân tay ảnh 3 lớp, căn chỉnh tọa độ lướt/bấm LDPlayer và **Đồng bộ lại toàn bộ cache (Full Sync)**. |

---

## Phần 7 — Xử lý sự cố thường gặp

| Tình huống | Nguyên nhân & Cách xử lý |
| :--- | :--- |
| **Windows Defender chặn khi mở app** | Bấm **`More info`** → **`Run anyway`**. Nếu bị phần mềm diệt virus cách ly file trong `_internal`, hãy đưa thư mục cài đặt vào danh sách loại trừ (Exclusion). |
| **Báo `Firebase: Lỗi kết nối` hoặc `Chưa cấu hình`** | Vào **`⚙ Cài đặt` → Mục 1**, kiểm tra lại file `serviceAccountKey.json`, đúng tên **Storage Bucket**, rồi bấm **`Test Firebase`** và **`Lưu cài đặt`**. |
| **Google Sheets báo lỗi 403 / yêu cầu đăng nhập** | File Google Sheets chưa mở quyền xem công khai. Trên Google Sheets bấm **Chia sẻ** → đổi thành **"Bất kỳ ai có đường liên kết đều có thể xem"**. |
| **Bỏ qua nhiều dòng vì `Không tải được ảnh`** | Thư mục/file Google Drive đang để riêng tư hoặc link cột `Ảnh` bị sai định dạng. Mở thử link Drive ở trình duyệt ẩn danh để chắc chắn người có link xem được. |
| **Báo `ADB: Offline`** | Mở LDPlayer 9 → **Cài đặt** → **Mục khác** → **Debug ADB: Bật kết nối local** → Lưu và khởi động lại LDPlayer; sau đó bấm **`↻ Kiểm tra`** trên tool. |
| **Không copy được tin / bấm lệch căn trên LDPlayer** | Không copy/thao tác trên Windows khi tool đang chạy. Nếu đổi độ phân giải LDPlayer, vào **`⚙ Cài đặt` → Mục 6** bấm **`🎯 Kiểm tra tọa độ trực tiếp trên LDPlayer`** để căn chỉnh lại. |
| **Báo vượt giới hạn dung lượng Storage** | Vào tab **`📥 Hộp thư nháp & Xóa sạch`** dọn bản nháp cũ, vào **`💾 Dung lượng & Lịch sử`** bấm **`Dọn ảnh mồ côi`**, hoặc nâng giới hạn / bật **Không giới hạn** trong **`⚙ Cài đặt`**. |
| **Muốn đồng bộ lại căn đã từng quét** | Ở tab Google Sheets tích **`Quét lại cả căn đã sync trước đó`** (hoặc ở tab LDPlayer tích **`Bỏ qua lịch sử quét local`**), hoặc vào **`💾 Dung lượng & Lịch sử`** xóa riêng dòng đó trong SQLite. |

---

## Phần 8 — [Dành riêng cho bạn] Checklist đóng gói gửi đối tác

> Phần này chỉ dành cho người đóng gói (`build_exe.py`), **không** nằm trong file `HUONG_DAN_DOI_TAC.html` gửi kèm đối tác.

1. **Chạy kiểm tra & đóng gói bản sạch:**
   ```powershell
   python -m unittest tests.test_sheets_sync tests.test_core -v
   python build_exe.py
   ```
2. **Kiểm tra bảo mật trước khi copy vào gói gửi (rất quan trọng):**
   - Đảm bảo trong `dist\TPSourceSync\` **KHÔNG** có `serviceAccountKey.json`, `.env`, `.env.local`, hay file `config.json` / `history.db` cá nhân.
   - Lưu ý: nếu chưa nhập link Google Sheets mới, tab Google Sheets vẫn giữ link mặc định trong `core/config.py`; hãy nhắc đối tác thay link của họ (hoặc chỉnh sạch trong `config.py` trước khi build nếu không muốn đối tác thấy link mặc định).
3. **Copy các file hỗ trợ vào `dist\TPSourceSync\`:**
   - `Tao-Shortcut-Desktop.bat`
   - `install_shortcut.ps1` (đã hỗ trợ chạy trực tiếp khi nằm cạnh `TPSourceSync.exe`)
   - `HUONG_DAN_DOI_TAC.html` (hoặc xuất thêm PDF từ nút **In / Lưu PDF** trong file HTML này)
4. **Nén & test thử trước khi gửi:**
   - Nén toàn bộ thư mục `dist\TPSourceSync\` thành file `TPSourceSync-v2.7.0-Portable.zip`.
   - Giải nén thử sang 1 thư mục hoàn toàn mới (VD `C:\Temp\TestPartner\`), chạy thử `Tao-Shortcut-Desktop.bat` và mở `TPSourceSync.exe` kiểm tra giao diện & nút `📄 File mẫu` trước khi gửi cho đối tác.
