from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AppConfig
from core.database import LocalDatabase
from core.duplicate_checker import LiveDuplicateIndex, find_live_duplicates
from core.firebase_client import FirebaseRestClient, upload_images_parallel
from core.google_sheets import (
    SheetApartmentRow,
    build_sheet_dedupe_key,
    build_template_xlsx_bytes,
    classify_sheet_status,
    extract_drive_file_id,
    extract_drive_folder_id,
    extract_spreadsheet_id,
    fetch_google_sheet_xlsx,
    map_sheet_district,
    matches_check_date_range,
    parse_drive_embedded_folder_html,
    parse_sheet_commission,
    parse_sheet_date_iso,
    parse_sheet_price_millions,
    parse_sheet_room_type,
    parse_xlsx_bytes,
    row_to_apartment_dict,
    write_template_xlsx,
)
from core.sheets_sync_worker import SheetsSyncOptions, SheetsSyncWorker


def _make_sample_image(path: Path, color: tuple[int, int, int]) -> Path:
    img = Image.new("RGB", (320, 240), color)
    img.save(path, format="JPEG", quality=88)
    return path


def _make_fake_fb() -> MagicMock:
    fb = MagicMock()
    fb.project_id = "quang-apartment"
    fb.bucket_name = "quang-apartment.firebasestorage.app"
    fb.list_storage_objects.return_value = []
    fb.sync_live_cache.return_value = ([], {"mode": "delta", "fetched": 0, "reads": 0, "saved": 0})
    fb.sync_inbox_cache.return_value = ([], {"mode": "delta", "fetched": 0, "reads": 0, "saved": 0})
    fb.upload_image_bytes.side_effect = (
        lambda obj_path, data, ct: (f"https://example.com/{obj_path}", obj_path, len(data))
    )
    fb.create_live_apartment_direct.return_value = ("apt_live_999", 1500)
    return fb


def _sample_sheet_row(
    *,
    dedupe_key: str = "gs_unit_001",
    source_code: str = "765PT",
    project: str = "Hoàng Thành Pearl",
    building: str = "HTP",
    unit_number: str = "1",
    price_millions: float = 22.0,
    image_link: str = "https://drive.google.com/drive/folders/1cpDcTOUIMacGwknRRovuNXy5cHCm1fbH",
) -> SheetApartmentRow:
    return SheetApartmentRow(
        spreadsheet_id="TEST_SID",
        sheet_name="Từ Liêm",
        row_number=5,
        dedupe_key=dedupe_key,
        source_code=source_code,
        project=project,
        building=building,
        floor_label="cao",
        unit_number=unit_number,
        bedrooms_raw="3",
        bathrooms_raw="2",
        area=108.64,
        option_raw="Full",
        price_vnd_raw="22000000",
        price_usd_raw="",
        price_millions=price_millions,
        price_note="",
        is_sale_price=False,
        commission="1 tháng",
        hd_raw="vào luôn",
        check_date_iso="2026-12-12",
        tt_raw="trống",
        status_raw="Trống",
        is_available=True,
        is_rented=False,
        status_label="Trống",
        image_link=image_link,
        note_raw="",
        district="Nam Từ Liêm",
        category="condo",
        room_type="3n1k",
        tags=[],
        warnings=[],
    )


def _build_synthetic_xlsx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="12" uniqueCount="12">
  <si><t>Mã hàng</t></si>
  <si><t>Dự Án</t></si>
  <si><t>Tòa</t></si>
  <si><t>Tầng</t></si>
  <si><t>Số căn hộ</t></si>
  <si><t>Phòng ngủ</t></si>
  <si><t>Vệ sinh</t></si>
  <si><t>Diện tích (m2)</t></si>
  <si><t>Option</t></si>
  <si><t>Giá (VND)</t></si>
  <si><t>Ảnh</t></si>
  <si><t>Trạng thái</t></si>
</sst>""",
        )
        zf.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Từ Liêm " sheetId="1" r:id="rId1"/>
    <sheet name="Cầu Giấy" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>""",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
</Relationships>""",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
           xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="s"><v>1</v></c>
      <c r="C1" t="s"><v>2</v></c>
      <c r="D1" t="s"><v>3</v></c>
      <c r="E1" t="s"><v>4</v></c>
      <c r="F1" t="s"><v>5</v></c>
      <c r="G1" t="s"><v>6</v></c>
      <c r="H1" t="s"><v>7</v></c>
      <c r="I1" t="s"><v>8</v></c>
      <c r="J1" t="s"><v>9</v></c>
      <c r="P1" t="s"><v>10</v></c>
      <c r="R1" t="s"><v>11</v></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>783PT</t></is></c>
      <c r="B2" t="inlineStr"><is><t>Goldmark City</t></is></c>
      <c r="C2" t="inlineStr"><is><t>R4</t></is></c>
      <c r="D2" t="inlineStr"><is><t>cao</t></is></c>
      <c r="E2"><v>10.0</v></c>
      <c r="F2"><v>3.0</v></c>
      <c r="G2"><v>2.0</v></c>
      <c r="H2" t="inlineStr"><is><t>119m2</t></is></c>
      <c r="I2" t="inlineStr"><is><t>Full, view hồ</t></is></c>
      <c r="J2" t="inlineStr"><is><t>22tr/24tr</t></is></c>
      <c r="N2"><v>46357.0</v></c>
      <c r="O2" t="inlineStr"><is><t>trống</t></is></c>
      <c r="P2" t="inlineStr"><is><t>ẢNH</t></is></c>
      <c r="R2" t="inlineStr"><is><t>Trống</t></is></c>
    </row>
    <row r="3">
      <c r="A3" t="inlineStr"><is><t>783PT</t></is></c>
      <c r="B3" t="inlineStr"><is><t>Goldmark City</t></is></c>
      <c r="C3" t="inlineStr"><is><t>R4</t></is></c>
      <c r="D3" t="inlineStr"><is><t>cao</t></is></c>
      <c r="E3"><v>10.0</v></c>
      <c r="F3"><v>3.0</v></c>
      <c r="G3"><v>2.0</v></c>
      <c r="H3" t="inlineStr"><is><t>119m2</t></is></c>
      <c r="I3" t="inlineStr"><is><t>Full</t></is></c>
      <c r="J3" t="inlineStr"><is><t>22tr/24tr</t></is></c>
      <c r="N3"><v>46356.0</v></c>
      <c r="O3" t="inlineStr"><is><t>dct</t></is></c>
      <c r="R3" t="inlineStr"><is><t>Đã cho thuê</t></is></c>
    </row>
  </sheetData>
  <hyperlinks>
    <hyperlink ref="P2" r:id="hId1"/>
  </hyperlinks>
</worksheet>""",
        )
        zf.writestr(
            "xl/worksheets/_rels/sheet1.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="hId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://drive.google.com/drive/folders/1ViA4uhuvjSg0gFV1oiQNAf7y4JsSYTo5?usp=drive_link" TargetMode="External"/>
</Relationships>""",
        )
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="s"><v>1</v></c>
      <c r="J1" t="s"><v>9</v></c>
      <c r="P1" t="s"><v>10</v></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>725PT</t></is></c>
      <c r="B2" t="inlineStr"><is><t>Dcapitale</t></is></c>
      <c r="C2" t="inlineStr"><is><t>C1</t></is></c>
      <c r="D2" t="inlineStr"><is><t>shophouse</t></is></c>
      <c r="E2" t="inlineStr"><is><t>s03</t></is></c>
      <c r="J2" t="inlineStr"><is><t>11,625,000,000</t></is></c>
      <c r="L2"><v>0.01</v></c>
      <c r="P2"><f>HYPERLINK("https://drive.google.com/drive/folders/1g8OJFaOO0_wh8TihBzS6h0TBgURD8z5K","ảnh")</f><v>ảnh</v></c>
      <c r="R2" t="inlineStr"><is><t>Trống</t></is></c>
    </row>
  </sheetData>
</worksheet>""",
        )
    return buf.getvalue()


class TestGoogleSheetsCore(unittest.TestCase):
    def test_url_id_extractors(self) -> None:
        url = "https://docs.google.com/spreadsheets/d/1KOT1rIn-UWTWIlKmbAJNposur8wBYnKwaWVlBE1MVgQ/edit?gid=0#gid=0"
        self.assertEqual(
            extract_spreadsheet_id(url),
            "1KOT1rIn-UWTWIlKmbAJNposur8wBYnKwaWVlBE1MVgQ",
        )
        self.assertEqual(
            extract_drive_folder_id(
                "https://drive.google.com/drive/folders/1Mp0vIN4IRLxkgI-33bTnBzAj63qXRwvt?usp=sharing"
            ),
            "1Mp0vIN4IRLxkgI-33bTnBzAj63qXRwvt",
        )
        self.assertEqual(
            extract_drive_file_id(
                "https://drive.google.com/file/d/1TQm8vAr8RXJ3H4A4QPHV-zmQgcGNZBBt/view"
            ),
            "1TQm8vAr8RXJ3H4A4QPHV-zmQgcGNZBBt",
        )

    def test_price_parsing_variants(self) -> None:
        self.assertEqual(parse_sheet_price_millions("1.5E7", ""), (15.0, "", False))
        self.assertEqual(parse_sheet_price_millions("13,000,000", ""), (13.0, "", False))
        self.assertEqual(parse_sheet_price_millions("12.500.000", ""), (12.5, "", False))
        p_dual, note_dual, sale_dual = parse_sheet_price_millions("22tr/24tr", "")
        self.assertEqual(p_dual, 22.0)
        self.assertIn("22tr/24tr", note_dual)
        self.assertFalse(sale_dual)

        p_usd, note_usd, sale_usd = parse_sheet_price_millions(
            "1100$", "", usd_to_vnd=25500
        )
        self.assertEqual(p_usd, 28.1)
        self.assertIn("1100$", note_usd)
        self.assertFalse(sale_usd)

        p_usd2, _, _ = parse_sheet_price_millions("", "1350$", usd_to_vnd=25500)
        self.assertEqual(p_usd2, 34.4)

        p_sale, _, is_sale = parse_sheet_price_millions("11,625,000,000", "")
        self.assertEqual(p_sale, 11625.0)
        self.assertTrue(is_sale)

    def test_room_date_commission_and_district(self) -> None:
        self.assertEqual(parse_sheet_room_type("studio"), "studio")
        self.assertEqual(parse_sheet_room_type("1+"), "1n1k")
        self.assertEqual(parse_sheet_room_type("1.5"), "1n1k")
        self.assertEqual(parse_sheet_room_type("2+1"), "2n1k")
        self.assertEqual(parse_sheet_room_type("3.0"), "3n1k")
        self.assertEqual(parse_sheet_room_type("4.0"), "4n1k")
        self.assertEqual(parse_sheet_room_type(""), "other")

        self.assertEqual(parse_sheet_date_iso("12.12.26"), "2026-12-12")
        self.assertEqual(parse_sheet_date_iso("30/11/2026"), "2026-11-30")
        self.assertEqual(parse_sheet_date_iso("46357.0"), "2026-12-01")

        self.assertEqual(parse_sheet_commission("0.01"), "1%")
        self.assertEqual(parse_sheet_commission("1 tháng"), "1 tháng")

        self.assertEqual(map_sheet_district("Từ Liêm ", "Goldmark City"), "Bắc Từ Liêm")
        self.assertEqual(map_sheet_district("Từ Liêm ", "Smart City"), "Nam Từ Liêm")
        self.assertEqual(map_sheet_district("Cầu Giấy", "Dcapitale"), "Cầu Giấy")

        avail, rented, _ = classify_sheet_status("trống", "Trống")
        self.assertTrue(avail)
        self.assertFalse(rented)
        avail2, rented2, _ = classify_sheet_status("dct", "Đã cho thuê")
        self.assertFalse(avail2)
        self.assertTrue(rented2)

    def test_parse_synthetic_xlsx_dedupe_and_custom_phone(self) -> None:
        xlsx = _build_synthetic_xlsx()
        sheets, rows = parse_xlsx_bytes(xlsx, "TEST_SHEET_ID", usd_to_vnd=25500)
        self.assertEqual(sheets, ["Từ Liêm", "Cầu Giấy"])
        # Row 2 & Row 3 share the same dedupe_key -> deduplicated keeping Row 2 (Trống + image)
        self.assertEqual(len(rows), 2)

        r1 = rows[0]
        self.assertTrue(r1.is_available)
        self.assertEqual(r1.district, "Bắc Từ Liêm")
        self.assertEqual(r1.unit_number, "10")
        self.assertEqual(r1.room_type, "3n1k")
        self.assertEqual(r1.area, 119.0)
        self.assertEqual(r1.price_millions, 22.0)
        self.assertEqual(r1.check_date_iso, "2026-12-01")
        self.assertIn("lake_view", r1.tags)
        self.assertIn("1ViA4uhuvjSg0gFV1oiQNAf7y4JsSYTo5", r1.image_link)

        # Custom short string in default_phone is preserved verbatim
        apt_short, _, _, _ = row_to_apartment_dict(r1, default_phone="442111")
        self.assertEqual(apt_short["landlordPhoneNumber"], "442111")

        # Valid 10-digit phone is normalized cleanly
        apt, conf, missing, raw_txt = row_to_apartment_dict(
            r1, default_phone="0912345678"
        )
        self.assertEqual(apt["title"], "Goldmark City - Tòa R4")
        self.assertEqual(apt["address"], "Goldmark City - Tòa R4 - Tầng cao - Căn 10")
        self.assertEqual(apt["sourceCode"], "783PT")
        self.assertEqual(apt["district"], "Bắc Từ Liêm")
        self.assertEqual(apt["landlordPhoneNumber"], "0912345678")
        self.assertGreaterEqual(conf, 90)
        self.assertEqual(missing, [])
        self.assertIn("783PT", raw_txt)

        r2 = rows[1]
        self.assertEqual(r2.district, "Cầu Giấy")
        self.assertEqual(r2.category, "office")
        self.assertEqual(r2.commission, "1%")
        self.assertTrue(r2.is_sale_price)
        self.assertIn("1g8OJFaOO0_wh8TihBzS6h0TBgURD8z5K", r2.image_link)

    def test_parse_drive_embedded_folder_html(self) -> None:
        sample_html = """
        <div class="flip-entry" id="entry-vid123">
          <div class="flip-entry-title">video_tour.mp4</div>
        </div>
        <div class="flip-entry" id="entry-img111">
          <div class="flip-entry-title">living_room &amp; kitchen.jpg</div>
        </div>
        <div class="flip-entry" id="entry-img222">
          <div class="flip-entry-title">bedroom.WEBP</div>
        </div>
        """
        imgs, skipped_vids = parse_drive_embedded_folder_html(sample_html)
        self.assertEqual(skipped_vids, 1)
        self.assertEqual(
            imgs,
            [("img111", "living_room & kitchen.jpg"), ("img222", "bedroom.WEBP")],
        )

    def test_config_gsheets_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            cfg = AppConfig(
                gsheets_usd_rate=26000,
                gsheets_default_phone="0988777666",
                gsheets_publish_mode="direct_live",
                gsheets_skip_no_images=False,
            ).fill_auto_defaults()
            cfg.save(p)
            loaded = AppConfig.load(p)
            self.assertEqual(loaded.gsheets_usd_rate, 26000)
            self.assertEqual(loaded.gsheets_default_phone, "0988777666")
            self.assertEqual(loaded.gsheets_publish_mode, "direct_live")
            self.assertFalse(loaded.gsheets_skip_no_images)

    def test_direct_live_transaction_mock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            from Crypto.PublicKey import RSA

            key = RSA.generate(2048).export_key().decode("utf-8")
            sa_path = Path(td) / "sa.json"
            sa_path.write_text(
                json.dumps(
                    {
                        "client_email": "test@example.iam.gserviceaccount.com",
                        "private_key": key,
                        "project_id": "quang-apartment",
                    }
                ),
                encoding="utf-8",
            )
            fb = FirebaseRestClient(str(sa_path))
            fb._access_token = "fake-token"
            fb._token_expiry = 9999999999.0

            resp_begin = MagicMock(status_code=200)
            resp_begin.json.return_value = {"transaction": "tx_abc"}
            resp_cnt = MagicMock(status_code=200)
            resp_cnt.json.return_value = {
                "name": "projects/quang-apartment/databases/(default)/documents/listingCounters/apartments",
                "fields": {"last": {"integerValue": "1200"}},
            }
            resp_commit = MagicMock(status_code=200)
            resp_commit.json.return_value = {}

            fb._http = MagicMock()
            fb._http.post.side_effect = [resp_begin, resp_commit]
            fb._http.get.return_value = resp_cnt

            apt_id, pub_num = fb.create_live_apartment_direct(
                {
                    "title": "Goldmark City - Tòa R4",
                    "address": "Goldmark City - Tòa R4 - Căn 10",
                    "district": "Bắc Từ Liêm",
                    "sourceCode": "783PT",
                    "roomType": "3n1k",
                    "category": "condo",
                    "area": 119.0,
                    "price": 22.0,
                    "details": "Chi tiết",
                    "landlordPhoneNumber": "0912345678",
                    "imageUrls": ["https://example.com/1.webp"],
                },
                apartment_id="apt_test_1",
            )
            self.assertEqual(apt_id, "apt_test_1")
            self.assertEqual(pub_num, 1201)
            commit_call = fb._http.post.call_args_list[1]
            writes = commit_call.kwargs["json"]["writes"]
            self.assertEqual(writes[0]["update"]["fields"]["publicNumber"], {"integerValue": "1201"})
            self.assertEqual(writes[1]["update"]["fields"]["last"], {"integerValue": "1201"})


class TestSheetsSyncWorkerIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PyQt6.QtWidgets import QApplication

        cls._qt_app = QApplication.instance() or QApplication([])

    def test_worker_dry_run_draft_dedup_direct_live_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            media_dir = td_path / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            db = LocalDatabase(td_path / "test.db")
            cfg = AppConfig(
                media_dir=str(media_dir),
                media_mode="delete",
                max_images=5,
                image_format="webp",
                image_dup_min_matches=3,
                image_dup_action="push_suggestion",
                use_local_delta_cache=True,
            )

            row1 = _sample_sheet_row(dedupe_key="gs_row_1", source_code="765PT", unit_number="1")
            row2 = _sample_sheet_row(dedupe_key="gs_row_2", source_code="766PT", unit_number="2")
            row3 = _sample_sheet_row(dedupe_key="gs_row_3", source_code="767PT", unit_number="3")

            # 1. Dry-run: 0 errors, 0 Firebase writes
            dry_summaries = []
            w_dry = SheetsSyncWorker(
                cfg,
                [row1],
                SheetsSyncOptions(dry_run=True, default_phone="442111"),
                db,
            )
            w_dry.finished_summary.connect(dry_summaries.append)
            w_dry.run()
            self.assertEqual(len(dry_summaries), 1)
            self.assertEqual(dry_summaries[0]["dry_run"], 1)
            self.assertEqual(dry_summaries[0]["errors"], 0)
            self.assertFalse(db.is_scanned_done(row1.dedupe_key))

            def fake_download(entries, dest_dir: Path, **_kw):
                dest_dir.mkdir(parents=True, exist_ok=True)
                p1 = _make_sample_image(dest_dir / "01.jpg", (220, 40, 40))
                p2 = _make_sample_image(dest_dir / "02.jpg", (40, 180, 70))
                p3 = _make_sample_image(dest_dir / "03.jpg", (40, 70, 220))
                return [p1, p2, p3], 0

            fb = _make_fake_fb()
            with (
                patch(
                    "core.sheets_sync_worker.list_drive_folder_images",
                    return_value=([("f1", "01.jpg"), ("f2", "02.jpg"), ("f3", "03.jpg")], 1),
                ),
                patch("core.sheets_sync_worker.download_drive_images", side_effect=fake_download),
            ):
                # 2. Draft mode: creates draft, saves fingerprints, finishes batch cleanly
                summaries = []
                w1 = SheetsSyncWorker(
                    cfg,
                    [row1],
                    SheetsSyncOptions(publish_mode="draft", default_phone="442111"),
                    db,
                    fb_client=fb,
                )
                w1.finished_summary.connect(summaries.append)
                w1.run()
                self.assertEqual(summaries[0]["created"], 1)
                self.assertEqual(summaries[0]["errors"], 0)
                self.assertEqual(summaries[0]["uploaded_images"], 3)
                self.assertTrue(db.is_scanned_done(row1.dedupe_key))
                doc_call = fb.create_or_set_doc.call_args
                written_doc = doc_call.args[2]
                self.assertEqual(written_doc["sourceApp"], "google-sheets")
                self.assertEqual(written_doc["apartment"]["landlordPhoneNumber"], "442111")
                self.assertEqual(len(written_doc["apartment"]["imageUrls"]), 3)

                # 3. Re-running row1 skips via SQLite is_scanned_done
                summaries_skip = []
                w_skip = SheetsSyncWorker(
                    cfg,
                    [row1],
                    SheetsSyncOptions(publish_mode="draft"),
                    db,
                    fb_client=fb,
                )
                w_skip.finished_summary.connect(summaries_skip.append)
                w_skip.run()
                self.assertEqual(summaries_skip[0]["skipped_scanned"], 1)
                self.assertEqual(summaries_skip[0]["created"], 0)

                # 4. Different sourceCode with identical 3 images triggers push_suggestion (0 MB)
                fb.create_or_set_doc.reset_mock()
                fb.upload_image_bytes.reset_mock()
                summaries_dup = []
                w_dup = SheetsSyncWorker(
                    cfg,
                    [row2],
                    SheetsSyncOptions(publish_mode="draft"),
                    db,
                    fb_client=fb,
                )
                w_dup.finished_summary.connect(summaries_dup.append)
                w_dup.run()
                self.assertEqual(summaries_dup[0]["push_suggested"], 1)
                self.assertEqual(summaries_dup[0]["uploaded_images"], 0)
                fb.upload_image_bytes.assert_not_called()
                sug_doc = fb.create_or_set_doc.call_args.args[2]
                self.assertEqual(sug_doc["entryType"], "push_suggestion")
                self.assertEqual(sug_doc["imageMatchCount"], 3)

                # 5. Direct live publish mode -> creates live apartment with HR number and marks done
                summaries_live = []
                w_live = SheetsSyncWorker(
                    cfg,
                    [row3],
                    SheetsSyncOptions(publish_mode="direct_live", default_phone="0912345678"),
                    db,
                    fb_client=fb,
                )
                w_live.finished_summary.connect(summaries_live.append)
                w_live.run()
                self.assertEqual(summaries_live[0]["published_live"], 1)
                self.assertEqual(summaries_live[0]["errors"], 0)
                self.assertTrue(db.is_scanned_done(row3.dedupe_key))
                fb.create_live_apartment_direct.assert_called_once()

                # 6. Rollback on Firestore failure deletes uploaded Storage objects
                row4 = _sample_sheet_row(dedupe_key="gs_row_4", source_code="768PT", unit_number="4")
                fb.create_or_set_doc.side_effect = RuntimeError("Firestore permission denied")
                fb.delete_storage_object.reset_mock()
                summaries_err = []
                # Disable image fingerprint dedup for row4 so it reaches upload + Firestore write
                cfg_no_img_dup = AppConfig(
                    media_dir=str(media_dir),
                    media_mode="delete",
                    max_images=5,
                    image_format="webp",
                    image_dup_action="upload_with_warning",
                    use_local_delta_cache=True,
                )
                w_err = SheetsSyncWorker(
                    cfg_no_img_dup,
                    [row4],
                    SheetsSyncOptions(publish_mode="draft"),
                    db,
                    fb_client=fb,
                )
                w_err.finished_summary.connect(summaries_err.append)
                w_err.run()
                self.assertEqual(summaries_err[0]["errors"], 1)
                self.assertEqual(fb.delete_storage_object.call_count, 3)
                self.assertFalse(db.is_scanned_done(row4.dedupe_key))

    def test_sheets_sync_tab_ui_checkboxes_and_ampersands(self) -> None:
        from ui.tab_sheets_sync import SheetsSyncTab

        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "ui.db")
            tab = SheetsSyncTab(AppConfig(), db)
            self.assertIn("&&", tab.btn_fetch.text())
            _sheets, rows = parse_xlsx_bytes(_build_synthetic_xlsx(), "UI_SID")
            tab._on_sheet_loaded(
                {
                    "spreadsheet_id": "UI_SID",
                    "sheets": ["Từ Liêm", "Cầu Giấy"],
                    "rows": rows,
                    "scanned_status": {},
                }
            )
            self.assertEqual(tab.table.rowCount(), 2)  # both Goldmark City and Dcapitale shophouse are Trống
            cb_widget = tab._row_checkboxes.get(rows[0].dedupe_key)
            self.assertIsNotNone(cb_widget)
            self.assertTrue(cb_widget.isChecked())
            cb_widget.setChecked(False)
            self.assertNotIn(rows[0].dedupe_key, tab._selected_keys)
            tab._select_all_visible()
            self.assertIn(rows[0].dedupe_key, tab._selected_keys)
            self.assertTrue(hasattr(tab, "btn_template"))

            # Kiểm tra lọc theo khoảng ngày check trên UI (Goldmark City = 2026-12-01, Dcapitale = trống)
            from PyQt6.QtCore import QDate

            tab.date_from_edit.setDate(QDate(2026, 12, 1))
            tab.date_to_edit.setDate(QDate(2026, 12, 5))
            tab.use_date_range_cb.setChecked(True)
            self.assertEqual(tab.table.rowCount(), 1)
            self.assertEqual(tab._filtered_rows[0].source_code, "783PT")

            tab.date_from_edit.setDate(QDate(2026, 12, 10))
            tab.date_to_edit.setDate(QDate(2026, 12, 12))
            self.assertEqual(tab.table.rowCount(), 0)
            tab.use_date_range_cb.setChecked(False)
            self.assertEqual(tab.table.rowCount(), 2)
            tab.close()

    def test_check_date_range_helper_and_worker_filter(self) -> None:
        self.assertTrue(matches_check_date_range("2026-12-10", "", ""))
        self.assertTrue(matches_check_date_range("", "", ""))
        self.assertTrue(matches_check_date_range("2026-12-10", "2026-12-01", "2026-12-16"))
        # Inverted bounds still work
        self.assertTrue(matches_check_date_range("2026-12-10", "2026-12-16", "2026-12-01"))
        self.assertFalse(matches_check_date_range("2026-11-30", "2026-12-01", "2026-12-16"))
        self.assertFalse(matches_check_date_range("", "2026-12-01", "2026-12-16"))

        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "date_filter.db")
            r_in = _sample_sheet_row(dedupe_key="gs_in", source_code="101CG", unit_number="1")
            r_in.check_date_iso = "2026-12-12"
            r_out = _sample_sheet_row(dedupe_key="gs_out", source_code="102CG", unit_number="2")
            r_out.check_date_iso = "2026-12-01"
            r_empty = _sample_sheet_row(dedupe_key="gs_empty", source_code="103CG", unit_number="3")
            r_empty.check_date_iso = ""

            summaries = []
            w = SheetsSyncWorker(
                AppConfig(media_dir=td),
                [r_in, r_out, r_empty],
                SheetsSyncOptions(
                    dry_run=True,
                    check_date_from="2026-12-10",
                    check_date_to="2026-12-16",
                ),
                db,
            )
            w.finished_summary.connect(summaries.append)
            w.run()
            self.assertEqual(summaries[0]["dry_run"], 1)
            self.assertEqual(summaries[0]["skipped"], 2)

    def test_template_xlsx_generation_and_roundtrip(self) -> None:
        raw = build_template_xlsx_bytes()
        sheets, rows = parse_xlsx_bytes(raw, "TPL_SID", usd_to_vnd=26000)
        self.assertEqual(sheets, ["Cầu Giấy", "Nam Từ Liêm"])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0].source_code, "725CG")
        self.assertEqual(rows[0].district, "Cầu Giấy")
        self.assertEqual(rows[0].check_date_iso, "2026-12-16")
        self.assertEqual(rows[1].price_millions, 28.6)
        self.assertEqual(rows[2].district, "Nam Từ Liêm")

        with tempfile.TemporaryDirectory() as td:
            tpl_path = Path(td) / "sub" / "mau.xlsx"
            write_template_xlsx(tpl_path)
            self.assertTrue(tpl_path.is_file())
            sid, loaded_bytes = fetch_google_sheet_xlsx(str(tpl_path))
            self.assertTrue(sid.startswith("local_"))
            sheets2, rows2 = parse_xlsx_bytes(loaded_bytes, sid)
            self.assertEqual(sheets2, ["Cầu Giấy", "Nam Từ Liêm"])
            self.assertEqual(len(rows2), 3)

    def test_flexible_sheet_headers_reordered_row2_and_district_col(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "xl/workbook.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Tổng hợp" sheetId="1" r:id="rId1"/>
    <sheet name="Nguồn mới" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>""",
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
</Relationships>""",
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Ignore me</t></is></c></row></sheetData>
</worksheet>""",
            )
            # Banner trên row 1, Header trên row 2, cột Ảnh nằm ở K (vị trí mặc định của price_usd), có cột Quận
            zf.writestr(
                "xl/worksheets/sheet2.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1"><c r="A1" t="inlineStr"><is><t>DANH SÁCH NGUỒN CĂN HỘ THÁNG 12</t></is></c></row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>Code</t></is></c>
      <c r="B2" t="inlineStr"><is><t>Dự án</t></is></c>
      <c r="C2" t="inlineStr"><is><t>Quận</t></is></c>
      <c r="D2" t="inlineStr"><is><t>Giá thuê</t></is></c>
      <c r="E2" t="inlineStr"><is><t>Ngày check</t></is></c>
      <c r="F2" t="inlineStr"><is><t>Trạng thái</t></is></c>
      <c r="K2" t="inlineStr"><is><t>Link Ảnh</t></is></c>
    </row>
    <row r="3">
      <c r="A3" t="inlineStr"><is><t>999TH</t></is></c>
      <c r="B3" t="inlineStr"><is><t>Sun Grand City</t></is></c>
      <c r="C3" t="inlineStr"><is><t>Tây Hồ</t></is></c>
      <c r="D3" t="inlineStr"><is><t>25000000</t></is></c>
      <c r="E3" t="inlineStr"><is><t>14/12/2026</t></is></c>
      <c r="F3" t="inlineStr"><is><t>Trống</t></is></c>
      <c r="K3" t="inlineStr"><is><t>https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrSt</t></is></c>
    </row>
  </sheetData>
</worksheet>""",
            )

        sheets, rows = parse_xlsx_bytes(buf.getvalue(), "FLEX_SID")
        self.assertEqual(sheets, ["Nguồn mới"])
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.source_code, "999TH")
        self.assertEqual(r.district, "Tây Hồ")
        self.assertEqual(r.price_millions, 25.0)
        self.assertEqual(r.price_usd_raw, "")
        self.assertEqual(r.check_date_iso, "2026-12-14")
        self.assertTrue(r.is_available)
        self.assertIn("1AbCdEfGhIjKlMnOpQrSt", r.image_link)

    def test_db_batch_scanned_status_and_live_dup_index_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = LocalDatabase(Path(td) / "batch.db")
            db.upsert_scanned(dedupe_key="k_done", batch_id="b1", status="uploaded", source_code="A1")
            db.upsert_scanned(dedupe_key="k_live", batch_id="b1", status="published_live", source_code="A2")
            db.upsert_scanned(dedupe_key="k_err", batch_id="b1", status="error", source_code="A3")

            statuses = db.get_scanned_done_statuses(["k_done", "k_live", "k_err", "k_missing"])
            self.assertEqual(statuses, {"k_done": "uploaded", "k_live": "published_live"})
            self.assertEqual(db.is_scanned_done("k_done"), True)
            self.assertEqual(db.is_scanned_done("k_err"), False)

        live_list = [
            {
                "id": "apt_1",
                "publicNumber": 1001,
                "sourceCode": "783PT",
                "title": "Goldmark City - Tòa R4",
                "address": "Goldmark City - Tòa R4 - P.1002",
                "district": "Bắc Từ Liêm",
                "roomType": "3n1k",
                "price": 22.0,
                "area": 119.0,
                "createdAt": "2026-12-01T10:00:00Z",
            },
            {
                "id": "apt_2",
                "publicNumber": 1002,
                "sourceCode": "725CG",
                "title": "Dcapitale - Tòa C1",
                "address": "Dcapitale - Tòa C1",
                "district": "Cầu Giấy",
                "roomType": "2n1k",
                "price": 18.0,
                "area": 72.0,
                "createdAt": "2026-12-02T10:00:00Z",
            },
        ]
        cand = {
            "sourceCode": "783PT",
            "roomName": "R4-1002",
            "title": "Goldmark City - Tòa R4",
            "address": "Goldmark City - Tòa R4 - Căn 1002",
            "district": "Bắc Từ Liêm",
            "roomType": "3n1k",
            "price": 22.0,
            "area": 119.0,
        }
        idx = LiveDuplicateIndex(live_list)
        self.assertEqual(
            find_live_duplicates(cand, live_list),
            find_live_duplicates(cand, live_list, index=idx),
        )

    def test_upload_images_parallel_order_and_rollback(self) -> None:
        fb = _make_fake_fb()
        items = [
            ("apartments/test/01.webp", b"a" * 100, "image/webp"),
            ("apartments/test/02.webp", b"b" * 120, "image/webp"),
            ("apartments/test/03.webp", b"c" * 140, "image/webp"),
        ]
        urls, paths, total_b = upload_images_parallel(fb, items, max_workers=3)
        self.assertEqual(paths, [it[0] for it in items])
        self.assertEqual(urls, [f"https://example.com/{it[0]}" for it in items])
        self.assertEqual(total_b, 360)

        fb_err = _make_fake_fb()

        def flaky_upload(obj_path: str, data: bytes, ct: str):
            if obj_path.endswith("02.webp"):
                raise RuntimeError("upload boom")
            return f"https://example.com/{obj_path}", obj_path, len(data)

        fb_err.upload_image_bytes.side_effect = flaky_upload
        with self.assertRaises(RuntimeError):
            upload_images_parallel(fb_err, items, max_workers=3)
        deleted_paths = {c.args[0] for c in fb_err.delete_storage_object.call_args_list}
        self.assertEqual(
            deleted_paths,
            {"apartments/test/01.webp", "apartments/test/03.webp"},
        )


if __name__ == "__main__":
    unittest.main()
