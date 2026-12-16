from __future__ import annotations

import hashlib
import html
import io
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

import httpx
from PIL import Image

from .media_manager import IMAGE_EXTS, VIDEO_EXTS
from .parser import (
    DEFAULT_DEPOSIT,
    DEFAULT_MINIMUM_LEASE,
    compute_parse_confidence,
    fold_vi,
    normalize_district,
    normalize_phone_list,
    today_vietnam_iso,
)

_SPREADSHEET_ID_RE = re.compile(
    r"/spreadsheets/d/([a-zA-Z0-9_-]{15,})", re.IGNORECASE
)
_DRIVE_FOLDER_ID_RE = re.compile(
    r"(?:/folders/|folderview\?[^#]*\bid=)([a-zA-Z0-9_-]{10,})", re.IGNORECASE
)
_DRIVE_FILE_ID_RE = re.compile(
    r"(?:/file/d/|open\?[^#]*\bid=|uc\?[^#]*\bid=)([a-zA-Z0-9_-]{10,})",
    re.IGNORECASE,
)
_BARE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{20,}$")
_COL_LETTER_RE = re.compile(r"^[A-Z]+")
_HYPERLINK_FORMULA_RE = re.compile(
    r'^\s*=?HYPERLINK\(\s*"([^"]+)"\s*(?:[,;]\s*"([^"]*)")?\s*\)',
    re.IGNORECASE,
)

_BAC_TU_LIEM_HINTS = (
    "goldmark",
    "han jardin",
    "ngoai giao doan",
    "co nhue",
    "an binh",
    "green stars",
    "khu do thi giao luu",
    "pham van dong",
    "ecohome",
)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

_XL_NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
_R_ID_ATTR = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_IGNORED_SHEET_NAMES = {
    "huong dan",
    "guide",
    "readme",
    "template",
    "mau",
    "tong hop",
    "summary",
}
TEMPLATE_HEADERS: Tuple[str, ...] = (
    "Mã hàng",
    "Dự Án",
    "Tòa",
    "Tầng",
    "Số căn hộ",
    "Phòng ngủ",
    "Vệ sinh",
    "Diện tích (m2)",
    "Option",
    "Giá (VND)",
    "Giá ($)",
    "Hoa hồng",
    "HD",
    "Ngày check",
    "TT",
    "Ảnh",
    "Note",
    "Trạng thái",
)


@dataclass
class SheetApartmentRow:
    spreadsheet_id: str
    sheet_name: str
    row_number: int
    dedupe_key: str
    source_code: str
    project: str
    building: str
    floor_label: str
    unit_number: str
    bedrooms_raw: str
    bathrooms_raw: str
    area: float
    option_raw: str
    price_vnd_raw: str
    price_usd_raw: str
    price_millions: float
    price_note: str
    is_sale_price: bool
    commission: str
    hd_raw: str
    check_date_iso: str
    tt_raw: str
    status_raw: str
    is_available: bool
    is_rented: bool
    status_label: str
    image_link: str
    note_raw: str
    district: str
    category: str
    room_type: str
    tags: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def extract_spreadsheet_id(url_or_id: str) -> str:
    raw = str(url_or_id or "").strip()
    if not raw:
        return ""
    m = _SPREADSHEET_ID_RE.search(raw)
    if m:
        return m.group(1)
    if _BARE_ID_RE.match(raw):
        return raw
    return ""


def extract_drive_folder_id(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    m = _DRIVE_FOLDER_ID_RE.search(raw)
    return m.group(1) if m else ""


def extract_drive_file_id(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    m = _DRIVE_FILE_ID_RE.search(raw)
    return m.group(1) if m else ""


def _clean_excel_scalar(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d+\.0+", s):
        return s.split(".", 1)[0]
    return s


def map_sheet_district(sheet_name: str, project: str = "") -> str:
    clean_tab = re.sub(r"\s+", " ", str(sheet_name or "")).strip()
    tab_fold = fold_vi(clean_tab)
    proj_fold = fold_vi(project)

    if tab_fold == "tu liem":
        if any(h in proj_fold for h in _BAC_TU_LIEM_HINTS):
            return "Bắc Từ Liêm"
        return "Nam Từ Liêm"

    norm = normalize_district(clean_tab, "", project)
    return norm or clean_tab


def _parse_number_token(raw: str) -> Optional[float]:
    s = str(raw or "").strip()
    if not s:
        return None
    s = re.sub(r"\s+", "", s)
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?[eE][-+]?\d+", s):
        try:
            return float(s)
        except ValueError:
            return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        s = s.replace(".", "")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
        s = s.replace(",", "")
    else:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _to_millions(num: float, suffix: str = "") -> float:
    suf = fold_vi(suffix).strip()
    if suf in ("tr", "trieu", "m"):
        return round(num, 2)
    if num >= 100_000:
        return round(num / 1_000_000.0, 2)
    if num >= 1000:
        return round(num / 1000.0, 2)
    return round(num, 2)


def parse_sheet_price_millions(
    vnd_raw: str,
    usd_raw: str,
    *,
    usd_to_vnd: float = 25500.0,
) -> Tuple[float, str, bool]:
    """
    Chuẩn hóa cột Giá (VND) và Giá ($) về đơn vị triệu VND/tháng.
    Trả về: (price_millions, price_note, is_sale_price).
    """
    vnd_s = str(vnd_raw or "").strip()
    usd_s = str(usd_raw or "").strip()
    rate = float(usd_to_vnd or 25500.0)

    # Ưu tiên giá USD nếu xuất hiện ký hiệu $ / usd ở cột VND hoặc cột USD
    usd_candidate = ""
    if "$" in vnd_s or "usd" in fold_vi(vnd_s):
        usd_candidate = vnd_s
    elif usd_s:
        usd_candidate = usd_s

    if usd_candidate:
        m_usd = re.search(r"(\d+(?:[.,]\d+)?)", usd_candidate)
        if m_usd:
            usd_val = _parse_number_token(m_usd.group(1))
            if usd_val and usd_val > 0:
                millions = round((usd_val * rate) / 1_000_000.0, 1)
                clean_disp = usd_candidate if "$" in usd_candidate else f"{usd_val:g}$"
                note = f"Giá gốc: {clean_disp} (~{millions:g} tr/tháng)"
                return millions, note, millions >= 200.0

    if not vnd_s:
        return 0.0, "", False

    # Giá kép dạng "22tr/24tr" hoặc "15tr/17tr" -> lấy giá thấp hơn và giữ ghi chú gốc
    if "/" in vnd_s:
        parts = [p.strip() for p in vnd_s.split("/") if p.strip()]
        parsed_parts: List[float] = []
        for p in parts:
            m = re.search(
                r"(\d+(?:[.,]\d+)?(?:[eE][-+]?\d+)?)\s*(tr|trieu|m)?",
                fold_vi(p),
            )
            if m:
                num = _parse_number_token(m.group(1))
                if num and num > 0:
                    parsed_parts.append(_to_millions(num, m.group(2) or ""))
        if parsed_parts:
            low_p = min(parsed_parts)
            return low_p, f"Giá gốc: {vnd_s}", low_p >= 200.0

    # Giá đơn dạng 1.5E7, 13,000,000, 12.500.000, 18tr, 11,625,000,000
    m_single = re.search(
        r"(\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?)\s*(tr|trieu|m)?",
        fold_vi(vnd_s),
    )
    if m_single:
        num = _parse_number_token(m_single.group(1))
        if num and num > 0:
            millions = _to_millions(num, m_single.group(2) or "")
            is_sale = millions >= 200.0
            note = f"Giá bán/chuyển nhượng: {vnd_s}" if is_sale else ""
            return millions, note, is_sale

    return 0.0, "", False


def parse_sheet_area_sqm(raw: str) -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0
    m = re.search(r"(\d+(?:[.,]\d+)?)", s)
    if not m:
        return 0.0
    val = _parse_number_token(m.group(1))
    return round(val, 2) if val and 5.0 <= val <= 2000.0 else 0.0


def parse_sheet_room_type(bedrooms_raw: str, floor_raw: str = "") -> str:
    b = fold_vi(_clean_excel_scalar(bedrooms_raw)).strip()
    fl = fold_vi(floor_raw).strip()

    if "duplex" in b or "duplex" in fl:
        return "duplex"
    if "penthouse" in b or "penthouse" in fl:
        return "penthouse"
    if "studio" in b:
        return "studio"
    if b in ("1", "1+", "1.5", "1pn", "1n1k"):
        return "1n1k"
    if b in ("2", "2+", "2+1", "2.5", "2pn", "2n1k"):
        return "2n1k"
    if b in ("3", "3+", "3+1", "3.5", "3pn", "3n1k"):
        return "3n1k"
    if b in ("4", "4+", "4pn", "4n1k"):
        return "4n1k"
    m = re.match(r"^(\d+)", b)
    if m:
        cnt = int(m.group(1))
        if cnt == 1:
            return "1n1k"
        if cnt == 2:
            return "2n1k"
        if cnt == 3:
            return "3n1k"
        if cnt >= 4:
            return "4n1k"
    return "other"


def parse_sheet_date_iso(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""

    # Excel serial date (40000..65000 ~ năm 2009..2077)
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        try:
            serial = float(s)
            if 40000 <= serial <= 65000:
                dt = date(1899, 12, 30) + timedelta(days=int(round(serial)))
                return dt.strftime("%Y-%m-%d")
        except Exception:
            pass

    m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000
        if 1 <= month <= 12 and 1 <= day <= 31 and 2020 <= year <= 2099:
            try:
                return date(year, month, day).strftime("%Y-%m-%d")
            except ValueError:
                return ""

    m_iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    return ""


def matches_check_date_range(
    check_date_iso: str,
    date_from_iso: str = "",
    date_to_iso: str = "",
) -> bool:
    """Kiểm tra `check_date_iso` (YYYY-MM-DD) có nằm trong khoảng [date_from_iso, date_to_iso] không."""
    d_from = str(date_from_iso or "").strip()
    d_to = str(date_to_iso or "").strip()
    if not d_from and not d_to:
        return True
    d = str(check_date_iso or "").strip()
    if not _ISO_DATE_RE.match(d):
        return False
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    if d_from and d < d_from:
        return False
    if d_to and d > d_to:
        return False
    return True


def parse_sheet_commission(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"0?\.\d+", s):
        try:
            pct = float(s) * 100.0
            if 0 < pct <= 100:
                return f"{pct:g}%"
        except ValueError:
            pass
    return s[:100]


def classify_sheet_status(tt_raw: str, status_raw: str) -> Tuple[bool, bool, str]:
    tt = fold_vi(tt_raw).strip()
    st = fold_vi(status_raw).strip()

    is_rented = (
        "da cho thue" in st
        or st in ("dct", "het", "da thue")
        or tt in ("dct", "da cho thue", "het")
    )
    if is_rented:
        return False, True, str(status_raw or tt_raw or "Đã cho thuê").strip()

    if "chua phan loai" in st:
        return False, False, str(status_raw or "Chưa phân loại").strip()

    is_avail = ("trong" in st) or ("trong" in tt) or ("vo luon" in tt) or ("vao luon" in tt)
    label = str(status_raw or tt_raw or ("Trống" if is_avail else "Chưa rõ")).strip()
    return is_avail, False, label


def build_sheet_dedupe_key(
    spreadsheet_id: str,
    source_code: str,
    project: str,
    building: str,
    unit_number: str,
    price_millions: float = 0.0,
) -> str:
    parts = [
        spreadsheet_id.strip(),
        re.sub(r"[^a-z0-9]", "", fold_vi(source_code)),
        fold_vi(project).strip(),
        fold_vi(building).strip(),
        fold_vi(unit_number).strip(),
        f"{float(price_millions or 0):.1f}",
    ]
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]
    return f"gs_{digest}"


def _format_cell_display(
    raw_val: str,
    formula: str = "",
) -> Tuple[str, str]:
    """Trả về (display_value, formula_link)."""
    f_link = ""
    if formula:
        m = _HYPERLINK_FORMULA_RE.match(formula)
        if m:
            f_link = m.group(1).strip()
            if not raw_val and m.group(2):
                raw_val = m.group(2).strip()
    return str(raw_val or "").strip(), f_link


def _match_header_columns(header_cells: Dict[str, str]) -> Dict[str, str]:
    """Khớp các cột nhận diện được từ một hàng tiêu đề (hỗ trợ cả tiếng Việt & tiếng Anh)."""
    matched: Dict[str, str] = {}
    for col, raw_hdr in header_cells.items():
        h = fold_vi(raw_hdr).strip()
        if not h:
            continue
        if h in ("quan", "khu vuc", "district") or h.startswith("quan "):
            matched["district"] = col
        elif "ma hang" in h or "ma can" in h or "ma nguon" in h or h == "code":
            matched["source_code"] = col
        elif "du an" in h or "project" in h:
            matched["project"] = col
        elif h == "toa" or "toa nha" in h or h == "block":
            matched["building"] = col
        elif h == "tang" or h == "floor":
            matched["floor"] = col
        elif "phong ngu" in h or h == "pn" or "loai phong" in h:
            matched["bedrooms"] = col
        elif "so can" in h or "can ho" in h or "ma phong" in h:
            matched["unit"] = col
        elif "ve sinh" in h or h in ("vs", "wc") or "phong tam" in h:
            matched["bathrooms"] = col
        elif "dien tich" in h or h == "dt" or "m2" in h:
            matched["area"] = col
        elif "option" in h or "noi that" in h:
            matched["option"] = col
        elif "gia" in h and ("$" in h or "usd" in h):
            matched["price_usd"] = col
        elif "gia" in h:
            matched["price_vnd"] = col
        elif "hoa hong" in h or h == "hh":
            matched["commission"] = col
        elif h == "hd" or "hop dong" in h:
            matched["hd"] = col
        elif "ngay check" in h or "ngay cap nhat" in h or "ngay ktra" in h or "check date" in h:
            matched["check_date"] = col
        elif h == "tt" or "tinh trang" in h:
            matched["tt"] = col
        elif "anh" in h or "hinh" in h or "photo" in h or "drive" in h or "media" in h:
            matched["image"] = col
        elif "note" in h or "ghi chu" in h:
            matched["note"] = col
        elif "trang thai" in h or h == "status":
            matched["status"] = col
    return matched


def _map_header_columns(header_cells: Dict[str, str]) -> Dict[str, str]:
    """Ánh xạ tên cột động dựa theo header (tránh đụng độ cột mặc định khi đổi thứ tự cột)."""
    default_cols = {
        "district": "",
        "source_code": "A",
        "project": "B",
        "building": "C",
        "floor": "D",
        "unit": "E",
        "bedrooms": "F",
        "bathrooms": "G",
        "area": "H",
        "option": "I",
        "price_vnd": "J",
        "price_usd": "K",
        "commission": "L",
        "hd": "M",
        "check_date": "N",
        "tt": "O",
        "image": "P",
        "note": "Q",
        "status": "R",
    }
    col_map = dict(default_cols)
    matched = _match_header_columns(header_cells)
    used_cols = set(matched.values())
    # Giải phóng các cột mặc định bị chiếm bởi cột khác ở sheet mẫu tùy biến
    for key, default_col in list(col_map.items()):
        if key not in matched and default_col in used_cols:
            col_map[key] = ""
    col_map.update(matched)
    return col_map


def _build_sheet_xml(rows: List[Tuple[List[str], int]]) -> str:
    row_chunks: List[str] = []
    for r_idx, (cells, style_idx) in enumerate(rows, start=1):
        c_chunks: List[str] = []
        s_attr = f' s="{style_idx}"' if style_idx else ""
        for c_idx, val in enumerate(cells):
            ref = f"{chr(65 + c_idx)}{r_idx}"
            esc = _xml_escape(str(val or ""))
            c_chunks.append(
                f'<c r="{ref}"{s_attr} t="inlineStr"><is><t>{esc}</t></is></c>'
            )
        row_chunks.append(f'<row r="{r_idx}">{"".join(c_chunks)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_chunks)}</sheetData>'
        "</worksheet>"
    )


def build_template_xlsx_bytes() -> bytes:
    """Tạo file mẫu `.xlsx` chuẩn cho chức năng đồng bộ Google Sheets (3 tab: Cầu Giấy, Nam Từ Liêm, Hướng dẫn)."""
    hdr = list(TEMPLATE_HEADERS)
    cg_rows = [
        (hdr, 1),
        (
            [
                "725CG",
                "D'Capitale Trần Duy Hưng",
                "C1",
                "Trung",
                "1205",
                "2",
                "2",
                "72",
                "Full nội thất đẹp",
                "18000000",
                "",
                "1 tháng",
                "Vào luôn",
                "16/12/2026",
                "Trống",
                "https://drive.google.com/drive/folders/THAY_ID_THU_MUC_ANH",
                "View thoáng, không nuôi pet",
                "Trống",
            ],
            0,
        ),
        (
            [
                "726CG",
                "Indochina Plaza (IPH)",
                "West",
                "Cao",
                "1802",
                "2+1",
                "2",
                "98",
                "Đủ đồ cao cấp",
                "",
                "1100$",
                "1 tháng",
                "Cuối tháng",
                "15/12/2026",
                "Trống",
                "https://drive.google.com/drive/folders/THAY_ID_THU_MUC_ANH_2",
                "Hỗ trợ khách nước ngoài",
                "Trống",
            ],
            0,
        ),
    ]
    ntl_rows = [
        (hdr, 1),
        (
            [
                "801NTL",
                "Vinhomes Smart City",
                "S2.01",
                "15",
                "1508",
                "Studio",
                "1",
                "32",
                "Full đồ mới",
                "9500000",
                "",
                "1 tháng",
                "Vào luôn",
                "16/12/2026",
                "Trống",
                "https://drive.google.com/drive/folders/THAY_ID_THU_MUC_ANH_3",
                "",
                "Trống",
            ],
            0,
        ),
    ]
    guide_rows = [
        (["HƯỚNG DẪN SỬ DỤNG FILE MẪU GOOGLE SHEETS — TP SOURCE SYNC"], 1),
        (["1. Mỗi tab tương ứng 1 Quận (VD: Cầu Giấy, Nam Từ Liêm, Tây Hồ...). Nếu gộp chung 1 tab, thêm cột 'Quận' để tool tự phân loại."], 0),
        (["2. Bắt buộc có ít nhất 'Mã hàng' hoặc 'Dự Án'. Nên điền đủ: Giá (VND hoặc $), Diện tích, Ngày check (dd/mm/yyyy), Trạng thái, Ảnh."], 0),
        (["3. Cột 'Ảnh': dán link thư mục Google Drive (drive.google.com/drive/folders/...) hoặc link ảnh trực tiếp, hoặc chèn Hyperlink vào chữ."], 0),
        (["4. Khi đưa lên Google Sheets: bật Chia sẻ -> 'Bất kỳ ai có đường liên kết đều có thể xem', rồi dán link vào tool."], 0),
        (["5. Tool tự bỏ qua tab 'Hướng dẫn' này khi đọc bảng tính."], 0),
    ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet3.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>"
            '<sheet name="Cầu Giấy" sheetId="1" r:id="rId1"/>'
            '<sheet name="Nam Từ Liêm" sheetId="2" r:id="rId2"/>'
            '<sheet name="Hướng dẫn" sheetId="3" r:id="rId3"/>'
            "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2">'
            '<font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><color rgb="FF92400E"/><name val="Calibri"/></font>'
            "</fonts>"
            '<fills count="3">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFFEF3C7"/></patternFill></fill>'
            "</fills>"
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
            "</cellXfs>"
            "</styleSheet>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", _build_sheet_xml(cg_rows))
        zf.writestr("xl/worksheets/sheet2.xml", _build_sheet_xml(ntl_rows))
        zf.writestr("xl/worksheets/sheet3.xml", _build_sheet_xml(guide_rows))
    return buf.getvalue()


def write_template_xlsx(dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(build_template_xlsx_bytes())
    return dest_path


def parse_xlsx_bytes(
    xlsx_bytes: bytes,
    spreadsheet_id: str,
    *,
    usd_to_vnd: float = 25500.0,
) -> Tuple[List[str], List[SheetApartmentRow]]:
    """
    Đọc file XLSX xuất từ Google Sheets (bằng stdlib zipfile + ElementTree),
    giữ nguyên toàn bộ tab quận, hyperlink ẩn trong `_rels`, và các công thức HYPERLINK.
    """
    if not xlsx_bytes or not xlsx_bytes.startswith(b"PK"):
        raise ValueError("Dữ liệu tải về không phải định dạng Excel (.xlsx) hợp lệ.")

    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        names = set(zf.namelist())
        sst: List[str] = []
        if "xl/sharedStrings.xml" in names:
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root.findall("main:si", _XL_NS):
                txt = "".join(t.text or "" for t in si.findall(".//main:t", _XL_NS))
                sst.append(txt)

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        wb_rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        wb_rel_map = {
            rel.attrib["Id"]: rel.attrib["Target"]
            for rel in wb_rels_root
            if "Id" in rel.attrib and "Target" in rel.attrib
        }

        sheet_names: List[str] = []
        all_rows: List[SheetApartmentRow] = []

        for sh in wb_root.findall(".//main:sheet", _XL_NS):
            raw_sheet_name = sh.attrib.get("name", "")
            clean_sheet_name = re.sub(r"\s+", " ", raw_sheet_name).strip()
            if fold_vi(clean_sheet_name) in _IGNORED_SHEET_NAMES:
                continue
            rid = sh.attrib.get(_R_ID_ATTR, "")
            target = wb_rel_map.get(rid, "")
            if not target:
                continue
            if not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
            if target not in names:
                continue

            ws_root = ET.fromstring(zf.read(target))
            rels_path = target.replace("worksheets/", "worksheets/_rels/") + ".rels"
            h_rels: Dict[str, str] = {}
            if rels_path in names:
                for rel in ET.fromstring(zf.read(rels_path)):
                    if "Id" in rel.attrib:
                        h_rels[rel.attrib["Id"]] = rel.attrib.get("Target", "")

            cell_links: Dict[str, str] = {}
            for hl in ws_root.findall(".//main:hyperlink", _XL_NS):
                ref = hl.attrib.get("ref", "")
                hrid = hl.attrib.get(_R_ID_ATTR, "")
                link_target = h_rels.get(hrid, hl.attrib.get("location", ""))
                if ref and link_target:
                    cell_links[ref] = link_target.strip()

            xml_rows = ws_root.findall(".//main:sheetData/main:row", _XL_NS)
            if not xml_rows:
                continue

            def _extract_row(row_el: ET.Element) -> Tuple[Dict[str, str], Dict[str, str]]:
                vals: Dict[str, str] = {}
                links: Dict[str, str] = {}
                for c in row_el.findall("main:c", _XL_NS):
                    ref = c.attrib.get("r", "")
                    m_col = _COL_LETTER_RE.match(ref)
                    if not m_col:
                        continue
                    col = m_col.group(0)
                    ctype = c.attrib.get("t", "")
                    v = c.find("main:v", _XL_NS)
                    f = c.find("main:f", _XL_NS)
                    is_el = c.find("main:is", _XL_NS)
                    val = ""
                    if ctype == "s" and v is not None and v.text is not None:
                        idx = int(v.text)
                        val = sst[idx] if 0 <= idx < len(sst) else ""
                    elif ctype == "inlineStr" and is_el is not None:
                        val = "".join(t.text or "" for t in is_el.findall(".//main:t", _XL_NS))
                    elif v is not None and v.text is not None:
                        val = v.text
                    formula_txt = f.text if (f is not None and f.text) else ""
                    disp, f_link = _format_cell_display(val, formula_txt)
                    vals[col] = disp
                    if ref in cell_links:
                        links[col] = cell_links[ref]
                    elif f_link:
                        links[col] = f_link
                return vals, links

            # Dò tìm hàng tiêu đề trong tối đa 5 dòng đầu (hỗ trợ sheet có banner/tiêu đề trên cùng)
            best_header_idx = 0
            best_header_vals: Dict[str, str] = {}
            best_matches = -1
            for h_idx, h_el in enumerate(xml_rows[:5]):
                h_vals, _ = _extract_row(h_el)
                m_cnt = len(_match_header_columns(h_vals))
                if m_cnt > best_matches:
                    best_matches = m_cnt
                    best_header_idx = h_idx
                    best_header_vals = h_vals
            if best_matches < 2:
                continue

            sheet_names.append(clean_sheet_name)
            cmap = _map_header_columns(best_header_vals)

            for row_el in xml_rows[best_header_idx + 1:]:
                row_num = int(row_el.attrib.get("r") or 0)
                rmap, rlinks = _extract_row(row_el)

                source_code = _clean_excel_scalar(rmap.get(cmap.get("source_code", ""), ""))
                project = re.sub(r"\s+", " ", rmap.get(cmap.get("project", ""), "")).strip()
                if not source_code and not project:
                    continue

                building = _clean_excel_scalar(rmap.get(cmap.get("building", ""), ""))
                floor_label = _clean_excel_scalar(rmap.get(cmap.get("floor", ""), ""))
                unit_number = _clean_excel_scalar(rmap.get(cmap.get("unit", ""), ""))
                bedrooms_raw = _clean_excel_scalar(rmap.get(cmap.get("bedrooms", ""), ""))
                bathrooms_raw = _clean_excel_scalar(rmap.get(cmap.get("bathrooms", ""), ""))
                area = parse_sheet_area_sqm(rmap.get(cmap.get("area", ""), ""))
                option_raw = rmap.get(cmap.get("option", ""), "").strip()
                price_vnd_raw = rmap.get(cmap.get("price_vnd", ""), "").strip()
                price_usd_raw = rmap.get(cmap.get("price_usd", ""), "").strip()
                commission = parse_sheet_commission(rmap.get(cmap.get("commission", ""), ""))
                hd_raw = rmap.get(cmap.get("hd", ""), "").strip()
                # Convert Excel serial in HD if numeric
                if re.fullmatch(r"\d+(?:\.\d+)?", hd_raw):
                    iso_hd = parse_sheet_date_iso(hd_raw)
                    if iso_hd:
                        hd_raw = f"Trống {iso_hd[8:10]}/{iso_hd[5:7]}/{iso_hd[:4]}"
                check_date_iso = parse_sheet_date_iso(rmap.get(cmap.get("check_date", ""), ""))
                tt_raw = rmap.get(cmap.get("tt", ""), "").strip()
                status_raw = rmap.get(cmap.get("status", ""), "").strip()
                note_raw = rmap.get(cmap.get("note", ""), "").strip()
                row_district_raw = rmap.get(cmap.get("district", ""), "").strip()

                img_col = cmap.get("image", "")
                image_link = rlinks.get(img_col, "").strip() if img_col else ""
                if not image_link and img_col:
                    raw_img_txt = rmap.get(img_col, "").strip()
                    if raw_img_txt.startswith(("http://", "https://")):
                        image_link = raw_img_txt

                price_millions, price_note, is_sale_price = parse_sheet_price_millions(
                    price_vnd_raw, price_usd_raw, usd_to_vnd=usd_to_vnd
                )
                is_available, is_rented, status_label = classify_sheet_status(
                    tt_raw, status_raw
                )
                district = map_sheet_district(row_district_raw or clean_sheet_name, project)
                room_type = parse_sheet_room_type(bedrooms_raw, floor_label)

                combined_cat = fold_vi(f"{project} {floor_label} {unit_number}")
                if any(k in combined_cat for k in ("shophouse", "shop house", "van phong", "office")):
                    category = "office"
                else:
                    category = "condo"

                tags: List[str] = []
                combined_tags = fold_vi(f"{option_raw} {note_raw} {project}")
                if "view ho" in combined_tags:
                    tags.append("lake_view")
                if any(k in combined_tags for k in ("nuoi pet", "pet friendly", "thu cung", "cho meo")):
                    tags.append("pet_friendly")

                warnings: List[str] = []
                if not image_link:
                    warnings.append("Không có link ảnh")
                if price_millions <= 0:
                    warnings.append("Thiếu giá")
                if is_sale_price:
                    warnings.append("Giá bán (>200tr)")
                if area <= 0:
                    warnings.append("Thiếu DT")

                dedupe_key = build_sheet_dedupe_key(
                    spreadsheet_id=spreadsheet_id,
                    source_code=source_code,
                    project=project,
                    building=building,
                    unit_number=unit_number,
                    price_millions=price_millions,
                )

                all_rows.append(
                    SheetApartmentRow(
                        spreadsheet_id=spreadsheet_id,
                        sheet_name=clean_sheet_name,
                        row_number=row_num,
                        dedupe_key=dedupe_key,
                        source_code=source_code,
                        project=project,
                        building=building,
                        floor_label=floor_label,
                        unit_number=unit_number,
                        bedrooms_raw=bedrooms_raw,
                        bathrooms_raw=bathrooms_raw,
                        area=area,
                        option_raw=option_raw,
                        price_vnd_raw=price_vnd_raw,
                        price_usd_raw=price_usd_raw,
                        price_millions=price_millions,
                        price_note=price_note,
                        is_sale_price=is_sale_price,
                        commission=commission,
                        hd_raw=hd_raw,
                        check_date_iso=check_date_iso,
                        tt_raw=tt_raw,
                        status_raw=status_raw,
                        is_available=is_available,
                        is_rented=is_rented,
                        status_label=status_label,
                        image_link=image_link,
                        note_raw=note_raw,
                        district=district,
                        category=category,
                        room_type=room_type,
                        tags=tags,
                        warnings=warnings,
                    )
                )

    return sheet_names, _dedupe_sheet_rows(all_rows)


def _row_quality_score(row: SheetApartmentRow) -> tuple[int, str]:
    score = (
        (100 if row.is_available else (20 if not row.is_rented else 0))
        + (20 if row.image_link else 0)
        + (10 if row.check_date_iso else 0)
        + (2 if row.note_raw else 0)
        + (1 if row.hd_raw else 0)
    )
    return (score, row.check_date_iso or "")


def _dedupe_sheet_rows(rows: List[SheetApartmentRow]) -> List[SheetApartmentRow]:
    """Khử dòng trùng `dedupe_key` trong cùng bảng tính, giữ bản có chất lượng cao nhất."""
    deduped: List[SheetApartmentRow] = []
    pos_by_key: Dict[str, int] = {}
    for row in rows:
        prev_idx = pos_by_key.get(row.dedupe_key)
        if prev_idx is None:
            pos_by_key[row.dedupe_key] = len(deduped)
            deduped.append(row)
        elif _row_quality_score(row) > _row_quality_score(deduped[prev_idx]):
            deduped[prev_idx] = row
    return deduped


def row_to_apartment_dict(
    row: SheetApartmentRow,
    *,
    default_phone: str = "",
    default_verify_date: str = "",
) -> Tuple[Dict[str, Any], int, List[str], str]:
    """
    Chuyển 1 dòng Google Sheets thành payload `apartment` chuẩn Apartment01 (`DraftApartmentData`),
    kèm `(parse_confidence, missing_fields, raw_text)`.
    """
    project = row.project.strip()
    building = row.building.strip()

    if building and fold_vi(building) not in fold_vi(project):
        display_title = f"{project} - Tòa {building}".strip(" -")
    else:
        display_title = project or f"Căn hộ {row.district or row.source_code}".strip()

    exact_parts = [project]
    if building and fold_vi(building) not in fold_vi(project):
        exact_parts.append(f"Tòa {building}")
    if row.floor_label:
        fl = row.floor_label.strip()
        if fold_vi(fl).startswith("tang") or fold_vi(fl) == "shophouse":
            exact_parts.append(fl)
        else:
            exact_parts.append(f"Tầng {fl}")
    if row.unit_number:
        exact_parts.append(f"Căn {row.unit_number}")
    exact_address = " - ".join(p for p in exact_parts if p) or display_title

    if building and row.unit_number:
        room_name = f"{building}-{row.unit_number}"
    else:
        room_name = row.unit_number or building

    detail_lines: List[str] = []
    if project:
        detail_lines.append(f"Dự án: {project} ({row.district})")
    if building or row.floor_label:
        b_txt = f"Tòa {building}" if building else ""
        f_txt = f"Tầng {row.floor_label}" if row.floor_label else ""
        detail_lines.append(" · ".join(x for x in (b_txt, f_txt) if x))

    design_parts: List[str] = []
    if row.bedrooms_raw:
        design_parts.append(
            row.bedrooms_raw if "studio" in fold_vi(row.bedrooms_raw) else f"{row.bedrooms_raw} PN"
        )
    if row.bathrooms_raw:
        design_parts.append(f"{row.bathrooms_raw} VS")
    if row.area > 0:
        design_parts.append(f"{row.area:g} m²")
    if design_parts:
        detail_lines.append(f"Thiết kế: {' · '.join(design_parts)}")

    if row.option_raw:
        detail_lines.append(f"Nội thất: {row.option_raw}")
    if row.price_millions > 0:
        p_line = f"Giá thuê: {row.price_millions:g} triệu/tháng"
        if row.price_note:
            p_line += f" ({row.price_note})"
        detail_lines.append(p_line)
    if row.hd_raw or row.tt_raw:
        avail_txt = " / ".join(x for x in (row.tt_raw, row.hd_raw) if x)
        detail_lines.append(f"Tình trạng: {avail_txt}")
    if row.commission:
        detail_lines.append(f"Hoa hồng: {row.commission}")
    if row.note_raw:
        detail_lines.append(f"Ghi chú: {row.note_raw}")
    if row.source_code:
        detail_lines.append(f"Mã Nguồn: {row.source_code}")

    details_text = "\n".join(detail_lines).strip()
    phone_norm = normalize_phone_list(default_phone) or str(default_phone or "").strip()
    checked_at = (
        row.check_date_iso
        or (default_verify_date or "").strip()
        or today_vietnam_iso()
    )

    apt_dict: Dict[str, Any] = {
        "title": display_title[:300],
        "sourceCode": row.source_code[:100],
        "roomName": room_name[:100],
        "category": row.category,
        "roomType": row.room_type,
        "district": row.district,
        "area": row.area,
        "price": row.price_millions,
        "commission": row.commission,
        "details": details_text[:50000],
        "address": exact_address[:500],
        "landlordPhoneNumber": phone_norm,
        "status": "rented" if row.is_rented else "available",
        "tags": list(row.tags),
        "imageUrls": [],
        "serviceFees": "",
        "electricityFee": "",
        "waterFee": "",
        "internetFee": "",
        "deposit": DEFAULT_DEPOSIT,
        "minimumLease": DEFAULT_MINIMUM_LEASE,
        "availabilityCheckedAt": checked_at,
        "furniture": row.option_raw,
        "notes": row.note_raw,
    }

    confidence, missing_fields = compute_parse_confidence(apt_dict)
    raw_lines = [
        f"Sheet: {row.sheet_name} (Dòng {row.row_number})",
        f"Mã hàng: {row.source_code}",
        f"Dự Án: {project}",
        f"Tòa: {building} | Tầng: {row.floor_label} | Căn: {row.unit_number}",
        f"PN: {row.bedrooms_raw} | VS: {row.bathrooms_raw} | DT: {row.area:g}m2",
        f"Option: {row.option_raw}",
        f"Giá VND: {row.price_vnd_raw} | Giá $: {row.price_usd_raw}",
        f"Hoa hồng: {row.commission} | HD: {row.hd_raw}",
        f"Ngày check: {row.check_date_iso} | TT: {row.tt_raw} | Trạng thái: {row.status_raw}",
        f"Link ảnh: {row.image_link}",
        f"Note: {row.note_raw}",
    ]
    return apt_dict, confidence, missing_fields, "\n".join(raw_lines)


def fetch_google_sheet_xlsx(
    url_or_id: str,
    *,
    timeout_s: float = 25.0,
) -> Tuple[str, bytes]:
    raw = str(url_or_id or "").strip().strip('"').strip("'")
    if raw.lower().endswith(".xlsx"):
        local_p = Path(raw)
        if local_p.is_file():
            content = local_p.read_bytes()
            if not content.startswith(b"PK"):
                raise ValueError("File .xlsx nội bộ không đúng định dạng Excel hợp lệ.")
            lid = hashlib.sha1(str(local_p.resolve()).encode("utf-8")).hexdigest()[:12]
            return f"local_{lid}", content

    sid = extract_spreadsheet_id(raw)
    if not sid:
        raise ValueError(
            "Link Google Sheets không hợp lệ. Vui lòng dán link dạng "
            "https://docs.google.com/spreadsheets/d/<ID>/edit hoặc đường dẫn file .xlsx"
        )
    export_url = f"https://docs.google.com/spreadsheets/d/{sid}/export?format=xlsx"
    with httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(timeout_s, connect=12.0),
        headers=_DEFAULT_HEADERS,
    ) as client:
        resp = client.get(export_url)
        if resp.status_code in (401, 403):
            raise RuntimeError(
                "Google Sheets đang để riêng tư (403). Hãy bật chia sẻ "
                "'Bất kỳ ai có đường liên kết đều có thể xem'."
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Không tải được Google Sheets (HTTP {resp.status_code})."
            )
        content = resp.content
        if not content.startswith(b"PK"):
            raise RuntimeError(
                "Google Sheets yêu cầu đăng nhập hoặc không cho phép xuất file XLSX công khai."
            )
        return sid, content


def parse_drive_embedded_folder_html(html_text: str) -> Tuple[List[Tuple[str, str]], int]:
    """
    Trích danh sách `(file_id, file_name)` ảnh từ HTML `embeddedfolderview` của Google Drive.
    Trả về `(image_entries, skipped_video_count)`.
    """
    entries = re.findall(
        r'id="entry-([a-zA-Z0-9_-]+)".*?class="flip-entry-title">([^<]+)<',
        html_text,
        re.S,
    )
    images: List[Tuple[str, str]] = []
    skipped_videos = 0
    for fid, raw_name in entries:
        fname = html.unescape(raw_name).strip()
        ext = Path(fname.lower()).suffix
        if ext in VIDEO_EXTS:
            skipped_videos += 1
            continue
        if ext in IMAGE_EXTS or not ext:
            images.append((fid, fname or f"{fid}.jpg"))
    return images, skipped_videos


def list_drive_folder_images(
    image_link: str,
    *,
    client: Optional[httpx.Client] = None,
) -> Tuple[List[Tuple[str, str]], int]:
    """
    Hỗ trợ:
      - Link thư mục Google Drive: `drive.google.com/drive/folders/<ID>`
      - Link 1 file Google Drive: `drive.google.com/file/d/<ID>`
      - Link ảnh trực tiếp (`http(s)://...jpg/png/webp`)
    Trả về: `(list_of_(file_id_or_url, filename), skipped_video_count)`.
    """
    url = str(image_link or "").strip()
    if not url:
        return [], 0

    folder_id = extract_drive_folder_id(url)
    if folder_id:
        view_url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
        own_client = client is None
        http = client or httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(20.0, connect=10.0),
            headers=_DEFAULT_HEADERS,
        )
        try:
            resp = http.get(view_url)
            if resp.status_code in (401, 403):
                raise RuntimeError("Thư mục Google Drive đang bị khóa quyền xem.")
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Không đọc được thư mục Google Drive (HTTP {resp.status_code})."
                )
            return parse_drive_embedded_folder_html(resp.text)
        finally:
            if own_client:
                http.close()

    file_id = extract_drive_file_id(url)
    if file_id:
        return [(file_id, f"{file_id}.jpg")], 0

    if url.startswith(("http://", "https://")):
        fname = Path(url.split("?", 1)[0]).name or "image.jpg"
        return [(f"url::{url}", fname)], 0

    return [], 0


def _verify_image_bytes(raw: bytes) -> bool:
    if not raw or len(raw) < 256:
        return False
    head = raw[:16]
    is_magic = (
        head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"\x89PNG\r\n\x1a\n")
        or (head.startswith(b"RIFF") and head[8:12] == b"WEBP")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or head.startswith(b"BM")
        or (b"ftyp" in head[4:12])
    )
    if not is_magic:
        return False
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.verify()
        return True
    except Exception:
        return False


def _sanitize_filename(name: str, fallback: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "").strip())
    return clean or fallback


def _download_single_drive_entry(
    idx: int,
    entry_id: str,
    filename: str,
    dest_dir: Path,
    max_width: int,
    stop_event: Optional[threading.Event],
    client: Optional[httpx.Client] = None,
) -> Optional[Path]:
    if stop_event and stop_event.is_set():
        return None

    if entry_id.startswith("url::"):
        urls = [entry_id[5:]]
    else:
        urls = [
            f"https://lh3.googleusercontent.com/d/{entry_id}=s{max_width}",
            f"https://drive.google.com/uc?export=download&id={entry_id}",
        ]

    own_client = client is None
    http = client or httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(22.0, connect=8.0),
        headers=_DEFAULT_HEADERS,
    )
    try:
        for u in urls:
            if stop_event and stop_event.is_set():
                return None
            try:
                resp = http.get(u)
                if resp.status_code != 200:
                    continue
                ct = (resp.headers.get("content-type") or "").lower()
                if "text/html" in ct:
                    continue
                raw = resp.content
                if not _verify_image_bytes(raw):
                    continue
                safe_name = _sanitize_filename(filename, f"img_{idx:02d}.jpg")
                if not Path(safe_name).suffix:
                    safe_name += ".jpg"
                out_path = dest_dir / f"{idx:02d}_{safe_name}"
                out_path.write_bytes(raw)
                return out_path
            except Exception:
                continue
    finally:
        if own_client:
            http.close()
    return None


def download_drive_images(
    entries: List[Tuple[str, str]],
    dest_dir: Path,
    *,
    max_images: int = 20,
    max_width: int = 1600,
    max_workers: int = 6,
    client: Optional[httpx.Client] = None,
    stop_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> Tuple[List[Path], int]:
    """
    Tải song song tối đa `max_images` ảnh từ Google Drive về `dest_dir`, giữ nguyên thứ tự gốc.
    Trả về: `(downloaded_paths, failed_count)`.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    selected = list(entries[: max(1, int(max_images or 20))])
    total = len(selected)
    if total == 0:
        return [], 0

    results: List[Optional[Path]] = [None] * total
    completed = 0
    lock = threading.Lock()

    own_client = client is None
    shared_client = client or httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(22.0, connect=8.0),
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=10),
        headers=_DEFAULT_HEADERS,
    )

    def _task(pos: int, eid: str, fname: str) -> None:
        nonlocal completed
        path = _download_single_drive_entry(
            pos + 1, eid, fname, dest_dir, max_width, stop_event, client=shared_client
        )
        with lock:
            results[pos] = path
            completed += 1
            if on_progress:
                on_progress(completed, total)

    try:
        workers = max(1, min(int(max_workers or 6), total))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_task, pos, eid, fname)
                for pos, (eid, fname) in enumerate(selected)
            ]
            for fut in futures:
                fut.result()
    finally:
        if own_client:
            shared_client.close()

    downloaded = [p for p in results if p is not None and p.is_file()]
    failed = total - len(downloaded)
    return downloaded, failed
