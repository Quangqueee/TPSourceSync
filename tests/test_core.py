from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import CURRENT_CONFIG_VERSION, AppConfig
from core.database import LocalDatabase
from core.duplicate_checker import (
    evaluate_auto_push_eligibility,
    find_inbox_room_duplicate,
    find_live_duplicates,
)
from core.media_manager import (
    compute_image_dhash,
    extract_canonical_media_name,
    hamming_distance_hex,
    optimize_staged_images,
)
from core.parser import (
    build_dedupe_key,
    compute_parse_confidence,
    detect_feature_tags,
    extract_fee_amount_vnd,
    extract_list_cards,
    extract_posted_date_iso,
    extract_service_breakdown,
    find_detail_screen_elements,
    find_filter_sheet_elements,
    find_list_header_elements,
    format_iso_vn,
    format_source_code,
    format_storage_limit_mb,
    is_bare_room_or_floor_label,
    is_date_in_range,
    is_same_fee_number,
    map_room_type,
    matches_slash_search,
    normalize_district,
    normalize_fee_snippet_key,
    normalize_phone_list,
    parse_list_card_content_desc,
    parse_price_to_millions,
    parse_tp_source_raw_text,
    sanitize_display_address,
    sanitize_exact_address,
    sanitize_raw_details,
)
from core.adb_client import AdbClient
from core.phone_backfill import (
    DEFAULT_STALE_PHONE_PATTERNS,
    build_apartment_search_keywords,
    build_phone_audit_plan,
    choose_exact_address_update,
    classify_source_code_for_lookup,
    export_phone_backfill_history_csv,
    export_phone_backfill_report_csv,
    extract_address_components,
    match_stale_phone,
    parse_stale_phone_patterns,
    pick_matching_search_card,
    rank_matching_search_cards,
    verify_address_match,
)
from core.sync_worker import SyncWorker


class TestAddressSanitizer(unittest.TestCase):
    def test_strip_house_number_before_ngo(self) -> None:
        cases = [
            ("số 5 ngõ 523 kim mã", "Ngõ 523 Kim Mã"),
            ("Số 5, ngõ 523 Kim Mã, Ba Đình", "Ngõ 523 Kim Mã, Ba Đình"),
            ("71 NGÕ 52 QUAN NHÂN", "Ngõ 52 Quan Nhân"),
            ("10 NGÕ 88/61 GIÁP NHỊ", "Ngõ 88/61 Giáp Nhị"),
            ("NGÕ 1194 ĐƯỜNG LÁNG", "Ngõ 1194 Đường Láng"),
            ("Số 12 ngách 25/3 ngõ 100 Xuân Thủy", "Ngõ 100 Xuân Thủy"),
            ("Ngõ 523 Kim Mã, số nhà 5", "Ngõ 523 Kim Mã"),
            ("Số 45A Phố Huế", "Phố Huế"),
            ("123 Nguyễn Trãi", "Nguyễn Trãi"),
            ("28B/14 Đê La Thành", "Ngõ 28B Đê La Thành"),
            ("88/61/? GIÁP NHỊ", "Ngõ 88/61 Giáp Nhị"),
            ("92/31/2D Nguyễn Khánh Toàn", "Ngõ 92/31 Nguyễn Khánh Toàn"),
            ("Số 92/31/2D Nguyễn Khánh Toàn", "Ngõ 92/31 Nguyễn Khánh Toàn"),
            ("Ngõ 92/31/2D Nguyễn Khánh Toàn", "Ngõ 92/31 Nguyễn Khánh Toàn"),
            ("32/18/5 Tô Ngọc Vân", "Ngõ 32/18 Tô Ngọc Vân"),
            ("466/? La Thành", "Ngõ 466 La Thành"),
            ("? NGÕ 184 HOÀNG QUỐC VIỆT", "Ngõ 184 Hoàng Quốc Việt"),
            ("P.301 - số 5 ngõ 523 kim mã", "Ngõ 523 Kim Mã"),
            ("Vinhomes Metropolis Liễu Giai", "Vinhomes Metropolis Liễu Giai"),
            ("Chung cư CT2A Gelexia Riverside", "Chung cư CT2A Gelexia Riverside"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(sanitize_display_address(raw), expected)

    def test_keep_ngach_when_disabled(self) -> None:
        self.assertEqual(
            sanitize_display_address(
                "Số 12 ngách 25/3 ngõ 100 Xuân Thủy",
                strip_ngach_to_ngo=False,
            ),
            "Ngách 25/3 ngõ 100 Xuân Thủy",
        )

    def test_strip_room_name_and_type_from_exact_and_display_address(self) -> None:
        exact_cases = [
            ("Số 5  ngõ 523 Kim Mã - P. 603", "603", "Số 5 ngõ 523 Kim Mã"),
            ("31 NGÕ 236 KHƯƠNG ĐÌNH - 2n1k - P.503", "503", "31 NGÕ 236 KHƯƠNG ĐÌNH"),
            ("94 YẾT KIÊU - P. Tầng 6", "Tầng 6", "94 YẾT KIÊU"),
            ("Studio - 123 Nguyễn Trãi - Tầng 4", "Tầng 4", "123 Nguyễn Trãi"),
            ("Số 45A Phố Huế (Duplex)", "", "Số 45A Phố Huế"),
            ("71 Ngõ 52 Quan Nhân, gác xép, Phòng 301", "301", "71 Ngõ 52 Quan Nhân"),
            ("25 Ngõ 184  Hoàng Quốc Việt - 1PN", "", "25 Ngõ 184 Hoàng Quốc Việt"),
            ("12 Đào Tấn [Penthouse] - 301,401", "301,401", "12 Đào Tấn"),
            ("Tầng 5, 88 Bùi Xương Trạch 2n1k", "Tầng 5", "88 Bùi Xương Trạch"),
        ]
        for raw, room, expected in exact_cases:
            with self.subTest(raw=raw):
                self.assertEqual(sanitize_exact_address(raw, room_name=room), expected)

        display_cases = [
            ("31 NGÕ 236 KHƯƠNG ĐÌNH - 2n1k - P.503", "Ngõ 236 Khương Đình"),
            ("Studio 28m2 - Số 5 ngõ 523 kim mã", "Ngõ 523 Kim Mã"),
            ("Số 45A Phố Huế (Duplex)", "Phố Huế"),
            ("123 Nguyễn Trãi - gác xép - Tầng 4", "Nguyễn Trãi"),
        ]
        for raw, expected in display_cases:
            with self.subTest(display=raw):
                self.assertEqual(sanitize_display_address(raw), expected)

    def test_bare_room_or_floor_label_detection(self) -> None:
        for lbl, rm in [
            ("503", "503"),
            ("302", "302"),
            ("402A", ""),
            ("301,401", "301, 401"),
            ("Tầng 5", "Tầng 5"),
            ("P.401", "401"),
            ("Phòng 603", ""),
            ("Tầng tum", ""),
            ("Studio", ""),
        ]:
            with self.subTest(true_case=lbl):
                self.assertTrue(is_bare_room_or_floor_label(lbl, rm))

        for street in [
            "Ngõ 1194 Đường Láng",
            "31 NGÕ 236 KHƯƠNG ĐÌNH",
            "94 YẾT KIÊU",
            "Phố Huế",
            "Vinhomes Smart City",
            "? NGÕ 184 HOÀNG QUỐC VIỆT",
        ]:
            with self.subTest(false_case=street):
                self.assertFalse(is_bare_room_or_floor_label(street, "503"))


class TestRawDetailsSanitizer(unittest.TestCase):
    def test_removes_address_and_phones_keeps_source_code_and_prices(self) -> None:
        raw = """Tên phòng: 503
Địa chỉ full: số 5 ngõ 523 kim mã
Loại căn hộ: gác xép
Thiết kế: 25 m²
Nội thất: Full đồ
Dịch vụ: \"\"\"Điện 4k5/số
Nước 35k/1 khối
mạng 100k/phòng
Dịch vụ khác: vệ sinh/điện chung, thang máy, rác 200.000/phòng
"
Giá phòng: 5.500.000 VND/tháng
Hoa hồng: 50%/12th
Lưu ý: Không nuôi chó, xem phòng gọi 0987.654.321"
Số điện thoại chủ nhà: 0912345678 / 0812442111
Mã Nguồn: BĐ0124"""
        cleaned = sanitize_raw_details(raw)
        self.assertNotIn("Địa chỉ full", cleaned)
        self.assertNotIn("523 kim mã", cleaned.lower())
        self.assertNotIn("Số điện thoại", cleaned)
        self.assertNotIn("0912345678", cleaned)
        self.assertNotIn("0812442111", cleaned)
        self.assertNotIn("0987.654.321", cleaned)
        self.assertNotIn('"""', cleaned)
        # Giữ nguyên giá tiền, phí dịch vụ & Mã Nguồn
        self.assertIn("5.500.000", cleaned)
        self.assertIn("200.000", cleaned)
        self.assertIn("Mã Nguồn: BĐ0124", cleaned)
        self.assertIn("Điện 4k5/số", cleaned)


class TestParserAndMultiPhone(unittest.TestCase):
    def test_multi_phone_serialization(self) -> None:
        self.assertEqual(
            normalize_phone_list("+84 912.345.678 / 0912345678, 081-244-2111; 0988777666"),
            "0912345678, 0812442111, 0988777666",
        )
        self.assertEqual(
            normalize_phone_list("0912345678 0987654321"),
            "0912345678, 0987654321",
        )
        # Tối đa 5 số khớp MultiPhoneInput
        six = "0900000001, 0900000002, 0900000003, 0900000004, 0900000005, 0900000006"
        self.assertEqual(len(normalize_phone_list(six).split(", ")), 5)

    def test_full_parse_mapping(self) -> None:
        card = parse_list_card_content_desc(
            "NGÕ 1194 ĐƯỜNG LÁNG\n7\n2n1k - 40 m²\n9.500.000\n50%/12th\nĐống Đa - ĐĐ0124\n301,401\n10:51 05/12/2026"
        )
        assert card is not None
        raw = """Tên phòng: 301,401
Địa chỉ full: Số 15 NGÕ 1194 ĐƯỜNG LÁNG
Loại căn hộ: 2n1k
Thiết kế: 40 m²
Nội thất: Full đồ
Dịch vụ: "Điện 4k/số
Nước 32k/ số
mạng 100k/phòng
Dịch vụ khác: vệ sinh, thang máy, rác 150.000/người
Giá phòng: 9.500.000 VND/tháng
Hoa hồng: 50%/12th
Lưu ý: K nhận pet, cọc 1 tháng, hợp đồng 6 tháng
Số điện thoại chủ nhà: 0912345678, 0987654321
Mã Nguồn: ĐĐ0124"""
        res = parse_tp_source_raw_text(raw, card, availability_checked_at="2026-12-06")
        apt = res["apartment"]
        self.assertEqual(apt["title"], "Ngõ 1194 Đường Láng")
        self.assertEqual(apt["address"], "Số 15 NGÕ 1194 ĐƯỜNG LÁNG")
        self.assertEqual(apt["roomName"], "301,401")
        # Nếu user chủ động bật include_room_in_exact_address=True thì vẫn gắn hậu tố P.
        res_with_room = parse_tp_source_raw_text(
            raw, card, include_room_in_exact_address=True, availability_checked_at="2026-12-06"
        )
        self.assertEqual(res_with_room["apartment"]["address"], "Số 15 NGÕ 1194 ĐƯỜNG LÁNG - P. 301,401")
        self.assertEqual(apt["sourceCode"], "ĐĐ0124")
        self.assertEqual(apt["landlordPhoneNumber"], "0912345678, 0987654321")
        self.assertEqual(apt["district"], "Đống Đa")
        self.assertEqual(apt["roomType"], "2n1k")
        self.assertEqual(apt["area"], 40.0)
        self.assertEqual(apt["price"], 9.5)
        # 4 trường chi phí tách riêng để rỗng (thông tin điện/nước/DV giữ nguyên trong `details`)
        self.assertEqual(apt["electricityFee"], "")
        self.assertEqual(apt["waterFee"], "")
        self.assertEqual(apt["internetFee"], "")
        self.assertEqual(apt["serviceFees"], "")
        self.assertEqual(apt["deposit"], "1 tháng tiền nhà")
        self.assertEqual(apt["minimumLease"], "1 năm")
        self.assertEqual(apt["availabilityCheckedAt"], "2026-12-06")
        self.assertEqual(apt["tags"], [])
        self.assertNotIn("Số 15 NGÕ 1194", apt["details"])
        self.assertNotIn("0912345678", apt["details"])
        self.assertIn("Mã Nguồn: ĐĐ0124", apt["details"])

        # Kể cả tin thô ghi 'Đặt cọc: 2 tháng' & 'Hợp đồng: 6 tháng' vẫn chuẩn hóa cố định 1 tháng & 1 năm
        raw_override = raw.replace(
            "Lưu ý: K nhận pet, cọc 1 tháng, hợp đồng 6 tháng",
            "Đặt cọc: 2 tháng\nHợp đồng tối thiểu: 6 tháng\nLưu ý: K nhận pet",
        )
        res_ovr = parse_tp_source_raw_text(
            raw_override,
            card,
            building_hint={"deposit": "2 tháng tiền nhà", "minimumLease": "6 tháng"},
        )
        self.assertEqual(res_ovr["apartment"]["deposit"], "1 tháng tiền nhà")
        self.assertEqual(res_ovr["apartment"]["minimumLease"], "1 năm")

    def test_date_range_filter(self) -> None:
        d_from = date(2026, 12, 3)
        d_to = date(2026, 12, 5)
        self.assertEqual(is_date_in_range("09:00 06/12/2026", d_from, d_to), "too_new")
        self.assertEqual(is_date_in_range("23:59 05/12/2026", d_from, d_to), "in_range")
        self.assertEqual(is_date_in_range("00:01 03/12/2026", d_from, d_to), "in_range")
        self.assertEqual(is_date_in_range("22:30 02/12/2026", d_from, d_to), "too_old")

    def test_xml_cards_and_detail_safe_points(self) -> None:
        list_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" text="" class="android.widget.ImageView" package="com.lionking.landapp"
                content-desc="504&#10;5&#10;gác xép - 25 m²&#10;6.200.000&#10;50%/12th&#10;Đống Đa - ĐĐ0124&#10;504&#10;10:52 05/12/2026"
                clickable="true" enabled="true" bounds="[0,72][1080,271]" />
          <node index="1" text="" class="android.widget.ImageView" package="com.lionking.landapp"
                content-desc="NGÕ 1194 ĐƯỜNG LÁNG&#10;7&#10;2n1k - 40 m²&#10;9.500.000&#10;50%/12th&#10;Đống Đa - ĐĐ0124&#10;301,401&#10;10:51 05/12/2026"
                clickable="true" enabled="true" bounds="[0,271][1080,1189]" />
        </hierarchy>"""
        cards = extract_list_cards(list_xml, 1920)
        self.assertEqual(len(cards), 2)
        self.assertFalse(cards[0].is_safely_tappable)
        self.assertTrue(cards[1].is_safely_tappable)
        self.assertNotEqual(cards[0].dedupe_key, cards[1].dedupe_key)

        det_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" text="" class="android.widget.Button" package="com.lionking.landapp" content-desc="Back" clickable="true" enabled="true" bounds="[12,84][156,228]" />
          <node index="3" text="" class="android.widget.Button" package="com.lionking.landapp" content-desc="Tải xuống media" clickable="true" enabled="true" bounds="[936,84][1080,228]" />
          <node index="1" text="" class="android.view.View" package="com.lionking.landapp" content-desc="Tên phòng&#10;Địa chỉ full" clickable="false" enabled="true" long-clickable="true" bounds="[48,1095][1032,1920]">
            <node index="0" text="301,401" class="android.view.View" package="com.lionking.landapp" content-desc="" clickable="false" enabled="true" bounds="[48,1167][234,1236]" />
          </node>
        </hierarchy>"""
        el = find_detail_screen_elements(det_xml)
        self.assertTrue(el.is_detail_screen)
        self.assertEqual(el.first_room_text, "301,401")
        for x, y in el.safe_long_press_points:
            self.assertFalse(48 <= x <= 234 and 1167 <= y <= 1236)

    def test_native_filter_header_and_sheet_parser(self) -> None:
        header_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="1" class="android.widget.EditText" package="com.lionking.landapp" clickable="true" bounds="[144,108][1080,252]">
            <node index="0" class="android.widget.Button" package="com.lionking.landapp" content-desc="Bộ lọc" clickable="true" bounds="[936,108][1080,252]" />
          </node>
          <node index="0" class="android.widget.Button" package="com.lionking.landapp" content-desc="CHDV" clickable="true" selected="true" bounds="[116,312][415,456]" />
          <node index="1" class="android.widget.Button" package="com.lionking.landapp" content-desc="8s" clickable="true" selected="false" bounds="[439,312][611,456]" />
          <node index="2" class="android.widget.Button" package="com.lionking.landapp" content-desc="Yêu thích" clickable="true" selected="false" bounds="[635,312][940,456]" />
        </hierarchy>"""
        hdr = find_list_header_elements(header_xml)
        self.assertIsNotNone(hdr.filter_btn)
        self.assertEqual((hdr.filter_btn.bounds.cx, hdr.filter_btn.bounds.cy), (1008, 180))
        self.assertTrue(hdr.tab_buttons["chdv"].selected)
        self.assertFalse(hdr.tab_buttons["8s"].selected)

        sheet_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" class="android.widget.ScrollView" package="com.lionking.landapp" scrollable="true" bounds="[0,288][1080,1920]">
            <node index="7" class="android.widget.Button" package="com.lionking.landapp" content-desc="Đống Đa" clickable="true" selected="true" bounds="[659,1218][923,1362]" />
            <node index="6" class="android.widget.Button" package="com.lionking.landapp" content-desc="Studio" clickable="true" selected="false" bounds="[48,900][273,1044]" />
            <node index="16" class="android.widget.EditText" package="com.lionking.landapp" clickable="true" bounds="[48,1512][522,1680]" />
            <node index="17" class="android.widget.EditText" package="com.lionking.landapp" clickable="true" bounds="[558,1512][1032,1680]" />
            <node index="18" class="android.widget.Button" package="com.lionking.landapp" content-desc="Hủy" clickable="true" bounds="[515,1728][707,1872]" />
            <node index="19" class="android.widget.Button" package="com.lionking.landapp" content-desc="Áp dụng" clickable="true" bounds="[731,1728][1032,1872]" />
          </node>
        </hierarchy>"""
        sh = find_filter_sheet_elements(sheet_xml)
        self.assertTrue(sh.is_open)
        self.assertTrue(sh.district_buttons["Đống Đa"].selected)
        self.assertFalse(sh.room_buttons["Studio"].selected)
        self.assertIsNotNone(sh.price_from_box)
        self.assertIsNotNone(sh.price_to_box)
        self.assertIsNotNone(sh.apply_btn)

    def test_staff_source_code_card_and_hyphen_spacing(self) -> None:
        self.assertEqual(format_source_code("ĐĐ0124"), "ĐĐ0124")
        self.assertEqual(format_source_code("BĐ0042"), "BĐ0042")
        self.assertEqual(format_source_code("QUANG HUY-43"), "QUANG HUY - 43")
        self.assertEqual(format_source_code("QUANG HUY - 43"), "QUANG HUY - 43")
        self.assertEqual(format_source_code("QUANG HUY 35"), "QUANG HUY - 35")
        self.assertEqual(format_source_code("QUANG HUY"), "QUANG HUY - ")
        self.assertEqual(format_source_code("NHUNG KD1-55"), "NHUNG KD1 - 55")

        card = parse_list_card_content_desc(
            "? YẾT KIÊU\n9\n2n1k - 80 m²\n15.000.000\n50%/12th\nHoàn Kiếm - QUANG HUY-35\nTầng 6\n10:34 09/07/2026"
        )
        assert card is not None
        self.assertEqual(card.district, "Hoàn Kiếm")
        self.assertEqual(card.source_code, "QUANG HUY - 35")
        self.assertEqual(card.room_name, "Tầng 6")

        raw = """Tên phòng: Tầng 6
Địa chỉ full: 94 YẾT KIÊU
Loại căn hộ: 2n1k
Thiết kế: 80 m²
Nội thất: Full đồ
Dịch vụ: Điện 4k/số
Giá phòng: 15.000.000 VND/tháng
Hoa hồng: 50%/12th
Số điện thoại chủ nhà: 0971632632
Mã Nguồn: QUANG HUY 35"""
        parsed = parse_tp_source_raw_text(raw, None)
        apt = parsed["apartment"]
        self.assertEqual(apt["district"], "Hoàn Kiếm")
        self.assertEqual(apt["sourceCode"], "QUANG HUY - 35")
        self.assertIn("Mã Nguồn: QUANG HUY - 35", apt["details"])
        self.assertEqual(apt["title"], "Yết Kiêu")
        self.assertEqual(apt["address"], "94 YẾT KIÊU")
        self.assertEqual(apt["roomName"], "Tầng 6")

    def test_tags_price_room_district(self) -> None:
        self.assertEqual(detect_feature_tags("k nhận pet"), [])
        self.assertEqual(detect_feature_tags("nhận pet nhỏ, view hồ Tây"), ["pet_friendly", "lake_view"])
        self.assertEqual(parse_price_to_millions("6tr8"), 6.8)
        self.assertEqual(map_room_type("gác xép"), "duplex")
        self.assertEqual(normalize_district("", "HBT0012"), "Hai Bà Trưng")
        self.assertEqual(
            build_dedupe_key(source_code="ĐĐ0124", room_name="301,401", price=9.5, area=40, source_posted_at="10:51 05/12/2026"),
            build_dedupe_key(source_code="dd0124", room_name="301, 401", price=9.5, area=40.0, source_posted_at="10:51 05/12/2026"),
        )


class TestDuplicateDbAndMedia(unittest.TestCase):
    def test_live_duplicate_checker(self) -> None:
        live = [
            {
                "id": "apt-1",
                "publicNumber": 120,
                "sourceCode": "ĐĐ0124",
                "title": "Ngõ 1194 Đường Láng",
                "address": "Số 15 ngõ 1194 Đường Láng - P. 301",
                "district": "Đống Đa",
                "roomType": "2n1k",
                "price": 9.5,
                "area": 40,
            }
        ]
        # Cùng mã & cùng phòng 301 -> high
        m1 = find_live_duplicates(
            {"sourceCode": "DD0124", "roomName": "301", "district": "Đống Đa", "roomType": "2n1k", "price": 9.5, "area": 40},
            live,
        )
        self.assertEqual(len(m1), 1)
        self.assertEqual(m1[0]["confidence"], "high")

        # Cùng tòa nhưng phòng khác hoàn toàn, studio 6.2tr 25m² -> không báo trùng
        m2 = find_live_duplicates(
            {"sourceCode": "DD0124", "roomName": "504", "district": "Đống Đa", "roomType": "duplex", "price": 6.2, "area": 25},
            live,
        )
        self.assertEqual(m2, [])

    def test_sqlite_history_and_batch_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "test.db")
            db.start_batch("batch_1", "list", {"limit": 5})
            db.upsert_scanned(dedupe_key="tp_aaa", batch_id="batch_1", status="uploaded", source_code="DD01", room_name="301")
            self.assertTrue(db.is_scanned_done("tp_aaa"))
            db.mark_batch_rolled_back("batch_1", allow_rescan=True)
            self.assertFalse(db.is_scanned_done("tp_aaa"))

            db.upsert_scanned(dedupe_key="tp_bbb", batch_id="batch_2", status="uploaded", source_code="HM02")
            db.remove_scanned(["tp_bbb"], keep_ignored=True)
            self.assertTrue(db.is_scanned_done("tp_bbb"))

    def test_media_optimizer_dedup_and_resize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "a.png.png"
            p2 = Path(td) / "a_dup.png.png"
            p3 = Path(td) / "b.png"
            img1 = Image.new("RGBA", (2400, 1200), (200, 150, 50, 255))
            buf = io.BytesIO()
            img1.save(buf, format="PNG")
            raw = buf.getvalue()
            p1.write_bytes(raw)
            p2.write_bytes(raw)  # trùng byte y hệt
            Image.new("RGB", (800, 600), (30, 80, 150)).save(p3, format="PNG")

            out, truncated, failed = optimize_staged_images([p1, p2, p3], max_images=15, max_width=1920, jpeg_quality=82)
            self.assertEqual(len(out), 2)
            self.assertEqual(truncated, 0)
            self.assertEqual(failed, 0)
            self.assertEqual(out[0].width, 1920)
            self.assertEqual(out[1].width, 800)

    def test_auto_push_eligibility_and_ambiguity_guard(self) -> None:
        live = [
            {
                "id": "apt-1",
                "publicNumber": 38,
                "sourceCode": "BĐ0042",
                "title": "Ngõ 12 Đào Tấn",
                "address": "34 NGÕ 12 ĐÀO TẤN - P. 502",
                "district": "Ba Đình",
                "roomType": "1n1k",
                "price": 11.9,
                "area": 45.0,
                "createdAt": "2026-12-01T08:00:00Z",
                "updatedAt": "2026-12-01T08:00:00Z",
            }
        ]
        # Khớp đúng P.502 & BĐ0042 -> exactPushEligible = True
        matches = find_live_duplicates(
            {"sourceCode": "BĐ0042", "roomName": "502", "district": "Ba Đình", "roomType": "1n1k", "price": 11.9, "area": 45.0},
            live,
        )
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0]["exactPushEligible"])

        # TP Source đăng mới hơn (>12h), cùng giá -> đủ điều kiện Push
        ok, _reason, diff_h = evaluate_auto_push_eligibility(
            source_posted_at="10:00 05/12/2026",
            live_apt=matches[0],
            cand_price=11.9,
            only_same_price=True,
            min_age_hours=12,
        )
        self.assertTrue(ok)
        self.assertGreater(diff_h, 70)

        # Đổi giá -> không tự Push khi only_same_price=True
        ok_price, reason_price, _ = evaluate_auto_push_eligibility(
            source_posted_at="10:00 05/12/2026",
            live_apt=matches[0],
            cand_price=12.5,
            only_same_price=True,
            min_age_hours=12,
        )
        self.assertFalse(ok_price)
        self.assertIn("Giá thay đổi", reason_price)

        # Nếu có 2 căn trên web cùng mã nguồn & phòng giống hệt (mơ hồ) -> không tự Push
        live_ambig = [live[0], {**live[0], "id": "apt-2", "publicNumber": 39}]
        matches_ambig = find_live_duplicates(
            {"sourceCode": "BĐ0042", "roomName": "502", "district": "Ba Đình", "roomType": "1n1k", "price": 11.9, "area": 45.0},
            live_ambig,
        )
        self.assertFalse(matches_ambig[0]["exactPushEligible"])

    def test_inbox_room_dup_and_training_db(self) -> None:
        inbox = [
            {"id": "tp_old", "apartment": {"sourceCode": "ĐĐ0124", "roomName": "301,401", "price": 9.5, "area": 40.0}}
        ]
        hit = find_inbox_room_duplicate({"sourceCode": "DD0124", "roomName": "301", "price": 9.5, "area": 40.0}, inbox)
        self.assertIsNotNone(hit)
        miss = find_inbox_room_duplicate({"sourceCode": "DD0124", "roomName": "504", "price": 6.2, "area": 25.0}, inbox)
        self.assertIsNone(miss)

        score, missing = compute_parse_confidence({
            "sourceCode": "DD0124", "title": "Ngõ 1194 Đường Láng", "address": "15 Ngõ 1194",
            "district": "Đống Đa", "price": 9.5, "area": 40, "roomType": "2n1k",
            "landlordPhoneNumber": "0912345678", "deposit": "1 tháng tiền nhà", "minimumLease": "1 năm",
        })
        self.assertEqual(score, 100)
        self.assertEqual(missing, [])

        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "train.db")
            db.save_training_sample(
                sample_key="tp_1",
                draft_id="tp_1",
                source_code="DD0124",
                room_name="301",
                district="Đống Đa",
                raw_text="Mã Nguồn: ĐĐ0124",
                parsed_apartment={"title": "Ngõ 1194", "price": 9.5},
                parse_confidence=95,
                missing_fields=[],
            )
            db.attach_approved_feedback(
                sample_key="tp_1",
                approved_apartment_id="apt-99",
                approved_data={"title": "Ngõ 1194 Đường Láng", "price": 9.5},
                edited_fields=["title"],
            )
            jsonl_path = Path(td) / "out.jsonl"
            cnt = db.export_training_jsonl(jsonl_path)
            self.assertEqual(cnt, 1)
            self.assertIn("apt-99", jsonl_path.read_text(encoding="utf-8"))

    def test_detail_matches_card_for_bare_room_titles_and_mismatches(self) -> None:
        c_503 = parse_list_card_content_desc(
            "503\n6\n1n1k - 32 m²\n5.800.000\n50%/12th\nThanh Xuân - TX0370\n503\n15:10 04/12/2026"
        )
        assert c_503 is not None
        self.assertTrue(
            SyncWorker._detail_matches_card(
                SimpleNamespace(header_title="31 NGÕ 236 KHƯƠNG ĐÌNH", first_room_text="503"),
                c_503,
            )
        )
        # Mở nhầm phòng khác (502 thay vì 503) -> phải từ chối!
        self.assertFalse(
            SyncWorker._detail_matches_card(
                SimpleNamespace(header_title="31 NGÕ 236 KHƯƠNG ĐÌNH", first_room_text="502"),
                c_503,
            )
        )

        c_floor = parse_list_card_content_desc(
            "Tầng 5\n5\n2n1k - 45 m²\n7.500.000\n50%/12th\nThanh Xuân - TX0374\nTầng 5\n14:20 04/12/2026"
        )
        assert c_floor is not None
        self.assertTrue(
            SyncWorker._detail_matches_card(
                SimpleNamespace(header_title="NGÕ 362 BÙI XƯƠNG TRẠCH", first_room_text="Tầng 5"),
                c_floor,
            )
        )

        c_street = parse_list_card_content_desc(
            "NGÕ 1194 ĐƯỜNG LÁNG\n7\n2n1k - 40 m²\n9.500.000\n50%/12th\nĐống Đa - ĐĐ0124\n301,401\n10:51 05/12/2026"
        )
        assert c_street is not None
        # Header bị Flutter cắt đuôi '...' -> vẫn khớp!
        self.assertTrue(
            SyncWorker._detail_matches_card(
                SimpleNamespace(header_title="NGÕ 1194 ĐƯỜ...", first_room_text="301,401"),
                c_street,
            )
        )
        # Cùng số phòng nhưng mở nhầm đường khác -> phải từ chối!
        self.assertFalse(
            SyncWorker._detail_matches_card(
                SimpleNamespace(header_title="12 ĐÀO TẤN", first_room_text="301,401"),
                c_street,
            )
        )

    def test_config_v1_to_v2_migration_and_calibration_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            # Giả lập file config.json v2.1.0 cũ chưa có config_version và đang bật include_room_in_exact_address
            cfg_path.write_text(
                json.dumps({
                    "include_room_in_exact_address": True,
                    "auto_push_on_dup": True,
                    "duplicate_policy": "skip_high",
                    "max_storage_mb": 300,
                }),
                encoding="utf-8",
            )
            migrated = AppConfig.load(cfg_path)
            self.assertEqual(migrated.config_version, CURRENT_CONFIG_VERSION)
            self.assertFalse(migrated.include_room_in_exact_address)
            self.assertFalse(migrated.auto_push_on_dup)
            self.assertEqual(migrated.duplicate_policy, "warn_only")
            self.assertEqual(migrated.image_format, "webp")
            self.assertEqual(migrated.max_storage_mb, 20480)
            self.assertTrue(migrated.auto_backfill_missing_phone)

            # Nếu ở v3 user chủ động đặt Không giới hạn (0) & bật lại -> load lại KHÔNG bị ghi đè
            migrated.include_room_in_exact_address = True
            migrated.max_storage_mb = 0
            migrated.save(cfg_path)
            reloaded = AppConfig.load(cfg_path)
            self.assertTrue(reloaded.include_room_in_exact_address)
            self.assertEqual(reloaded.max_storage_mb, 0)
            self.assertEqual(format_storage_limit_mb(0), "Không giới hạn")
            self.assertEqual(format_storage_limit_mb(20480), "20 GB")

    def test_extract_list_cards_custom_tap_calibration(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="0" class="android.widget.ScrollView" package="com.lionking.landapp"
                scrollable="true" bounds="[0,72][1080,1920]">
            <node index="1" class="android.widget.ImageView" package="com.lionking.landapp"
                  content-desc="NGÕ 1194 ĐƯỜNG LÁNG&#10;7&#10;2n1k - 40 m²&#10;9.500.000&#10;50%/12th&#10;Đống Đa - ĐĐ0124&#10;301,401&#10;10:51 05/12/2026"
                  clickable="true" enabled="true" bounds="[0,300][1080,1100]" />
          </node>
        </hierarchy>"""
        cards = extract_list_cards(xml, 1920, tap_x_ratio=0.75, tap_y_offset=140)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].tap_x, 810)
        self.assertEqual(cards[0].tap_y, 440)

    def test_webp_compression_and_3_layer_image_fingerprints(self) -> None:
        self.assertEqual(
            extract_canonical_media_name("storage_2B854B25-3546-4795-9583-53F6272898B1 (1).png.png"),
            "2b854b25-3546-4795-9583-53f6272898b1",
        )
        # Tạo ảnh gradient có cấu trúc rõ để kiểm tra dHash ổn định khi nén/resize lại
        grad = Image.new("RGB", (320, 240))
        px = grad.load()
        for y in range(240):
            for x in range(320):
                px[x, y] = ((x * 255) // 320, (y * 255) // 240, ((x + y) * 127) // 560)
        h_orig = compute_image_dhash(grad)
        resized = grad.resize((160, 120), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=60)
        with Image.open(io.BytesIO(buf.getvalue())) as reloaded_img:
            h_recomp = compute_image_dhash(reloaded_img)
        self.assertLessEqual(hamming_distance_hex(h_orig, h_recomp), 4)

        with tempfile.TemporaryDirectory() as td:
            p_img = Path(td) / "test.png"
            grad.save(p_img, format="PNG")
            out_w, _, _ = optimize_staged_images([p_img], image_format="webp", webp_quality=78, max_width=1600)
            self.assertEqual(out_w[0].ext, "webp")
            self.assertEqual(out_w[0].content_type, "image/webp")
            out_j, _, _ = optimize_staged_images([p_img], image_format="jpeg", jpeg_quality=82, max_width=1600)
            self.assertEqual(out_j[0].ext, "jpg")

            db = LocalDatabase(Path(td) / "fp.db")
            db.save_media_fingerprints(
                dedupe_key="tp_old_1",
                draft_id="tp_old_1",
                source_code="BĐ0042",
                room_name="603",
                title="Ngõ 12 Đào Tấn",
                fingerprints=[
                    {"orig_name": "a.png", "canonical_name": "uuid-1", "sha256": "sha1", "dhash": "0123456789abcdef", "file_size": 100},
                    {"orig_name": "b.png", "canonical_name": "uuid-2", "sha256": "sha2", "dhash": "fedcba9876543210", "file_size": 100},
                    {"orig_name": "c.png", "canonical_name": "uuid-3", "sha256": "sha3", "dhash": h_orig, "file_size": 100},
                ],
            )
            db.link_fingerprint_apartment("tp_old_1", "live_apt_42")

            # Chỉ trùng 2 ảnh -> chưa đạt ngưỡng 3
            miss = db.find_image_fingerprint_matches(
                [
                    {"canonical_name": "uuid-1", "sha256": "x1", "dhash": ""},
                    {"canonical_name": "uuid-x", "sha256": "sha2", "dhash": ""},
                ],
                exclude_dedupe_key="tp_new_1",
                min_matches=3,
            )
            self.assertEqual(miss, [])

            # Trùng 3 ảnh qua CẢ 3 lớp (1 UUID + 1 SHA-256 + 1 dHash nén lại) -> khớp!
            hits = db.find_image_fingerprint_matches(
                [
                    {"canonical_name": "uuid-1", "sha256": "changed", "dhash": ""},
                    {"canonical_name": "renamed", "sha256": "sha2", "dhash": ""},
                    {"canonical_name": "zalo_copy", "sha256": "zalo_sha", "dhash": h_recomp},
                ],
                exclude_dedupe_key="tp_new_1",
                min_matches=3,
                max_dhash_dist=6,
            )
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["matched_count"], 3)
            self.assertEqual(hits[0]["apartment_id"], "live_apt_42")

    def test_kpi_persistence_phone_backup_feedback_and_slash_search(self) -> None:
        self.assertEqual(format_iso_vn("2026-12-06T17:06:24+00:00"), "00:06:24 07/12/2026")
        self.assertTrue(matches_slash_search("12 đào tấn", "12/34/5 Đào Tấn, Ba Đình"))
        self.assertTrue(matches_slash_search("12 đào tấn", "12/34Đào Tấn"))
        self.assertTrue(matches_slash_search("12 đào tấn", "Ngõ 12A/2 Đào Tấn"))
        self.assertTrue(matches_slash_search("12/34 đào tấn", "Số 12/34/56 Đào Tấn"))
        self.assertFalse(matches_slash_search("12 đào tấn", "120 Đào Tấn, Ba Đình"))

        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "kpi.db")
            db.start_batch("b1", "list", {})
            db.finish_batch(
                "b1",
                created_count=5,
                push_suggested_count=2,
                phone_updated_count=1,
                uploaded_images=40,
                uploaded_bytes=4_000_000,
                error_count=0,
            )
            k_today = db.get_kpi_stats("today")
            self.assertEqual(k_today["created"], 5)
            self.assertEqual(k_today["push_suggested"], 2)
            self.assertEqual(k_today["phone_updated"], 1)
            self.assertEqual(k_today["uploaded_images"], 40)

            log_id = db.record_phone_change(
                apartment_id="apt_1",
                public_number=42,
                source_code="BĐ0042",
                title="Ngõ 12 Đào Tấn",
                old_phone="",
                new_phone="0912345678",
                mode="auto_backfill_empty",
            )
            self.assertEqual(len(db.list_phone_changes()), 1)
            db.mark_phone_change_reverted(log_id)
            self.assertTrue(bool(db.list_phone_changes()[0]["reverted_at"]))

            db.save_dup_feedback(draft_id="d1", target_apartment_id="a1", source_code="TX1", decision="confirmed_dup_push", image_match_count=4)
            db.save_dup_feedback(draft_id="d2", target_apartment_id="a2", source_code="TX2", decision="confirmed_dup_phone", image_match_count=0)
            db.save_dup_feedback(draft_id="d3", target_apartment_id="a3", source_code="TX3", decision="false_positive_published", image_match_count=0)
            ls = db.get_learning_stats()
            self.assertEqual(ls["confirmed_dup"], 2)
            self.assertEqual(ls["false_positive"], 1)
            self.assertAlmostEqual(ls["precision_pct"], 66.7, places=1)


class TestV24SmartFeesAndDeltaCache(unittest.TestCase):
    def test_real_tp_source_fee_patterns_no_hardcoding(self) -> None:
        # 1. Inline dấu phẩy đơn giản
        f1 = extract_service_breakdown("Điện 5k, nước 150k/ng", apply_defaults=True)
        self.assertEqual(f1["electricityFee"], "5.000đ/số")
        self.assertEqual(f1["waterFee"], "150.000đ/người")
        self.assertEqual(f1["serviceFees"], "Đã bao gồm trong giá thuê")
        self.assertEqual(f1["internetFee"], "Đã bao gồm trong giá thuê")

        # 2. Lượng từ tự nhiên ('4k 1 số' KHÔNG được nhầm thành 4.100đ!)
        f2 = extract_service_breakdown(
            "điện 4k 1 số, nước 35k 1 m3, mạng 100k 1 phòng , dv chung giặt sấy 200k 1 người",
            apply_defaults=True,
        )
        self.assertEqual(f2["electricityFee"], "4.000đ/số")
        self.assertEqual(f2["waterFee"], "35.000đ/m³")
        self.assertEqual(f2["internetFee"], "100.000đ/phòng")
        self.assertEqual(f2["serviceFees"], "Dịch vụ: 200.000đ/người")

        # 3. Dấu chấm lạc '4.k/số' (TX0238)
        f3 = extract_service_breakdown("Điện 4.k/số", apply_defaults=False)
        self.assertEqual(f3["electricityFee"], "4.000đ/số")

        # 4. Viết gọn '3k9' + 'dvc 350k/p' -> internet thiếu tự điền 'Đã bao gồm trong phí dịch vụ'
        f4 = extract_service_breakdown("Điện 3k9, nước 28k, dvc 350k/p", apply_defaults=True)
        self.assertEqual(f4["electricityFee"], "3.900đ/số")
        self.assertEqual(f4["waterFee"], "28.000đ/m³")
        self.assertEqual(f4["serviceFees"], "Dịch vụ: 350.000đ/phòng")
        self.assertEqual(f4["internetFee"], "Đã bao gồm trong phí dịch vụ")

        # 5. Lỗi chính tả 'điên 4k' (HK0049)
        f5 = extract_service_breakdown("Dv 500k, điên 4k, nước 30k", apply_defaults=False)
        self.assertEqual(f5["electricityFee"], "4.000đ/số")
        self.assertEqual(f5["waterFee"], "30.000đ/m³")
        self.assertEqual(f5["serviceFees"], "Dịch vụ: 500.000đ/phòng")

        # 6. Dấu '-' dính liền + ngoặc đơn xuống dòng
        f6 = extract_service_breakdown(
            "Điện: 4000đ/số-Nước: 100.000đ/người-Wifi: 100.000đ/phòng-Dịch vụ chung (thang máy, vệ sinh ngoài, đổ rác\nđiện chung) = 100k/ng",
            apply_defaults=False,
        )
        self.assertEqual(f6["electricityFee"], "4.000đ/số")
        self.assertEqual(f6["waterFee"], "100.000đ/người")
        self.assertEqual(f6["internetFee"], "100.000đ/phòng")
        self.assertEqual(f6["serviceFees"], "Dịch vụ: 100.000đ/người")

        # 7. Gói dịch vụ combo (TH0186)
        f7 = extract_service_breakdown(
            "Điện 4k/số\n300k/1 người: Nước, mạng, vs tòa nhà, thu rác",
            apply_defaults=False,
        )
        self.assertEqual(f7["electricityFee"], "4.000đ/số")
        self.assertEqual(f7["serviceFees"], "Dịch vụ: 300.000đ/người")
        self.assertEqual(f7["waterFee"], "Đã bao gồm trong phí dịch vụ")
        self.assertEqual(f7["internetFee"], "Đã bao gồm trong phí dịch vụ")

        # 8. Dấu phẩy hàng nghìn + '/ 1 Số' + '100K/P' + giữ phụ phí xe/pet riêng
        f8 = extract_service_breakdown(
            "Điện 4,200 đ/1 Số\nNước 200,000 / 1 Người\nWifi 100K/P\nXe: 50k/xe\nPet: 200k/em",
            apply_defaults=False,
        )
        self.assertEqual(f8["electricityFee"], "4.200đ/số")
        self.assertEqual(f8["waterFee"], "200.000đ/người")
        self.assertEqual(f8["internetFee"], "100.000đ/phòng")
        self.assertIn("Gửi xe: 50.000đ/xe", f8["serviceFees"])
        self.assertIn("Pet: 200.000đ/em", f8["serviceFees"])

        # 9. Thiếu tiền điện -> TUYỆT ĐỐI KHÔNG tự đoán/hardcode
        f9 = extract_service_breakdown("Nước 100k/ng", apply_defaults=True)
        self.assertEqual(f9["electricityFee"], "")
        self.assertEqual(f9["waterFee"], "100.000đ/người")

        # 10. Viết tắt cọc '1c1', '2,3c1'
        f10 = extract_service_breakdown("Điện 4k", commission_text="50% 2,3c1, 100% TĐ 1c1")
        self.assertEqual(f10["deposit"], "1 tháng tiền nhà")

    def test_same_number_guard_and_learned_rules(self) -> None:
        self.assertEqual(extract_fee_amount_vnd("4k 1 số"), 4000)
        self.assertEqual(extract_fee_amount_vnd("3k9"), 3900)
        self.assertEqual(extract_fee_amount_vnd("4.500đ/số"), 4500)
        self.assertTrue(is_same_fee_number("4k/số", "4.000đ/kWh"))
        # Bảo vệ quan trọng: đổi giá thực tế 5k -> 4.500đ KHÔNG được học làm rule chung!
        self.assertFalse(is_same_fee_number("5k/số", "4.500đ/số"))

        rules = {
            ("electricityFee", normalize_fee_snippet_key("4k/số")): "4.000đ/kWh",
            ("electricityFee", normalize_fee_snippet_key("5k/số")): "4.500đ/số",  # bị chốt chặn!
        }
        r_ok = extract_service_breakdown("Điện 4k/số", learned_fee_rules=rules)
        self.assertEqual(r_ok["electricityFee"], "4.000đ/kWh")
        r_blocked = extract_service_breakdown("Điện 5k/số", learned_fee_rules=rules)
        self.assertEqual(r_blocked["electricityFee"], "5.000đ/số")

    def test_building_knowledge_only_fills_missing_and_posted_date_iso(self) -> None:
        self.assertEqual(extract_posted_date_iso("15:43 03/12/2026"), "2026-12-03")
        self.assertEqual(extract_posted_date_iso("05/12/2026"), "2026-12-05")
        self.assertEqual(extract_posted_date_iso(""), "")

        raw = """Tên phòng: 302
Địa chỉ full: 12 Đào Tấn
Loại căn hộ: Studio
Thiết kế: 30 m²
Dịch vụ: Nước 30k/m3
Giá phòng: 6.500.000 VND/tháng
Mã Nguồn: BĐ0999"""
        hint = {
            "electricityFee": "3.900đ/số",
            "waterFee": "999.000đ/người",  # KHÔNG được ghi đè vì tin thô đã có Nước 30k/m3!
            "district": "Ba Đình",
            "commission": "50%/12th",
        }
        res = parse_tp_source_raw_text(
            raw,
            availability_checked_at=extract_posted_date_iso("15:43 03/12/2026"),
            building_hint=hint,
        )
        apt = res["apartment"]
        self.assertEqual(apt["availabilityCheckedAt"], "2026-12-03")
        # 4 trường chi phí tách riêng đã ngừng dùng (giữ rỗng; ghi chú dịch vụ còn nguyên trong `details`)
        self.assertEqual(apt["electricityFee"], "")
        self.assertEqual(apt["waterFee"], "")
        self.assertIn("Nước 30k/m3", apt["details"])
        self.assertEqual(apt["district"], "Ba Đình")
        self.assertEqual(apt["commission"], "50%/12th")

    def test_sqlite_delta_cache_and_config_v4_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "delta.db")
            db.upsert_live_cache([
                {"id": "a1", "sourceCode": "TX001", "district": "Thanh Xuân", "price": 6.5, "imageUrls": ["u1", "u2"]},
                {"id": "a2", "sourceCode": "ĐĐ002", "district": "Đống Đa", "price": 8.0},
            ])
            self.assertEqual(db.get_live_cache_count(), 2)
            # Delta upsert ghi đè a1, thêm a3
            db.upsert_live_cache([
                {"id": "a1", "sourceCode": "TX001", "district": "Thanh Xuân", "price": 6.0},
                {"id": "a3", "sourceCode": "CG003", "district": "Cầu Giấy", "price": 7.5},
            ])
            self.assertEqual(db.get_live_cache_count(), 3)
            by_id = {x["id"]: x for x in db.get_all_live_cache()}
            self.assertEqual(by_id["a1"]["price"], 6.0)
            db.remove_live_cache("a2")
            self.assertEqual(db.get_live_cache_count(), 2)

            db.upsert_inbox_cache([
                {"id": "tp_1", "reviewStatus": "pending", "createdAt": "2026-12-07T10:00:00Z", "apartment": {"sourceCode": "TX001"}},
            ])
            self.assertTrue(db.has_inbox_cache_id("tp_1"))
            db.remove_inbox_cache(["tp_1"])
            self.assertFalse(db.has_inbox_cache_id("tp_1"))

            db.upsert_building_knowledge("BĐ0124", {"electricityFee": "3.800đ/số", "district": "Ba Đình"})
            bk = db.get_building_knowledge("bd 0124")
            assert bk is not None
            self.assertEqual(bk["electricityFee"], "3.800đ/số")

            db.record_fee_normalization_rule("electricityFee", "4k/so", "4.000đ/kWh")
            self.assertEqual(db.get_learned_fee_rules()[("electricityFee", "4k/so")], "4.000đ/kWh")

            cfg_path = Path(td) / "cfg_v3.json"
            cfg_path.write_text(json.dumps({"config_version": 3, "max_storage_mb": 0}), encoding="utf-8")
            cfg = AppConfig.load(cfg_path)
            self.assertEqual(cfg.config_version, CURRENT_CONFIG_VERSION)
            self.assertEqual(cfg.max_storage_mb, 0)  # không ghi đè lựa chọn v3
            self.assertEqual(cfg.max_images, 20)
            self.assertTrue(cfg.auto_verify_date_from_source)
            self.assertTrue(cfg.use_local_delta_cache)
            self.assertFalse(cfg.auto_reload_inbox_after_sync)
            self.assertTrue(cfg.apply_smart_fee_defaults)

            # v4 mặc định max_images=15 nâng lên 20, còn giá trị user tự chọn (vd 10) được giữ nguyên
            cfg_v4_def = Path(td) / "cfg_v4_def.json"
            cfg_v4_def.write_text(json.dumps({"config_version": 4, "max_images": 15}), encoding="utf-8")
            self.assertEqual(AppConfig.load(cfg_v4_def).max_images, 20)

            cfg_v4_custom = Path(td) / "cfg_v4_custom.json"
            cfg_v4_custom.write_text(json.dumps({"config_version": 4, "max_images": 10}), encoding="utf-8")
            self.assertEqual(AppConfig.load(cfg_v4_custom).max_images, 10)


class TestPhoneBackfillEngine(unittest.TestCase):
    def test_stale_phone_matching(self) -> None:
        kws, nums = parse_stale_phone_patterns(DEFAULT_STALE_PHONE_PATTERNS)
        self.assertEqual(kws, ["chua"])
        self.assertEqual(nums, ["0355885851", "0327392110"])

        self.assertIsNotNone(match_stale_phone("Chưa", keywords=kws, numbers=nums))
        self.assertIsNotNone(match_stale_phone("chưa có", keywords=kws, numbers=nums))
        self.assertIsNotNone(match_stale_phone("0355885851", keywords=kws, numbers=nums))
        self.assertIsNotNone(match_stale_phone("+84 355.885.851", keywords=kws, numbers=nums))
        self.assertIsNotNone(match_stale_phone("0327392110", keywords=kws, numbers=nums))
        self.assertIsNotNone(match_stale_phone("", keywords=kws, numbers=nums, include_empty=True))
        self.assertIsNone(match_stale_phone("", keywords=kws, numbers=nums, include_empty=False))
        self.assertIsNone(match_stale_phone("0981733313", keywords=kws, numbers=nums))
        self.assertIsNone(match_stale_phone("0981733313, 0912345678", keywords=kws, numbers=nums))

    def test_source_code_classification_rules(self) -> None:
        for code, exp_key in [
            ("HK0111", "HK0111"),
            ("BĐ0249", "BD0249"),
            ("ĐĐ0379", "DD0379"),
            ("TX0145", "TX0145"),
            ("HBT012", "HBT012"),
            ("HĐ 0088", "HD0088"),
        ]:
            c = classify_source_code_for_lookup(code)
            self.assertEqual(c.category, "district_code", code)
            self.assertTrue(c.searchable, code)
            self.assertEqual(c.normalized_key, exp_key, code)
            self.assertGreaterEqual(len(c.search_queries), 1)

        # Mã nhân sự CÓ số đằng sau -> tìm khi bật allow_staff_with_number
        for code in ("Tiến Anh - 10", "QUANG HUY - 35", "Nhung KD1 - 55", "Việt Hoàng 12"):
            c_on = classify_source_code_for_lookup(code, allow_staff_with_number=True)
            self.assertEqual(c_on.category, "staff_code_with_number", code)
            self.assertTrue(c_on.searchable, code)
            c_off = classify_source_code_for_lookup(code, allow_staff_with_number=False)
            self.assertFalse(c_off.searchable, code)

        # Mã nhân sự KHÔNG có số đằng sau -> LUÔN ghi chú & bỏ qua
        for code in ("Việt Hoàng", "Việt Hoàng - ", "Nhung", "Nhung -", "Nhung KD1", "Quang Huy"):
            c = classify_source_code_for_lookup(code, allow_staff_with_number=True)
            self.assertEqual(c.category, "skipped_staff_no_number", code)
            self.assertFalse(c.searchable, code)
            self.assertIn("không có số", c.skip_reason.lower())

        # Thiếu mã / mã ẩn 888 -> ghi chú & bỏ qua
        for code in ("", "   ", "888"):
            c = classify_source_code_for_lookup(code)
            self.assertEqual(c.category, "skipped_missing_code")
            self.assertFalse(c.searchable)

    def test_audit_plan_grouping_hint_keywords_and_csv(self) -> None:
        live = [
            {"id": "1", "publicNumber": 1043, "sourceCode": "TX0145", "district": "Thanh Xuân", "title": "286 Nguyễn Xiển", "address": "286 Nguyễn Xiển", "landlordPhoneNumber": "Chưa"},
            {"id": "2", "publicNumber": 1042, "sourceCode": "TX0145", "district": "Thanh Xuân", "title": "286 Nguyễn Xiển", "address": "286 Nguyễn Xiển", "landlordPhoneNumber": "0355885851"},
            {"id": "3", "publicNumber": 1044, "sourceCode": "TX0145", "district": "Thanh Xuân", "title": "286 Nguyễn Xiển", "address": "286 Nguyễn Xiển", "landlordPhoneNumber": "0981733313"},
            {"id": "4", "publicNumber": 2001, "sourceCode": "ĐĐ0379", "district": "Đống Đa", "title": "466 La Thành", "address": "466 La Thành", "landlordPhoneNumber": "0327392110"},
            {"id": "5", "publicNumber": 2002, "sourceCode": "Việt Hoàng", "district": "Cầu Giấy", "title": "Trần Duy Hưng", "address": "Trần Duy Hưng", "landlordPhoneNumber": "Chưa"},
            {"id": "6", "publicNumber": 2003, "sourceCode": "Nhung - ", "district": "Ba Đình", "title": "Đào Tấn", "address": "Đào Tấn", "landlordPhoneNumber": ""},
            {"id": "7", "publicNumber": 2004, "sourceCode": "Tiến Anh - 10", "district": "Tây Hồ", "title": "Âu Cơ", "address": "Âu Cơ", "landlordPhoneNumber": "Chưa"},
        ]
        plan = build_phone_audit_plan(live)
        self.assertEqual(plan.total_live_apartments, 7)
        self.assertEqual(plan.total_stale_apartments, 6)
        self.assertEqual(len(plan.ready_groups), 3)  # TX0145 (2 căn), ĐĐ0379 (1 căn), Tiến Anh - 10 (1 căn)
        self.assertEqual(len(plan.skipped_items), 2)  # Việt Hoàng, Nhung

        tx_grp = next(g for g in plan.ready_groups if g.normalized_key == "TX0145")
        self.assertEqual(len(tx_grp.apartments), 2)
        self.assertEqual(tx_grp.web_hint_phone, "0981733313")

        # Card matcher chỉ khớp chính xác mã, không nhầm TX01450
        cards = [
            SimpleNamespace(source_code="TX01450", is_safely_tappable=True),
            SimpleNamespace(source_code="ĐĐ0379", is_safely_tappable=True),
            SimpleNamespace(source_code="TIEN ANH -10", is_safely_tappable=True),
        ]
        self.assertIsNone(pick_matching_search_card(cards, "TX0145"))
        self.assertEqual(pick_matching_search_card(cards, "DD0379").source_code, "ĐĐ0379")
        self.assertEqual(pick_matching_search_card(cards, "Tiến Anh - 10").source_code, "TIEN ANH -10")

        # searchKeywords mới không còn 'chua' và có SĐT mới
        kws = build_apartment_search_keywords(live[0], "0981733313")
        self.assertIn("0981733313", kws)
        self.assertIn("tx0145", kws)
        self.assertNotIn("chua", kws)

        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "notes.db")
            n = db.upsert_phone_backfill_notes([
                {
                    "apartment_id": "5",
                    "public_number": 2002,
                    "source_code": "Việt Hoàng",
                    "district": "Cầu Giấy",
                    "title": "Trần Duy Hưng",
                    "old_phone": "Chưa",
                    "new_phone": "",
                    "status": "skipped",
                    "reason": "Mã nhân sự không có số đằng sau",
                }
            ])
            self.assertEqual(n, 1)
            self.assertEqual(len(db.list_phone_backfill_notes(status="skipped")), 1)

            csv_path = Path(td) / "report.csv"
            cnt = export_phone_backfill_report_csv(csv_path, plan.ready_groups, plan.skipped_items)
            self.assertEqual(cnt, 6)
            content = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("Việt Hoàng", content)
            self.assertIn("TX0145", content)

    def test_vietnamese_address_verification_and_card_ranking(self) -> None:
        # 1. Trích xuất chuẩn street + ngõ/ngách trên các mẫu thực tế
        c1 = extract_address_components("32/18/? Tô Ngọc Vân", "Tây Hồ")
        self.assertEqual(c1.street_core, "to ngoc van")
        self.assertEqual(c1.alley_nums, ("32", "18"))

        c2 = extract_address_components("Số 5 ngõ 32 ngách 18 Tô Ngọc Vân, Quảng An, Tây Hồ")
        self.assertEqual(c2.street_core, "to ngoc van quang an")
        self.assertEqual(c2.alley_nums, ("32", "18"))  # bỏ số nhà '5' trước ngõ!

        c_cg = extract_address_components("Ngõ 68 Cầu Giấy", "Cầu Giấy")
        self.assertEqual(c_cg.street_core, "cau giay")  # không cắt mất tên phố trùng tên quận!
        self.assertEqual(c_cg.alley_nums, ("68",))

        c_bare = extract_address_components("503", "Tây Hồ")
        self.assertTrue(c_bare.is_bare)

        # 2. Khớp phố + ngõ (các biến thể 32/18/? <-> Ngõ 32 ngách 18 <-> Số 5 ngõ 32/18)
        for tp_addr in (
            "Ngõ 32 ngách 18 Tô Ngọc Vân, Tây Hồ",
            "Số 5 ngõ 32/18 Tô Ngọc Vân",
            "Số 12 ngách 18 ngõ 32 Tô Ngọc Vân, Quảng An, Tây Hồ, Hà Nội",
        ):
            r = verify_address_match(["32/18/? Tô Ngọc Vân"], "Tây Hồ", [tp_addr], "Tây Hồ")
            self.assertTrue(r.verified, tp_addr)
            self.assertEqual(r.level, "exact_alley", tp_addr)

        # 3. Khớp '466/? La Thành' <-> '466 Đê La Thành', NHƯNG CHẶN '120 Đê La Thành'
        r_la_ok = verify_address_match(["466/? La Thành"], "Đống Đa", ["466 Đê La Thành, Đống Đa"], "Đống Đa")
        self.assertTrue(r_la_ok.verified)
        self.assertEqual(r_la_ok.level, "exact_alley")

        r_la_conflict = verify_address_match(["466/? La Thành"], "Đống Đa", ["120 Đê La Thành, Đống Đa"], "Đống Đa")
        self.assertFalse(r_la_conflict.verified)
        self.assertEqual(r_la_conflict.level, "alley_conflict")

        # 4. DB không ghi số ngõ ('? Bờ Sông Sét') <-> '128 Bờ Sông Sét' -> khớp theo tên phố
        r_street_only = verify_address_match(["? Bờ Sông Sét"], "Hoàng Mai", ["128 Bờ Sông Sét, Hoàng Mai"], "Hoàng Mai")
        self.assertTrue(r_street_only.verified)
        self.assertEqual(r_street_only.level, "street_match")

        # 5. Tuyến phố giáp ranh 2 quận (Nguyễn Xiển: Hoàng Mai vs Thanh Xuân) trùng cả phố & ngõ -> vẫn cho qua
        r_border = verify_address_match(["286/? Nguyễn Xiển"], "Hoàng Mai", ["Số 286/12 Nguyễn Xiển"], "Thanh Xuân")
        self.assertTrue(r_border.verified)
        self.assertEqual(r_border.level, "exact_alley")

        # 6. Khác hẳn phố hoặc khác quận -> CHẶN
        r_diff_street = verify_address_match(["286/? Nguyễn Xiển"], "Thanh Xuân", ["Ngõ 88 Trần Duy Hưng"], "Thanh Xuân")
        self.assertFalse(r_diff_street.verified)
        self.assertEqual(r_diff_street.level, "address_mismatch")

        r_diff_dist = verify_address_match(["Ngõ 12 Đào Tấn"], "Ba Đình", ["128 Bờ Sông Sét"], "Hoàng Mai")
        self.assertFalse(r_diff_dist.verified)
        self.assertEqual(r_diff_dist.level, "district_mismatch")

        # 7. Xếp hạng thẻ tìm kiếm: ưu tiên thẻ khớp phố/ngõ, giữ thẻ chỉ ghi phòng '503' trên thẻ lệch địa chỉ
        cards = [
            SimpleNamespace(source_code="TH0123", title="Ngõ 99 Âu Cơ", district="Tây Hồ", is_safely_tappable=True),
            SimpleNamespace(source_code="TH0123", title="503", district="Tây Hồ", is_safely_tappable=True),
            SimpleNamespace(source_code="TH0123", title="Ngõ 32 ngách 18 Tô Ngọc Vân", district="Tây Hồ", is_safely_tappable=True),
        ]
        ranked = rank_matching_search_cards(
            cards,
            "TH0123",
            db_addresses=["32/18/? Tô Ngọc Vân"],
            db_district="Tây Hồ",
        )
        self.assertEqual(len(ranked), 3)
        self.assertEqual(ranked[0].title, "Ngõ 32 ngách 18 Tô Ngọc Vân")
        self.assertEqual(ranked[1].title, "503")
        self.assertEqual(ranked[2].title, "Ngõ 99 Âu Cơ")

    def test_exact_address_sync_guard_and_adb_search_helpers(self) -> None:
        # 1. Nâng cấp địa chỉ DB bị che '?' hoặc thiếu số nhà -> địa chỉ chính xác sạch từ TP Source
        self.assertEqual(
            choose_exact_address_update("32/18/? Tô Ngọc Vân", "Số 5 ngõ 32 ngách 18 Tô Ngọc Vân"),
            "Số 5 ngõ 32 ngách 18 Tô Ngọc Vân",
        )
        self.assertEqual(
            choose_exact_address_update("? Bờ Sông Sét", "128 Bờ Sông Sét"),
            "128 Bờ Sông Sét",
        )
        self.assertEqual(
            choose_exact_address_update("", "466 Đê La Thành"),
            "466 Đê La Thành",
        )
        self.assertEqual(
            choose_exact_address_update("Ngõ 32 Tô Ngọc Vân", "Số 5 ngõ 32/18 Tô Ngọc Vân"),
            "Số 5 ngõ 32/18 Tô Ngọc Vân",
        )

        # 2. Bảo vệ KHÔNG hạ cấp địa chỉ DB đang sạch hoặc ghi đè trùng/nhãn phòng trần
        self.assertIsNone(
            choose_exact_address_update("Số 5 ngõ 32/18 Tô Ngọc Vân", "32/18/? Tô Ngọc Vân")
        )
        self.assertIsNone(
            choose_exact_address_update("466 Đê La Thành", "Đê La Thành")
        )
        self.assertIsNone(
            choose_exact_address_update("466 Đê La Thành", "466 Đê La Thành")
        )
        self.assertIsNone(
            choose_exact_address_update("286/? Nguyễn Xiển", "503")
        )

        # 3. searchKeywords mới phản ánh cả SĐT mới & địa chỉ chính xác mới
        kws = build_apartment_search_keywords(
            {
                "title": "32/18/? Tô Ngọc Vân",
                "address": "32/18/? Tô Ngọc Vân",
                "district": "Tây Hồ",
                "sourceCode": "TH0123",
                "landlordPhoneNumber": "Chưa",
            },
            "0981733313",
            new_address="Số 5 ngõ 32 ngách 18 Tô Ngọc Vân",
        )
        self.assertIn("0981733313", kws)
        self.assertIn("so 5 ngo 32", kws)
        self.assertNotIn("chua", kws)

        # 4. ADB search clear button nằm bên trái nút 'Bộ lọc' và không bấm nhầm 'Bộ lọc'
        adb = AdbClient("adb", "emulator-5554")
        self.assertEqual(adb._resolve_ldplayer_index(), 0)
        self.assertEqual(AdbClient("adb", "emulator-5556")._resolve_ldplayer_index(), 1)
        self.assertEqual(AdbClient("adb", "127.0.0.1:5555")._resolve_ldplayer_index(), 0)
        self.assertTrue(adb._is_search_placeholder("Tìm kiếm..."))
        self.assertFalse(adb._is_search_placeholder("ĐĐ0379"))

        header_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node index="1" text="Tiến Anh - 49" class="android.widget.EditText" package="com.lionking.landapp" clickable="true" bounds="[144,108][1080,252]">
            <node index="0" class="android.widget.Button" package="com.lionking.landapp" content-desc="Xoá" clickable="true" bounds="[792,108][936,252]" />
            <node index="1" class="android.widget.Button" package="com.lionking.landapp" content-desc="Bộ lọc" clickable="true" bounds="[936,108][1080,252]" />
          </node>
        </hierarchy>"""
        hdr = find_list_header_elements(header_xml)
        assert hdr.search_box and hdr.search_box.bounds and hdr.filter_btn and hdr.filter_btn.bounds
        clr = adb._find_search_clear_button(header_xml, hdr.search_box.bounds, hdr.filter_btn.bounds)
        self.assertEqual(clr, (864, 180))

        # 5. Xuất CSV bảng Lịch sử kiểm tra & Ngoại lệ
        with tempfile.TemporaryDirectory() as td:
            hp = Path(td) / "history.csv"
            cnt = export_phone_backfill_history_csv(
                hp,
                [
                    {
                        "status": "not_found",
                        "status_label": "❌ Không thấy nhà trên app",
                        "source_code": "Tiến Anh - 49",
                        "public_number": 1234,
                        "district": "Hai Bà Trưng",
                        "title": "180 Lò Đúc",
                        "old_phone": "Chưa",
                        "new_phone": "",
                        "reason": "Không tìm thấy mã nguồn trên TP Source",
                        "updated_at_vn": "13:30:00 11/12/2026",
                    }
                ],
            )
            self.assertEqual(cnt, 1)
            txt = hp.read_text(encoding="utf-8-sig")
            self.assertIn("HR-001234", txt)
            self.assertIn("Tiến Anh - 49", txt)


if __name__ == "__main__":
    unittest.main()
