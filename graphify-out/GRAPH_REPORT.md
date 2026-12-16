# Graph Report - .  (2026-12-15)

## Corpus Check
- 36 files · ~76,742 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 709 nodes · 2011 edges · 19 communities
- Extraction: 90% EXTRACTED · 10% INFERRED · 0% AMBIGUOUS · INFERRED: 209 edges (avg confidence: 0.57)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- ADB Automation & UI Control
- Sync Worker & Phone Backfill
- Listing Parser & Fee Logic
- Local SQLite Database
- App Configuration & Media
- Firebase REST & Storage Client
- Main Window & Storage UI
- Duplicate Detection & Freshness
- Project Docs & Core Concepts
- Draft Inbox UI & Dialogs
- Phone Backfill UI Tab
- Sync Control UI Tab
- Web Push & Self-Learning UI
- Settings & Cache Sync UI
- PyInstaller Packaging Script
- Application Icon Assets

## God Nodes (most connected - your core abstractions)
1. `LocalDatabase` - 122 edges
2. `AdbClient` - 76 edges
3. `FirebaseRestClient` - 75 edges
4. `AppConfig` - 62 edges
5. `fold_vi()` - 50 edges
6. `PhoneBackfillTab` - 42 edges
7. `SyncTab` - 32 edges
8. `parse_tp_source_raw_text()` - 31 edges
9. `InboxTab` - 29 edges
10. `SyncWorker` - 28 edges

## Surprising Connections (you probably didn't know these)
- `Internal Source Code Deduplication` --semantically_similar_to--> `Three-Layer Deduplication`  [INFERRED] [semantically similar]
  HUONG_DAN_SU_DUNG.md → README.md
- `TP Source Sync User Guide` --semantically_similar_to--> `TP Source Sync (Windows Desktop App)`  [INFERRED] [semantically similar]
  HUONG_DAN_SU_DUNG.md → README.md
- `Three-Layer Image Fingerprint` --semantically_similar_to--> `Web Image Compression and SHA-256 Dedup`  [INFERRED] [semantically similar]
  HUONG_DAN_SU_DUNG.md → README.md
- `WebP Compression and 20 GB Soft Guard` --semantically_similar_to--> `Web Image Compression and SHA-256 Dedup`  [INFERRED] [semantically similar]
  HUONG_DAN_SU_DUNG.md → README.md
- `TestAddressSanitizer` --uses--> `AdbClient`  [INFERRED]
  tests/test_core.py → core/adb_client.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Apartment Ingestion and Sanitization Pipeline** — readme_staging_isolation, readme_clipboard_sentinel, readme_pillow_image_compression, readme_sensitive_field_sanitization, readme_three_layer_dedup [EXTRACTED 1.00]
- **Three-Layer Deduplication Architecture** — readme_sqlite_history, readme_apartment_draft_inbox, readme_apartments_collection, readme_three_layer_dedup [EXTRACTED 1.00]
- **Smart Push, Fingerprinting, and Delta Sync** — huong_dan_su_dung_auto_push, huong_dan_su_dung_three_layer_image_fingerprint, huong_dan_su_dung_sqlite_delta_sync, huong_dan_su_dung_phone_sync_backup [INFERRED 0.85]

## Communities (19 total, 0 thin omitted)

### Community 0 - "ADB Automation & UI Control"
Cohesion: 0.06
Nodes (42): AdbClient, _check_clip_matches_card(), force_refresh_clipboard(), get_clipboard_text(), is_sentinel(), _norm_token(), Any, Nhấn giữ điểm trống -> bấm 'Copy toàn bộ thông tin' -> đọc clipboard UTF-8 tức… (+34 more)

### Community 1 - "Sync Worker & Phone Backfill"
Cohesion: 0.05
Nodes (61): AppConfig, is_bare_room_or_floor_label(), ListCard, normalize_phone_list(), Trả về True khi tiêu đề trên thẻ danh sách TP Source thực chất chỉ là tên phòng…, Loại bỏ tên phòng, tầng (P.603, Phòng 301, Tầng 5) và dạng phòng (Studio, 1n1k,…, Làm sạch 'Địa chỉ chính xác' (ô nội bộ): - GIỮ NGUYÊN số nhà, ngách, ngõ, tên…, Trích tối đa 5 SĐT hợp lệ (8-15 chữ số), chuẩn hóa +84/84 -> 0..., khử trùng và… (+53 more)

### Community 2 - "Listing Parser & Fee Logic"
Cohesion: 0.06
Nodes (67): Đẩy căn hộ đã đăng trên web lên đầu trang (khớp 100% logic…, apply_smart_fee_defaults_dict(), build_dedupe_key(), compute_parse_confidence(), DetailElements, detect_apartment_category(), detect_feature_tags(), _detect_fee_unit() (+59 more)

### Community 3 - "Local SQLite Database"
Cohesion: 0.08
Nodes (8): Connection, LocalDatabase, _now_iso(), Any, Path, SQLite local: - `sync_batches`: lịch sử các đợt chạy - `scanned_items`: mọi căn…, Tổng hợp số liệu KPI bền vững từ SQLite theo mốc thời gian giờ Việt Nam…, Đối chiếu danh sách ảnh mới tải với kho vân tay ảnh TOOL đã quét (3 lớp): 1.…

### Community 4 - "App Configuration & Media"
Cohesion: 0.08
Nodes (49): detect_adb_path(), detect_admin_path(), detect_media_dir(), detect_revalidate_secret(), detect_service_account_path(), detect_storage_bucket(), get_app_data_dir(), get_config_path() (+41 more)

### Community 5 - "Firebase REST & Storage Client"
Cohesion: 0.10
Nodes (18): _b64url(), _doc_to_dict(), extract_storage_path_from_url(), FirebaseRestClient, _from_fs_value(), is_apartment_storage_path(), is_draft_storage_path(), Any (+10 more)

### Community 6 - "Main Window & Storage UI"
Cohesion: 0.07
Nodes (15): main(), QCloseEvent, QMainWindow, _HealthWorker, MainWindow, Any, QLabel, QThread (+7 more)

### Community 7 - "Duplicate Detection & Freshness"
Cohesion: 0.09
Nodes (24): _addr_tokens(), evaluate_auto_push_eligibility(), extract_live_room_tokens(), extract_room_tokens(), find_inbox_room_duplicate(), find_live_duplicates(), get_live_apartment_freshness(), normalize_source_code_key() (+16 more)

### Community 8 - "Project Docs & Core Concepts"
Cohesion: 0.07
Nodes (38): ADB Local Debug Connection, Native TP Source Filter Automation, Auto-Push and Push Suggestion, Availability Checked Tracking, Firebase quang-apartment, Staff Source Code Normalization, Landlord Phone Sync and History Backup, Web Cache Revalidation (REVALIDATE_SECRET) (+30 more)

### Community 9 - "Draft Inbox UI & Dialogs"
Cohesion: 0.12
Nodes (10): QDialog, QPushButton, _AsyncTask, _DraftDetailDialog, _extract_iso_date(), InboxTab, Any, QThread (+2 more)

### Community 10 - "Phone Backfill UI Tab"
Cohesion: 0.10
Nodes (5): PhoneBackfillTab, Any, QWidget, Tab quét Database tìm các căn hộ dính SĐT cũ/mẫu ('Chưa', 0355885851,…, Tải toàn bộ lịch sử kiểm tra SĐT (không thấy nhà, lệch ĐC, thiếu SĐT, lỗi, bỏ…

### Community 11 - "Sync Control UI Tab"
Cohesion: 0.14
Nodes (5): QFrame, _make_kpi(), QLabel, QWidget, SyncTab

### Community 12 - "Web Push & Self-Learning UI"
Cohesion: 0.12
Nodes (8): Any, QThread, QWidget, Học tự động từ 1 cặp (nháp gốc ↔ căn hộ user đã sửa & duyệt đăng): - Lưu…, Delta-sync các bản nháp đã được admin duyệt đăng trên web để học: - Tiết kiệm…, Tab kiểm soát các căn hộ đã đăng trên website, đẩy lên đầu (Push to top), xem…, _WebBgTask, WebPushAndLearningTab

### Community 13 - "Settings & Cache Sync UI"
Cohesion: 0.13
Nodes (4): _CacheSyncThread, QThread, QWidget, SettingsTab

### Community 14 - "PyInstaller Packaging Script"
Cohesion: 0.67
Nodes (3): build_exe(), generate_icon(), Tạo icon ứng dụng + đóng gói TPSourceSync.exe bằng PyInstaller.

### Community 15 - "Application Icon Assets"
Cohesion: 0.67
Nodes (3): TPSourceSync App Icon (gold house with 2x2 white windows and green sync badge on dark navy rounded square with gold border), Gold House / Apartment Emblem (pitched roof and 2x2 white window grid), Green Circular Sync Badge (white dual curved cycle arrows)

## Knowledge Gaps
- **12 isolated node(s):** `TP Source App`, `LDPlayer 9`, `Hanoi Residences (Apartment01)`, `Firestore apartment_draft_inbox`, `Firestore apartments Collection` (+7 more)
  These have ≤1 connection - possible missing edges or undocumented components.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `LocalDatabase` connect `Local SQLite Database` to `ADB Automation & UI Control`, `Sync Worker & Phone Backfill`, `Listing Parser & Fee Logic`, `App Configuration & Media`, `Firebase REST & Storage Client`, `Main Window & Storage UI`, `Duplicate Detection & Freshness`, `Draft Inbox UI & Dialogs`, `Phone Backfill UI Tab`, `Sync Control UI Tab`, `Web Push & Self-Learning UI`, `Settings & Cache Sync UI`?**
  _High betweenness centrality (0.230) - this node is a cross-community bridge._
- **Why does `AdbClient` connect `ADB Automation & UI Control` to `Sync Worker & Phone Backfill`, `Listing Parser & Fee Logic`, `App Configuration & Media`, `Main Window & Storage UI`, `Duplicate Detection & Freshness`, `Draft Inbox UI & Dialogs`, `Settings & Cache Sync UI`?**
  _High betweenness centrality (0.146) - this node is a cross-community bridge._
- **Why does `FirebaseRestClient` connect `Firebase REST & Storage Client` to `ADB Automation & UI Control`, `Sync Worker & Phone Backfill`, `Listing Parser & Fee Logic`, `Local SQLite Database`, `App Configuration & Media`, `Main Window & Storage UI`, `Duplicate Detection & Freshness`, `Draft Inbox UI & Dialogs`, `Phone Backfill UI Tab`, `Web Push & Self-Learning UI`, `Settings & Cache Sync UI`?**
  _High betweenness centrality (0.133) - this node is a cross-community bridge._
- **Are the 34 inferred relationships involving `LocalDatabase` (e.g. with `FirebaseRestClient` and `AddressComponents`) actually correct?**
  _`LocalDatabase` has 34 INFERRED edges - model-reasoned connections that need verification._
- **Are the 24 inferred relationships involving `AdbClient` (e.g. with `Bounds` and `AddressComponents`) actually correct?**
  _`AdbClient` has 24 INFERRED edges - model-reasoned connections that need verification._
- **Are the 27 inferred relationships involving `FirebaseRestClient` (e.g. with `LocalDatabase` and `AddressComponents`) actually correct?**
  _`FirebaseRestClient` has 27 INFERRED edges - model-reasoned connections that need verification._
- **Are the 33 inferred relationships involving `AppConfig` (e.g. with `AddressComponents` and `AddressMatchResult`) actually correct?**
  _`AppConfig` has 33 INFERRED edges - model-reasoned connections that need verification._