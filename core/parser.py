from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

TARGET_PACKAGE = "com.lionking.landapp"
VN_TZ = timezone(timedelta(hours=7))

HANOI_DISTRICTS: List[str] = [
    "Ba Đình",
    "Hoàn Kiếm",
    "Tây Hồ",
    "Cầu Giấy",
    "Đống Đa",
    "Hai Bà Trưng",
    "Thanh Xuân",
    "Hoàng Mai",
    "Long Biên",
    "Nam Từ Liêm",
    "Bắc Từ Liêm",
    "Hà Đông",
]

SOURCE_CODE_DISTRICT_PREFIXES: List[Tuple[str, str]] = [
    ("HBT", "Hai Bà Trưng"),
    ("NTL", "Nam Từ Liêm"),
    ("BTL", "Bắc Từ Liêm"),
    ("DD", "Đống Đa"),
    ("BD", "Ba Đình"),
    ("HK", "Hoàn Kiếm"),
    ("TH", "Tây Hồ"),
    ("CG", "Cầu Giấy"),
    ("TX", "Thanh Xuân"),
    ("HM", "Hoàng Mai"),
    ("LB", "Long Biên"),
    ("HD", "Hà Đông"),
]

# Từ điển đường/phố nổi bật theo quận để suy luận quận khi tin gốc không ghi tên quận
STREET_TO_DISTRICT_HINTS: List[Tuple[str, str]] = [
    ("hoan kiem", "Hoàn Kiếm"),
    ("ly nam de", "Hoàn Kiếm"),
    ("yet kieu", "Hoàn Kiếm"),
    ("tran hung dao", "Hoàn Kiếm"),
    ("hang bai", "Hoàn Kiếm"),
    ("trang tien", "Hoàn Kiếm"),
    ("hang bong", "Hoàn Kiếm"),
    ("hang gai", "Hoàn Kiếm"),
    ("hang dao", "Hoàn Kiếm"),
    ("cua dong", "Hoàn Kiếm"),
    ("cua nam", "Hoàn Kiếm"),
    ("phung hung", "Hoàn Kiếm"),
    ("phan chu trinh", "Hoàn Kiếm"),
    ("ly thuong kiet", "Hoàn Kiếm"),
    ("hai ba trung", "Hoàn Kiếm"),  # Phố Hai Bà Trưng thuộc Hoàn Kiếm nếu không ghi quận Hai Bà Trưng
    ("nguyen huu huan", "Hoàn Kiếm"),
    ("hang bac", "Hoàn Kiếm"),
    ("hang ma", "Hoàn Kiếm"),
    ("hang buom", "Hoàn Kiếm"),
    ("nguyen du", "Hai Bà Trưng"),
    ("ba trieu", "Hai Bà Trưng"),
    ("pho hue", "Hai Bà Trưng"),
    ("bach mai", "Hai Bà Trưng"),
    ("minh khai", "Hai Bà Trưng"),
    ("kim nguu", "Hai Bà Trưng"),
    ("lac trung", "Hai Bà Trưng"),
    ("lo duc", "Hai Bà Trưng"),
    ("tran khat chan", "Hai Bà Trưng"),
    ("dai co viet", "Hai Bà Trưng"),
    ("kim ma", "Ba Đình"),
    ("dao tan", "Ba Đình"),
    ("lieu giai", "Ba Đình"),
    ("doi can", "Ba Đình"),
    ("ngoc ha", "Ba Đình"),
    ("hoang hoa tham", "Ba Đình"),
    ("linh lang", "Ba Đình"),
    ("van cao", "Ba Đình"),
    ("giang vo", "Ba Đình"),
    ("nguyen chi thanh", "Đống Đa"),
    ("chua boc", "Đống Đa"),
    ("thai ha", "Đống Đa"),
    ("tay son", "Đống Đa"),
    ("kham thien", "Đống Đa"),
    ("ton duc thang", "Đống Đa"),
    ("xa dan", "Đống Đa"),
    ("lang ha", "Đống Đa"),
    ("duong lang", "Đống Đa"),
    ("yen lang", "Đống Đa"),
    ("chua lang", "Đống Đa"),
    ("hao nam", "Đống Đa"),
    ("o cho dua", "Đống Đa"),
    ("xuan dieu", "Tây Hồ"),
    ("au co", "Tây Hồ"),
    ("to ngoc van", "Tây Hồ"),
    ("quang an", "Tây Hồ"),
    ("dang thai mai", "Tây Hồ"),
    ("lac long quan", "Tây Hồ"),
    ("trich sai", "Tây Hồ"),
    ("thuy khue", "Tây Hồ"),
    ("vo chi cong", "Tây Hồ"),
    ("xuan thuy", "Cầu Giấy"),
    ("cau giay", "Cầu Giấy"),
    ("tran thai tong", "Cầu Giấy"),
    ("duy tan", "Cầu Giấy"),
    ("trung kinh", "Cầu Giấy"),
    ("hoang quoc viet", "Cầu Giấy"),
    ("dich vong", "Cầu Giấy"),
    ("nguyen khang", "Cầu Giấy"),
    ("nguyen chanh", "Cầu Giấy"),
    ("nguyen ngoc vu", "Cầu Giấy"),
    ("quan nhan", "Thanh Xuân"),
    ("nguyen trai", "Thanh Xuân"),
    ("le van luong", "Thanh Xuân"),
    ("khuat duy tien", "Thanh Xuân"),
    ("vu trong phung", "Thanh Xuân"),
    ("hoang dao thuy", "Thanh Xuân"),
    ("bui xuong trach", "Thanh Xuân"),
    ("khuong trung", "Thanh Xuân"),
    ("khuong dinh", "Thanh Xuân"),
    ("khuong ha", "Thanh Xuân"),
    ("ha dinh", "Thanh Xuân"),
    ("chinh kinh", "Thanh Xuân"),
    ("giap nhat", "Thanh Xuân"),
    ("nhan hoa", "Thanh Xuân"),
    ("hoang van thai", "Thanh Xuân"),
    ("vuong thua vu", "Thanh Xuân"),
    ("nguyen xien", "Thanh Xuân"),
    ("nguy nhu kon tum", "Thanh Xuân"),
    ("trieu khuc", "Thanh Xuân"),
    ("giap nhi", "Hoàng Mai"),
    ("dinh cong", "Hoàng Mai"),
    ("linh dam", "Hoàng Mai"),
    ("tan mai", "Hoàng Mai"),
    ("truong dinh", "Hoàng Mai"),
    ("tam trinh", "Hoàng Mai"),
    ("my dinh", "Nam Từ Liêm"),
    ("me tri", "Nam Từ Liêm"),
    ("le duc tho", "Nam Từ Liêm"),
    ("ham nghi", "Nam Từ Liêm"),
    ("phung khoang", "Nam Từ Liêm"),
    ("co nhue", "Bắc Từ Liêm"),
    ("pham van dong", "Bắc Từ Liêm"),
    ("van quan", "Hà Đông"),
    ("mo lao", "Hà Đông"),
    ("quang trung ha dong", "Hà Đông"),
    ("to huu", "Hà Đông"),
    ("nguyen van cu", "Long Biên"),
    ("ngoc lam", "Long Biên"),
    ("bo de", "Long Biên"),
]

_STANDARD_CODE_RE = re.compile(r"^[A-ZÀ-ỸĐ]{1,4}\d{2,6}[A-Z0-9]*$", re.IGNORECASE)


def format_source_code(raw: str = "") -> str:
    """
    Chuẩn hóa Mã Nguồn theo quy ước website Apartment01 (`hasHyphenSourceCode`):
      - Mã quận chuẩn dạng ngắn (VD: ĐĐ0124, BĐ0042, TH0590, HBT012): giữ nguyên.
      - Mã có tên nhân sự (có khoảng trắng, tên người, hoặc dấu '-'):
        * Nếu đã có dấu '-' (VD: 'QUANG HUY-43', 'NHUNG KD1-55'): chuẩn hóa có space quanh dấu '-' -> 'QUANG HUY - 43'.
        * Nếu chưa có dấu '-' (VD: 'QUANG HUY 43', 'QUANG HUY'): tự đặt ' - ' trước phần số cuối (hoặc ' - ' ở cuối nếu chỉ có tên) -> 'QUANG HUY - 43', 'QUANG HUY - '.
    """
    cleaned = re.sub(r"\s+", " ", strip_stray_quotes(raw)).strip()
    if not cleaned:
        return ""

    # Mã quận ngắn chuẩn (không khoảng trắng, không dấu '-', 1-4 chữ cái + số) -> giữ nguyên
    if "-" not in cleaned and " " not in cleaned and _STANDARD_CODE_RE.match(cleaned):
        prefix = re.match(r"^([A-ZÀ-ỸĐ]{1,4})\d+", cleaned, re.IGNORECASE)
        if prefix:
            p_fold = fold_vi(prefix.group(1)).upper()
            known_prefixes = {p for p, _ in SOURCE_CODE_DISTRICT_PREFIXES}
            if p_fold in known_prefixes:
                return cleaned

    # Đã có dấu '-' -> chuẩn hóa khoảng trắng ' - ' quanh dấu gạch ngang
    if "-" in cleaned:
        parts = [p.strip() for p in cleaned.split("-")]
        if len(parts) >= 2 and parts[-1] == "":
            head = " - ".join(p for p in parts[:-1] if p)
            return f"{head} - " if head else cleaned
        joined = " - ".join(p for p in parts if p)
        return joined

    # Chưa có dấu '-' nhưng là mã nhân sự (có space, hoặc tên riêng kèm số như 'HUY01')
    m_space_tail = re.match(r"^(.+?)\s+([A-Z0-9]*\d+[A-Z0-9]*)$", cleaned, re.IGNORECASE)
    if m_space_tail:
        return f"{m_space_tail.group(1).strip()} - {m_space_tail.group(2).strip()}"

    m_attached = re.match(r"^([A-ZÀ-ỸĐ]{4,})(\d+[A-Z0-9]*)$", cleaned, re.IGNORECASE)
    if m_attached:
        return f"{m_attached.group(1).strip()} - {m_attached.group(2).strip()}"

    # Chỉ có tên nhân sự (VD: 'QUANG HUY') -> thêm ' - ' ở cuối để website nhận diện đúng mã nhân sự
    return f"{cleaned} - "

DEFAULT_DEPOSIT = "1 tháng tiền nhà"
DEFAULT_MINIMUM_LEASE = "1 năm"

_UPPERCASE_TOKENS = {
    "KDT",
    "KĐT",
    "CHDV",
    "CCM",
    "CCMN",
    "VIP",
    "VN",
    "HN",
    "TPHN",
    "TT",
}

_PRESERVE_CODE_RE = re.compile(
    r"^(?:CT|HH|NO|N0|VP|BT|LK|TT|NV|NT|OT|S|R|P|T|A|B|C|D|E|G|H|M|W)\d+[A-Z0-9.]*$",
    re.IGNORECASE,
)


def fold_vi(value: str = "") -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.replace("đ", "d").replace("Đ", "d").lower()


def today_vietnam_iso(now: Optional[datetime] = None) -> str:
    dt = (now or datetime.now(VN_TZ)).astimezone(VN_TZ)
    return dt.strftime("%Y-%m-%d")


def format_iso_vn(iso_str: str = "") -> str:
    """Chuyển ISO UTC (VD '2026-12-06T17:06:24+00:00') sang giờ Việt Nam 'HH:MM:SS dd/mm/yyyy'."""
    s = str(iso_str or "").strip()
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(VN_TZ).strftime("%H:%M:%S %d/%m/%Y")
    except ValueError:
        return s[:19].replace("T", " ")


def format_storage_limit_mb(limit_mb: int) -> str:
    mb = int(limit_mb or 0)
    if mb <= 0:
        return "Không giới hạn"
    if mb >= 1024:
        gb = mb / 1024.0
        return f"{int(gb)} GB" if gb.is_integer() else f"{gb:.1f} GB"
    return f"{mb} MB"


def _tokenize_search_vi(text: str) -> List[str]:
    s = fold_vi(text)
    s = re.sub(r"[/\\⁄∕|,\-_?.:;()\[\]{}#]+", " ", s)
    s = re.sub(r"(^|\s)(ngo|ngach|hem|kiet|so|sn)(\d)", r"\1\2 \3", s)
    s = re.sub(r"(\d)(?=[a-z]{3,})", r"\1 ", s)
    return [t for t in s.split() if t]


def matches_slash_search(query: str, *fields: Any) -> bool:
    """
    Tìm kiếm thông minh kiểu BĐS: gõ '12 đào tấn' khớp cả '12/34/5 Đào Tấn', '12/34Đào Tấn', 'Ngõ 12 Đào Tấn'
    mà không lẫn nhầm '120 Đào Tấn'.
    """
    q_raw = str(query or "").strip()
    if not q_raw:
        return True
    q_tokens = _tokenize_search_vi(q_raw)
    if not q_tokens:
        return True
    joined = " ".join(str(f or "") for f in fields if f)
    q_digits = re.sub(r"\D", "", q_raw)
    if len(q_digits) >= 6 and q_digits in re.sub(r"\D", "", joined):
        return True
    hay_words = _tokenize_search_vi(joined)
    if not hay_words:
        return False
    has_alpha = any(re.search(r"[a-z]", t) for t in q_tokens)
    for tok in q_tokens:
        if tok in hay_words:
            continue
        if has_alpha and re.match(r"^\d{1,3}$", tok):
            if any(re.match(rf"^{re.escape(tok)}[a-z]$", w) for w in hay_words):
                continue
            return False
        if not any(tok in w for w in hay_words):
            return False
    return True


def smart_title_case_vi(text: str) -> str:
    """Chuyển chuỗi ALL CAPS hoặc all lowercase sang Title Case tiếng Việt tự nhiên."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""

    letters = [ch for ch in cleaned if ch.isalpha()]
    if not letters:
        return cleaned

    upper_ratio = sum(1 for ch in letters if ch.isupper()) / len(letters)
    lower_ratio = sum(1 for ch in letters if ch.islower()) / len(letters)

    # Nếu đã có viết hoa hỗn hợp hợp lý thì chỉ chuẩn hóa khoảng trắng và chữ cái đầu
    # Ngoại lệ: nếu vẫn còn >= 2 từ thuần chữ IN HOA dài >= 2 ký tự (VD "Ngõ 48 CHÙA HÀ", "Ngõ 575/10 KIM MÃ")
    # thì vẫn tiếp tục chuẩn hóa Title Case cho phần tên phố.
    all_caps_words = [
        w for w in cleaned.split(" ")
        if len(w) >= 2
        and w.isalpha()
        and w.isupper()
        and w.upper() not in _UPPERCASE_TOKENS
        and not _PRESERVE_CODE_RE.match(w)
    ]
    if 0.08 < upper_ratio < 0.78 and lower_ratio > 0.2 and len(all_caps_words) < 2:
        return cleaned[0].upper() + cleaned[1:]

    words = cleaned.split(" ")
    out: List[str] = []
    for idx, word in enumerate(words):
        if not word:
            continue
        # Tách dấu câu đầu/cuối
        m = re.match(r"^([^0-9A-Za-zÀ-ỹĐđ]*)([0-9A-Za-zÀ-ỹĐđ/.-]+)([^0-9A-Za-zÀ-ỹĐđ]*)$", word)
        if not m:
            out.append(word)
            continue
        lead, core, trail = m.groups()
        core_upper = core.upper()
        if core_upper in _UPPERCASE_TOKENS or _PRESERVE_CODE_RE.match(core):
            out.append(f"{lead}{core_upper}{trail}")
        elif "/" in core:
            parts = core.split("/")
            fmt_parts = [
                p.upper() if re.match(r"^\d+[A-Za-z]+$", p) else (p[0].upper() + p[1:].lower() if p else "")
                for p in parts
            ]
            out.append(f"{lead}{'/'.join(fmt_parts)}{trail}")
        elif re.match(r"^\d+[A-Za-z]+$", core):
            out.append(f"{lead}{core.upper()}{trail}")
        else:
            low = core.lower()
            if idx > 0 and low in ("và", "của", "tại", "gần"):
                out.append(f"{lead}{low}{trail}")
            else:
                out.append(f"{lead}{low[0].upper()}{low[1:]}{trail}")
    return " ".join(out)


_ROOM_TYPE_PATTERN = (
    r"(?:căn\s*hộ\s*|can\s*ho\s*|phòng\s*|phong\s*)?"
    r"(?:"
    r"studio|duplex|penthouse|homestay|"
    r"gác\s*xép|gac\s*xep|có\s*xép|co\s*xep|thông\s*tầng|thong\s*tang|"
    r"khép\s*kín|khep\s*kin|"
    r"[1-5]\s*n\s*[1-2]\s*[kbw]|[1-5]n[1-2][kbw]|1k1b|"
    r"[1-5]\s*ngủ\s*[1-2]?\s*(?:khách|bếp|khach|bep)|"
    r"[1-5]\s*ngu\s*[1-2]?\s*(?:khach|bep)|"
    r"[1-5]\s*pn(?:\s*[1-2]\s*pk)?|"
    r"[1-5]\s*(?:phòng\s*ngủ|phong\s*ngu|ngủ|ngu)"
    r")"
    r"(?:\s+\d+(?:[.,]\d+)?\s*m[²2]?)?"
)

_ROOM_NUM_PATTERN = (
    r"(?:"
    r"(?:phòng|phong|p\.)\s*(?:tầng|tang|lầu|lau)\s*(?:\d+[a-zA-Z]?(?:\s*[,/&+–-]\s*\d+[a-zA-Z]?)*|tum|lửng|lung|trệt|tret|thượng|thuong|mái|mai|gác|gac)|"
    r"(?:phòng|phong|p\.)\s*[a-zA-Z]?\d+[a-zA-Z0-9]*(?:\s*[,/&+]\s*[a-zA-Z]?\d+[a-zA-Z0-9]*)*|"
    r"\bp\s*\d+[a-zA-Z]?(?:\s*[,/&+]\s*p?\s*\d+[a-zA-Z]?)*|"
    r"(?:tầng|tang|lầu|lau)\s*(?:\d+[a-zA-Z]?(?:\s*[,/&+–-]\s*\d+[a-zA-Z]?)*|tum|lửng|lung|trệt|tret|thượng|thuong|mái|mai|gác|gac)"
    r")"
)

_PAREN_ROOM_OR_TYPE_RE = re.compile(
    rf"\s*[\(\[]\s*(?:{_ROOM_NUM_PATTERN}|{_ROOM_TYPE_PATTERN})\s*[\)\]]",
    re.IGNORECASE,
)
_LEAD_ROOM_OR_TYPE_RE = re.compile(
    rf"^(?:{_ROOM_NUM_PATTERN}|{_ROOM_TYPE_PATTERN})\s*(?:[-–—,:;|]\s*|\s+(?=(?:số|so|sn|ngõ|ngo|ngách|ngach|hẻm|hem|phố|pho|đường|duong|\d)))",
    re.IGNORECASE,
)
_TRAIL_SEP_ROOM_OR_TYPE_RE = re.compile(
    rf"\s*[-–—,:;|/]\s*(?:{_ROOM_NUM_PATTERN}|{_ROOM_TYPE_PATTERN})\s*$",
    re.IGNORECASE,
)
_TRAIL_SPACE_ROOM_OR_TYPE_RE = re.compile(
    rf"\s+(?:{_ROOM_NUM_PATTERN}|{_ROOM_TYPE_PATTERN})\s*$",
    re.IGNORECASE,
)
_BARE_ROOM_FLOOR_RE = re.compile(
    r"^(?:"
    r"(?:(?:phòng|phong|p|tầng|tang|t|lầu|lau|l|căn|can)\s*\.?\s*)?"
    r"[a-z]?\d{1,4}[a-z]?"
    r"(?:\s*[,/&+–-]\s*(?:(?:phòng|phong|p|tầng|tang|t|lầu|lau|l)\s*\.?\s*)?[a-z]?\d{1,4}[a-z]?)*|"
    r"(?:(?:phòng|phong|p)\s*\.?\s*)?(?:tầng|tang|lầu|lau)\s*(?:tum|lửng|lung|trệt|tret|thượng|thuong|mái|mai|gác|gac)|"
    r"studio|duplex|penthouse|gác\s*xép|gac\s*xep|[1-5]\s*n\s*[1-2]\s*[kbw]|[1-5]\s*pn"
    r")$",
    re.IGNORECASE,
)


def is_bare_room_or_floor_label(text: str, room_name: str = "") -> bool:
    """
    Trả về True khi tiêu đề trên thẻ danh sách TP Source thực chất chỉ là tên phòng / tầng / dạng phòng
    (VD: '503', '302', '301,401', '402A', 'P.603', 'Tầng 5', 'T5') chứ không chứa tên đường/phố.
    """
    cleaned = re.sub(r"\s+", " ", strip_stray_quotes(text)).strip(" ,;:-–—|")
    if not cleaned:
        return False

    norm_text = re.sub(r"[^a-z0-9]+", "", fold_vi(cleaned))
    norm_room = re.sub(r"[^a-z0-9]+", "", fold_vi(room_name))
    if norm_room and norm_text:
        text_no_prefix = re.sub(r"^(?:phong|p|tang|t|lau|l)", "", norm_text)
        room_no_prefix = re.sub(r"^(?:phong|p|tang|t|lau|l)", "", norm_room)
        if norm_text == norm_room or (text_no_prefix and text_no_prefix == room_no_prefix):
            return True

    return bool(_BARE_ROOM_FLOOR_RE.match(cleaned))


def _strip_room_and_type_tokens(text: str, room_name: str = "") -> str:
    """Loại bỏ tên phòng, tầng (P.603, Phòng 301, Tầng 5) và dạng phòng (Studio, 1n1k, 2n1k, gác xép, Duplex...)."""
    work = re.sub(r"\s+", " ", strip_stray_quotes(text)).strip(" ,;-–—|")
    if not work:
        return ""

    rn = re.sub(r"\s+", " ", strip_stray_quotes(room_name)).strip()
    trail_room_re = (
        re.compile(
            rf"\s*[-–—,:;|]\s*(?:(?:phòng|phong|p\.?)\s*)?{re.escape(rn)}\s*$",
            re.IGNORECASE,
        )
        if rn
        else None
    )

    for _ in range(5):
        prev = work
        work = _PAREN_ROOM_OR_TYPE_RE.sub("", work).strip(" ,;-–—|")
        work = _LEAD_ROOM_OR_TYPE_RE.sub("", work).strip(" ,;-–—|")
        work = _TRAIL_SEP_ROOM_OR_TYPE_RE.sub("", work).strip(" ,;-–—|")
        if trail_room_re:
            work = trail_room_re.sub("", work).strip(" ,;-–—|")
        cand = _TRAIL_SPACE_ROOM_OR_TYPE_RE.sub("", work).strip(" ,;-–—|")
        if cand != work and sum(1 for c in cand if c.isalpha()) >= 3:
            work = cand
        if work == prev:
            break

    work = re.sub(r"\s*,\s*", ", ", work)
    work = re.sub(r"\s+", " ", work).strip(" ,;-–—|")
    return work


def sanitize_exact_address(address_full: str, *, room_name: str = "") -> str:
    """
    Làm sạch 'Địa chỉ chính xác' (ô nội bộ):
      - GIỮ NGUYÊN số nhà, ngách, ngõ, tên đường/phố, quận.
      - XÓA tên phòng / tầng (P.603, Phòng 301, Tầng 5...) và dạng phòng (Studio, 1n1k, 2n1k, gác xép, Duplex, 1PN...).
      - Gộp khoảng trắng thừa và bỏ dấu ngoặc kép CSV lạc.
    """
    raw = re.sub(r"\s+", " ", strip_stray_quotes(address_full)).strip(" ,;-–—|")
    if not raw:
        return ""
    cleaned = _strip_room_and_type_tokens(raw, room_name=room_name)
    if sum(1 for c in cleaned if c.isalpha()) >= 3:
        return cleaned
    return raw


def sanitize_display_address(
    address_full: str,
    district: str = "",
    *,
    strip_house_number: bool = True,
    strip_ngach_to_ngo: bool = True,
    room_name: str = "",
) -> str:
    """
    Xóa số nhà / địa chỉ chính xác, tên phòng, tầng và dạng phòng để làm 'Địa chỉ hiển thị' công khai.
    VD:
      - 'số 5 ngõ 523 kim mã'               -> 'Ngõ 523 Kim Mã'
      - 'Số 5, ngõ 523 Kim Mã, Ba Đình'     -> 'Ngõ 523 Kim Mã, Ba Đình'
      - '71 NGÕ 52 QUAN NHÂN - 2n1k - P.302'-> 'Ngõ 52 Quan Nhân'
      - '10 NGÕ 88/61 GIÁP NHỊ'             -> 'Ngõ 88/61 Giáp Nhị'
      - 'NGÕ 1194 ĐƯỜNG LÁNG'               -> 'Ngõ 1194 Đường Láng'
      - 'Số 12 ngách 25/3 ngõ 100 Xuân Thủy'-> 'Ngõ 100 Xuân Thủy'
      - '123 Nguyễn Trãi (Studio)'          -> 'Nguyễn Trãi'
      - 'Số 45A Phố Huế'                    -> 'Phố Huế'
      - '88/61/? GIÁP NHỊ'                  -> 'Giáp Nhị'
      - 'Ngõ 523 Kim Mã, số nhà 5'          -> 'Ngõ 523 Kim Mã'
      - 'Vinhomes Smart City'               -> 'Vinhomes Smart City'
    """
    raw = re.sub(r"\s+", " ", strip_stray_quotes(address_full)).strip(" ,;-")
    if not raw:
        return f"Căn hộ {district}".strip() if district else ""

    raw = raw.replace("⁄", "/").replace("∕", "/")

    # 1. Loại bỏ tên phòng, tầng & dạng phòng (kể cả khi giữ số nhà)
    stripped_meta = _strip_room_and_type_tokens(raw, room_name=room_name)
    work = stripped_meta if sum(1 for c in stripped_meta if c.isalpha()) >= 3 else raw

    if not strip_house_number:
        result = smart_title_case_vi(work)
        if len(result) < 5 and district:
            result = f"{result}, {district}"
        return result

    # 2. Bỏ số nhà ghi ở cuối sau dấu phẩy (VD: "Ngõ 523 Kim Mã, số nhà 5" -> "Ngõ 523 Kim Mã")
    work = re.sub(
        r"(?:,\s*|\s+-\s+|\s+)(?:số\s*nhà|so\s*nha|số|so|sn|nhà\s*số|nha\s*so|nhà|nha)\s*\.?\s*[0-9]+[a-zA-Z0-9/?.-]*\s*$",
        "",
        work,
        flags=re.IGNORECASE,
    ).strip(" ,;-")

    # 3. Tìm từ khóa 'ngõ' / 'ngo'
    ngo_match = re.search(r"\b(?:ngõ|ngo)\b", work, flags=re.IGNORECASE)
    ngach_match = re.search(r"\b(?:ngách|ngach|hẻm|hem|kiệt|kiet)\b", work, flags=re.IGNORECASE)

    if ngo_match and (strip_ngach_to_ngo or not ngach_match or ngo_match.start() < ngach_match.start()):
        candidate = work[ngo_match.start():].strip(" ,;-")
        # Nếu trước 'ngõ' là tên tòa/tập thể không phải số nhà/ngách thì giữ; thường trước ngõ là số nhà/ngách/hẻm
        prefix = work[:ngo_match.start()].strip(" ,;-")
        has_prefix_num = bool(prefix and re.search(r"[\d?]|\bsố\b|\bso\b|\bsn\b|\bnhà\b|\bnha\b", prefix, re.IGNORECASE))
        if not prefix or re.search(r"[\d?]|\bsố\b|\bso\b|\bsn\b|\bnhà\b|\bnha\b|\bngách\b|\bngach\b|\bhẻm\b|\bhem\b|\blô\b|\blo\b|\btt\b", prefix, re.IGNORECASE):
            if len(candidate) >= 4:
                work = candidate
                # Nếu KHÔNG có số nhà đứng trước 'ngõ' và sau 'ngõ ' là chuỗi xoẹt >= 3 tầng (VD: "Ngõ 92/31/2D Nguyễn Khánh Toàn")
                # thì bỏ tầng xoẹt cuối cùng (số nhà chính xác '2D') -> "Ngõ 92/31 Nguyễn Khánh Toàn"
                if not has_prefix_num:
                    m_ngo_chain = re.match(
                        r"^(?:ngõ|ngo)\s+([0-9]+[a-zA-Z]?(?:\s*/\s*[0-9a-zA-Z?]+){2,})(?:\s*,\s*|\s+)(.+)$",
                        work,
                        flags=re.IGNORECASE,
                    )
                    if m_ngo_chain:
                        segs = [s.strip() for s in m_ngo_chain.group(1).split("/") if s.strip()]
                        tail = m_ngo_chain.group(2).strip(" ,;-")
                        kept = [s for s in segs[:-1] if s != "?"]
                        if kept and sum(1 for c in tail if c.isalpha()) >= 4:
                            work = f"Ngõ {'/'.join(kept)} {tail}"
    elif ngach_match:
        prefix = work[:ngach_match.start()].strip(" ,;-")
        candidate = work[ngach_match.start():].strip(" ,;-")
        if not prefix or re.search(r"\d|\bsố\b|\bso\b|\bsn\b|\bnhà\b|\bnha\b", prefix, re.IGNORECASE):
            if len(candidate) >= 4:
                work = candidate
    else:
        # 4. Không có ngõ/ngách -> kiểm tra dạng chuỗi xoẹt ở đầu: "92/31/2D Nguyễn Khánh Toàn", "28B/14 Đê La Thành", "88/61/? GIÁP NHỊ", "466/? La Thành"
        # Quy tắc: đoạn xoẹt cuối cùng là số nhà chính xác -> bỏ đoạn cuối, phần còn lại chuyển thành "Ngõ <đoạn còn lại> <Tên phố>"
        m_slash_chain = re.match(
            r"^(?:(?:số\s*nhà|so\s*nha|nhà\s*số|nha\s*so|số|so|sn)\s*\.?\s*)?"
            r"([0-9]+[a-zA-Z]?(?:\s*/\s*[0-9a-zA-Z?]+)+)"
            r"(?:\s*,\s*|\s+)(.+)$",
            work,
            flags=re.IGNORECASE,
        )
        converted_slash = False
        if m_slash_chain:
            segs = [s.strip() for s in m_slash_chain.group(1).split("/") if s.strip()]
            street_tail = m_slash_chain.group(2).strip(" ,;-")
            kept = [s for s in segs[:-1] if s != "?"]
            if kept and sum(1 for c in street_tail if c.isalpha()) >= 4:
                work = f"Ngõ {'/'.join(kept)} {street_tail}"
                converted_slash = True

        if not converted_slash:
            # Số nhà đơn đứng thẳng ở đầu (không có xoẹt): "123 Nguyễn Trãi", "Số 45A Phố Huế", "? Bờ Sông Sét"
            stripped = re.sub(
                r"^(?:số\s*nhà|so\s*nha|nhà\s*số|nha\s*so|số|so|sn)\s*\.?\s*[0-9]+[a-zA-Z]?(?:[/-][0-9a-zA-Z?]+)*\s*(?:,\s*|\s+)",
                "",
                work,
                flags=re.IGNORECASE,
            ).strip(" ,;-")
            if stripped == work:
                stripped = re.sub(
                    r"^(?:[0-9]+[a-zA-Z]?(?:[/-][0-9a-zA-Z?]+)*(?:\s*\?\s*)?)\s*(?:,\s*|\s+)",
                    "",
                    work,
                    flags=re.IGNORECASE,
                ).strip(" ,;-")
            if sum(1 for c in stripped if c.isalpha()) >= 4:
                work = stripped

    # 5. Xóa lại phòng/tầng/dạng phòng nếu lộ ra sau khi cắt số nhà + xóa ký tự '?' lạc lõng
    re_cleaned = _strip_room_and_type_tokens(work, room_name=room_name)
    if sum(1 for c in re_cleaned if c.isalpha()) >= 3:
        work = re_cleaned
    work = re.sub(r"/\?+", "", work)
    work = re.sub(r"^\?+\s*", "", work)
    work = re.sub(r"\s+\?+\s*", " ", work)
    work = re.sub(r"\s*,\s*", ", ", work)
    work = re.sub(r"\s+", " ", work).strip(" ,;-")

    result = smart_title_case_vi(work)
    if len(result) < 5 and district:
        result = f"{result}, {district}" if result else f"Căn hộ {district}"
    return result


def strip_stray_quotes(value: str = "") -> str:
    out = str(value or "").strip()
    out = re.sub(r'^["“”]+', "", out)
    out = re.sub(r'["“”]+$', "", out)
    return out.strip()


# Regex nhận diện SĐT Việt Nam lạc trong dòng mô tả (tránh nhầm giá 9.500.000 hay ngày 05/12/2026)
_INLINE_VN_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?84|0)(?:3|5|7|8|9)(?:[\s.-]?\d){8}(?!\d)"
)
_INLINE_LANDLINE_RE = re.compile(
    r"(?<!\d)(?:\+?84|0)2(?:[\s.-]?\d){9}(?!\d)"
)

_KNOWN_FIELD_LABELS: List[Tuple[str, List[re.Pattern[str]]]] = [
    ("roomName", [re.compile(r"^tên phòng\s*:\s*(.*)$", re.IGNORECASE)]),
    ("addressFull", [re.compile(r"^địa chỉ(?:\s*full|\s*chính xác|\s*chi tiết)?\s*:\s*(.*)$", re.IGNORECASE)]),
    ("roomType", [
        re.compile(r"^loại căn hộ\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^loại phòng\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("design", [
        re.compile(r"^thiết kế\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^diện tích\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("furniture", [re.compile(r"^nội thất\s*:\s*(.*)$", re.IGNORECASE)]),
    ("services", [re.compile(r"^dịch vụ\s*:\s*(.*)$", re.IGNORECASE)]),
    ("price", [
        re.compile(r"^giá phòng\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^giá thuê\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("commission", [re.compile(r"^hoa hồng\s*:\s*(.*)$", re.IGNORECASE)]),
    ("notes", [
        re.compile(r"^lưu ý\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^ghi chú\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("landlordPhone", [
        re.compile(r"^số điện thoại(?:\s*chủ nhà|\s*liên hệ)?\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^sđt(?:\s*chủ nhà|\s*liên hệ)?\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^sdt(?:\s*chủ nhà|\s*liên hệ)?\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^liên hệ(?:\s*chủ nhà)?\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("sourceCode", [re.compile(r"^mã nguồn\s*:\s*(.*)$", re.IGNORECASE)]),
    ("district", [re.compile(r"^quận(?:/huyện)?\s*:\s*(.*)$", re.IGNORECASE)]),
    ("deposit", [
        re.compile(r"^đặt cọc\s*:\s*(.*)$", re.IGNORECASE),
        re.compile(r"^cọc\s*:\s*(.*)$", re.IGNORECASE),
    ]),
    ("minimumLease", [re.compile(r"^hợp đồng(?:\s*tối thiểu)?\s*:\s*(.*)$", re.IGNORECASE)]),
]


def _match_field_label(line: str) -> Optional[Tuple[str, str]]:
    for key, patterns in _KNOWN_FIELD_LABELS:
        for pat in patterns:
            m = pat.match(line)
            if m:
                return key, m.group(1).strip()
    return None


def sanitize_raw_details(
    raw_text: str,
    *,
    strip_address: bool = True,
    strip_phone: bool = True,
    keep_source_code: bool = True,
) -> str:
    """
    Làm sạch nội dung điền vào ô 'Thông tin căn hộ (tin gốc / mô tả thô)':
    - Xóa toàn bộ mục Địa chỉ full / Địa chỉ (kể cả dòng nối tiếp) nếu strip_address=True
    - Xóa toàn bộ mục Số điện thoại chủ nhà / SĐT và SĐT lạc trong dòng khác nếu strip_phone=True
    - Giữ lại Mã Nguồn nếu keep_source_code=True
    - Dọn dấu ngoặc kép CSV thừa (VD: '''\"\"\"Điện 4k5/số''' hoặc dòng '\"' lẻ)
    """
    normalized = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return ""

    kept_lines: List[str] = []
    current_key: Optional[str] = None

    for raw_line in normalized.split("\n"):
        trimmed = raw_line.strip()
        # Bỏ dòng chỉ chứa dấu ngoặc kép thừa
        if re.match(r'^["“”]+$', trimmed):
            continue

        matched = _match_field_label(trimmed)
        if matched:
            current_key, _ = matched

        if strip_address and current_key == "addressFull":
            continue
        if strip_phone and current_key == "landlordPhone":
            continue
        if not keep_source_code and current_key == "sourceCode":
            continue

        cleaned = re.sub(r'^([^:]{1,40}:\s*)["“”]+', r"\1", trimmed)
        cleaned = re.sub(r'^["“”]+', "", cleaned)
        cleaned = re.sub(r'["“”]+$', "", cleaned).strip()

        if strip_phone and cleaned:
            cleaned = _INLINE_VN_PHONE_RE.sub("", cleaned)
            cleaned = _INLINE_LANDLINE_RE.sub("", cleaned)
            cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;/-")
            # Nếu sau khi xóa SĐT dòng chỉ còn nhãn rỗng như "LH:" thì bỏ
            if re.match(r"^(?:lh|zalo|call|đt|dt|phone)\s*:?\s*$", cleaned, re.IGNORECASE):
                continue

        if not cleaned:
            if kept_lines and kept_lines[-1] != "":
                kept_lines.append("")
            continue
        kept_lines.append(cleaned)

    while kept_lines and kept_lines[-1] == "":
        kept_lines.pop()

    return "\n".join(kept_lines).strip()


def normalize_district(raw: str = "", source_code: str = "", extra_text: str = "") -> str:
    for text in (raw, extra_text):
        if not text:
            continue
        folded = fold_vi(text)
        for d in HANOI_DISTRICTS:
            if fold_vi(d) in folded:
                return d

    code_clean = re.sub(r"[^A-Z0-9]", "", fold_vi(source_code).upper())
    if code_clean:
        for prefix, district in SOURCE_CODE_DISTRICT_PREFIXES:
            if code_clean.startswith(prefix) and len(code_clean) > len(prefix):
                if code_clean[len(prefix)].isdigit():
                    return district

    # Fallback theo tên đường/phố Hà Nội nếu tin không ghi tên quận và mã nguồn là tên nhân sự
    for text in (raw, extra_text):
        if not text:
            continue
        folded = fold_vi(text)
        for street_kw, district in STREET_TO_DISTRICT_HINTS:
            if re.search(rf"\b{re.escape(street_kw)}\b", folded):
                return district
    return ""


def map_room_type(raw: str = "") -> str:
    folded = fold_vi(raw).strip()
    if not folded:
        return "other"
    if re.search(r"\bpenthouse\b", folded):
        return "penthouse"
    if re.search(r"\bduplex\b|gac\s*xep|\bxep\b|thong\s*tang", folded):
        return "duplex"
    if re.search(r"\bstudio\b|\b1k\b|khep\s*kin|1\s*phong\s*khong\s*ngan", folded):
        return "studio"
    m = re.search(r"\b([1-4])\s*n\s*1\s*k\b|\b([1-4])n1k\b", folded)
    if m:
        return f"{m.group(1) or m.group(2)}n1k"
    m2 = re.search(r"\b([1-4])\s*(?:pn|phong\s*ngu|ngu|n)\b", folded)
    if m2:
        return f"{m2.group(1)}n1k"
    return "other"


def parse_price_to_millions(raw: str = "") -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0

    # VD: 9.500.000 VND/tháng hoặc 12,000,000
    m = re.search(r"(\d{1,3}(?:[.,]\d{3}){2})", s)
    if m:
        vnd = int(re.sub(r"[.,]", "", m.group(1)))
        if vnd >= 500_000:
            return round(vnd / 1_000_000, 2)

    # VD: 9.5tr, 6tr8, 12,5 triệu
    m_tr = re.search(r"(\d+(?:[.,]\d+)?)\s*tr(?:iệu|ieu)?(?:\s*(\d))?", s, re.IGNORECASE)
    if m_tr:
        whole = m_tr.group(1).replace(",", ".")
        dec = m_tr.group(2)
        val = float(f"{whole}.{dec}") if (dec and "." not in whole) else float(whole)
        if 0.5 <= val <= 500:
            return round(val, 2)

    plain = re.sub(r"[^\d.]", "", s)
    if plain:
        try:
            val = float(plain)
            if val >= 500_000:
                return round(val / 1_000_000, 2)
            if 1 <= val <= 500:
                return round(val, 2)
        except ValueError:
            pass
    return 0.0


def parse_area_sqm(raw: str = "") -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*m(?:\s*[²2]|\b)", s, re.IGNORECASE)
    if m:
        val = float(m.group(1).replace(",", "."))
        if 5 <= val <= 2000:
            return round(val, 1)
    m2 = re.match(r"^~?\s*(\d{2,3}(?:[.,]\d+)?)\s*$", s)
    if m2:
        val = float(m2.group(1).replace(",", "."))
        if 5 <= val <= 2000:
            return round(val, 1)
    return 0.0


def normalize_phone_list(raw: str = "", max_phones: int = 5) -> str:
    """
    Trích tối đa 5 SĐT hợp lệ (8-15 chữ số), chuẩn hóa +84/84 -> 0...,
    khử trùng và nối bằng ', ' để <MultiPhoneInput> tự tách thành nhiều ô riêng.
    """
    s = str(raw or "").strip()
    if not s:
        return ""

    rough_parts = re.split(r"[,;\n/|]+|\s+[-–—]\s+|\s{2,}", s)
    phones: List[str] = []
    seen = set()

    for part in rough_parts:
        # Nhận diện chính xác SĐT di động VN (10 số) & cố định (11 số) để không gộp 2 số cách bởi 1 dấu cách
        explicit_vn = re.findall(
            r"(?<!\d)(?:(?:\+?84|0)(?:3|5|7|8|9)(?:[.\-()\s]?\d){8}|(?:\+?84|0)2(?:[.\-()\s]?\d){9})(?!\d)",
            part,
        )
        candidates = explicit_vn if explicit_vn else [part]
        for cand in candidates:
            digits = re.sub(r"\D", "", cand)
            if digits.startswith("84") and 10 <= len(digits) <= 12:
                digits = "0" + digits[2:]
            if 8 <= len(digits) <= 15 and digits not in seen:
                seen.add(digits)
                phones.append(digits)
                if len(phones) >= max_phones:
                    return ", ".join(phones)

    return ", ".join(phones)


_FEE_INCLUDED_RENT = "Đã bao gồm trong giá thuê"
_FEE_INCLUDED_SERVICE = "Đã bao gồm trong phí dịch vụ"
_FEE_FREE = "Miễn phí"

# Từ khóa đầu mỗi khoản phí (chịu lỗi chính tả tiếng Việt như "điên", "nươc", "mang", "dich vu", "dvc", "dv")
_FEE_SPLIT_KW = (
    r"(?:"
    r"(?:tiền|tien|phí|phi)\s+(?:điện|điên|dien|nước|nươc|nuoc|mạng|mang|wi-?fi|internet|net|dịch\s*vụ|dich\s*vu|dv|dvc|xe|gửi\s*xe|gui\s*xe|để\s*xe|de\s*xe|rác|rac|vệ\s*sinh|ve\s*sinh|pet|thú\s*cưng|thu\s*cung)|"
    r"(?:điện|điên|dien)(?!\s*(?:chung|hành\s*lang|hanh\s*lang|cầu\s*thang|cau\s*thang|thang\s*máy|thang\s*may|tòa\s*nhà|toa\s*nha|thoại|thoai))|"
    r"(?:nước|nươc|nuoc)(?!\s*(?:ngoài|ngoai|nóng|nong|uống|uong|lọc|loc))|"
    r"(?:mạng|mang|wi-?fi|internet|\bnet\b)|"
    r"(?:dịch\s*vụ|dich\s*vu|\bdvc\b|\bdv\b(?:\s*(?:chung|khác|khac|cơ\s*bản|co\s*ban|tòa\s*nhà|toa\s*nha))?)|"
    r"(?:gửi\s*xe|gui\s*xe|để\s*xe|de\s*xe|xe\s*máy|xe\s*may|xe\s*điện|xe\s*dien|ô\s*tô|o\s*to|\bxe\b\s*[:=0-9fFmM])|"
    r"(?:\bpet\b|thú\s*cưng|thu\s*cung)|"
    r"(?:free|miễn\s*phí|mien\s*phi|bao)\s+(?:điện|điên|dien|nước|nươc|nuoc|mạng|mang|wi-?fi|internet|net|dv|dvc|dịch\s*vụ|dich\s*vu|xe|gửi\s*xe)"
    r")"
)
_FEE_COMMA_SPLIT_RE = re.compile(rf"[,+]\s*(?={_FEE_SPLIT_KW})", re.IGNORECASE)
_FEE_DASH_SPLIT_RE = re.compile(rf"\s*[-–—]\s*(?={_FEE_SPLIT_KW})", re.IGNORECASE)


def format_vnd_dots(amount: int) -> str:
    return f"{int(amount):,}".replace(",", ".") + "đ"


def extract_fee_amount_vnd(text: str = "") -> Optional[int]:
    """
    Trích số tiền VND chính xác từ chuỗi phí (KHÔNG BAO GIỜ tự bịa/hardcode số).
    VD: '4k/số' -> 4000, '4k 1 số' -> 4000, '3k9' -> 3900, '4.k/số' -> 4000,
        '4,200 đ/1 Số' -> 4200, '200,000 / 1 Người' -> 200000, '4000đ/số' -> 4000.
    """
    s = str(text or "").strip()
    if not s:
        return None

    # 1. Số đầy đủ có dấu ngăn hàng nghìn (4.500, 4,200, 100.000, 200,000)
    m_full = re.search(r"(?<!\d)(\d{1,3}(?:[.,]\d{3})+)(?!\d)", s)
    if m_full:
        try:
            val = int(re.sub(r"[.,]", "", m_full.group(1)))
            if 500 <= val <= 50_000_000:
                return val
        except ValueError:
            pass

    # 2. Dạng viết gọn dính liền kiểu VN: 3k9 -> 3900, 4k5 -> 4500 (KHÔNG cho phép khoảng trắng để tránh nhầm '4k 1 số'!)
    m_k_glued = re.search(r"(?<!\d)(\d{1,4})[kK](\d)(?!\d)", s)
    if m_k_glued:
        val = int(m_k_glued.group(1)) * 1000 + int(m_k_glued.group(2)) * 100
        if 500 <= val <= 50_000_000:
            return val

    # 3. Dạng thập phân có k: 4.5k, 3,9k, 4.25k
    m_k_dec = re.search(r"(?<!\d)(\d{1,4})[.,](\d{1,2})\s*[kK](?![a-zA-Z0-9])", s)
    if m_k_dec:
        try:
            val = round(float(f"{m_k_dec.group(1)}.{m_k_dec.group(2)}") * 1000)
            if 500 <= val <= 50_000_000:
                return val
        except ValueError:
            pass

    # 4. Dạng nguyên có k hoặc dấu chấm lạc: 4k, 4.k/số, 35k 1 m3, 100K/P, 500k
    m_k_int = re.search(r"(?<!\d)(\d{1,4})\.?\s*[kK](?![a-zA-Z0-9])", s)
    if m_k_int:
        val = int(m_k_int.group(1)) * 1000
        if 500 <= val <= 50_000_000:
            return val

    # 5. Số triệu: 1.5tr, 1tr2
    m_tr = re.search(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*tr(?:iệu|ieu)?(?:\s*(\d))?(?!\d)", s, re.IGNORECASE)
    if m_tr:
        whole = m_tr.group(1).replace(",", ".")
        dec = m_tr.group(2)
        try:
            fval = float(f"{whole}.{dec}") if (dec and "." not in whole) else float(whole)
            val = round(fval * 1_000_000)
            if 50_000 <= val <= 50_000_000:
                return val
        except ValueError:
            pass

    # 6. Số nghìn viết chữ: 4 nghìn, 35 ngàn
    m_nghin = re.search(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:nghìn|nghin|ngàn|ngan)\b", s, re.IGNORECASE)
    if m_nghin:
        try:
            val = round(float(m_nghin.group(1).replace(",", ".")) * 1000)
            if 500 <= val <= 50_000_000:
                return val
        except ValueError:
            pass

    # 7. Số nguyên 4–7 chữ số trần: 4000đ/số, 100000/ng, 35000
    m_plain = re.search(r"(?<!\d)(\d{4,7})(?!\d)", s)
    if m_plain:
        val = int(m_plain.group(1))
        if 1000 <= val <= 50_000_000:
            return val

    return None


def normalize_fee_snippet_key(text: str = "") -> str:
    """Khóa chuẩn hóa cho bảng `fee_normalization_rules` (bỏ dấu thừa, gộp space, lowercase)."""
    s = re.sub(r"\s+", " ", strip_stray_quotes(fold_vi(text))).strip(" .,:;=-–—")
    s = re.sub(r"\s*/\s*", "/", s)
    return s[:80]


def is_same_fee_number(raw_or_draft: str = "", approved: str = "") -> bool:
    """
    Chốt bảo vệ khi tự học quy tắc định dạng phí:
      - CHỈ trả về True khi số tiền VND khớp nhau (VD: '4k/số' -> '4.000đ/kWh': 4000 == 4000)
        hoặc cả 2 đều không phải số (VD: 'giá dân' -> 'Theo hóa đơn nhà nước').
      - Nếu user sửa đổi giá thực tế của 1 căn (VD: '5k' -> '4.500đ/số': 5000 != 4500),
        trả về False để KHÔNG làm hỏng quy tắc cho các căn 5k khác!
    """
    a1 = extract_fee_amount_vnd(raw_or_draft)
    a2 = extract_fee_amount_vnd(approved)
    if a1 is None and a2 is None:
        return True
    if a1 is None or a2 is None:
        return False
    return a1 == a2


def _detect_fee_unit(raw_val: str, field: str, amount: int) -> str:
    folded = fold_vi(raw_val)
    if re.search(r"\bkwh\b|\bkw\b", folded):
        return "kWh"
    if re.search(r"(?:^|[\s/0-9])m\s*[3³]\b", folded):
        return "m³"
    if re.search(r"\bkhoi\b", folded):
        return "khối"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+)so\b|\bso\b", folded) and field in ("electricityFee", "waterFee"):
        return "số"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+|k\s*)(?:nguoi|người|ng\b|ng\.|pax|person)", folded) or re.search(r"\bnguoi\b", folded):
        return "người"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+)(?:phong|p\b|p\.|can\b|room)", folded) or re.search(r"\bphong\b", folded):
        return "phòng"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+)(?:xe|chiec)", folded) or (field == "vehicle" and "xe" in folded):
        return "xe"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+)(?:em|con|pet|be)", folded):
        return "em"
    if re.search(r"(?:/\s*(?:1\s*)?|\b1\s+)(?:thang|th\b|month)", folded):
        return "tháng"

    # Đơn vị mặc định hợp lý khi tin thô viết ngắn gọn không ghi đơn vị (VD: "điên 4k", "nước 30k", "mạng 100k")
    if field == "electricityFee":
        return "số"
    if field == "waterFee":
        return "m³" if amount <= 60_000 else "người"
    if field == "internetFee":
        return "phòng"
    if field == "serviceFees":
        return "phòng" if amount >= 250_000 else "người"
    if field == "vehicle":
        return "xe"
    if field == "pet":
        return "em"
    return ""


def readable_fee_value_vi(
    raw_val: str,
    field: str,
    *,
    learned_fee_rules: Optional[Dict[Tuple[str, str], str]] = None,
) -> str:
    """
    Chuẩn hóa giá trị 1 khoản phí sang tiếng Việt gọn đẹp, GIỮ NGUYÊN 100% con số từ tin thô.
    Nếu có `learned_fee_rules` khớp (và qua chốt `is_same_fee_number`), ưu tiên format user hay dùng.
    """
    clean = re.sub(r"\s+", " ", strip_stray_quotes(raw_val)).strip(" ,;:=–—-")
    if not clean:
        return ""
    folded = fold_vi(clean)

    # Kiểm tra rule tự học trực tiếp theo raw_val trước
    raw_key = normalize_fee_snippet_key(clean)
    if learned_fee_rules and raw_key:
        hit = learned_fee_rules.get((field, raw_key))
        if hit and is_same_fee_number(clean, hit):
            return hit

    # Cụm miễn phí / bao gồm / giá dân
    amt = extract_fee_amount_vnd(clean)
    if re.search(r"\b(?:trong\s*(?:phi\s*)?(?:dv|dvc|dich\s*vu)|chung\s*(?:dv|dvc|dich\s*vu)|bao\s*gom\s*trong\s*phi)\b", folded):
        out = _FEE_INCLUDED_SERVICE
    elif amt is None and re.search(r"\b(?:mien\s*phi|free)\b", folded):
        out = _FEE_FREE
    elif amt is None and re.search(r"\b(?:da\s*bao|bao\s*gom|bao\s+(?:dien|nuoc|mang|wifi|net|dv|dich\s*vu|xe))\b", folded):
        out = _FEE_INCLUDED_RENT
    elif amt is None and re.search(r"\b(?:gia\s*dan|nha\s*nuoc|hoa\s*don|cong\s*to|theo\s*dong\s*ho)\b", folded):
        if "gia dan" in folded and len(clean) <= 22:
            out = "Giá dân"
        elif "nha nuoc" in folded and len(clean) <= 28:
            out = "Giá nhà nước"
        else:
            out = clean[0].upper() + clean[1:]
    elif amt is not None:
        # Trường hợp xe/pet có mô tả điều kiện kép như "free 1 xe, xe 2 100k" -> giữ rõ ngữ cảnh
        if field == "vehicle" and re.search(r"\b(?:free|mien\s*phi)\b", folded) and re.search(r"xe\s*(?:2|thu\s*2|sau)", folded):
            out = re.sub(
                r"(?<!\d)(\d{1,4})\.?\s*[kK]\b",
                lambda m: format_vnd_dots(int(m.group(1)) * 1000),
                clean,
            )
            out = out[0].upper() + out[1:]
        else:
            unit = _detect_fee_unit(clean, field, amt)
            formatted_amt = format_vnd_dots(amt)
            out = f"{formatted_amt}/{unit}" if unit else formatted_amt
    else:
        out = clean[:100]

    # Kiểm tra lại rule tự học theo chuỗi đã format chuẩn (VD user thích "4.000đ/số" -> "4.000đ/kWh")
    if learned_fee_rules:
        fmt_key = normalize_fee_snippet_key(out)
        hit2 = learned_fee_rules.get((field, fmt_key))
        if hit2 and is_same_fee_number(clean, hit2):
            return hit2
    return out[:100]


def _merge_unclosed_parens(lines: List[str]) -> List[str]:
    merged: List[str] = []
    depth = 0
    for line in lines:
        if depth > 0 and merged:
            merged[-1] = f"{merged[-1]} {line}".strip()
        else:
            merged.append(line)
        depth += line.count("(") - line.count(")")
        if depth < 0:
            depth = 0
    return merged


def _split_outside_parens(text: str, pattern: re.Pattern[str]) -> List[str]:
    """Tách chuỗi theo regex `pattern` nhưng KHÔNG tách bên trong dấu ngoặc `(...)`."""
    parts: List[str] = []
    depth = 0
    last = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            m = pattern.match(text, i)
            if m and m.end() > m.start():
                seg = text[last:i].strip()
                if seg:
                    parts.append(seg)
                last = m.end()
                i = m.end()
                continue
        i += 1
    tail = text[last:].strip()
    if tail:
        parts.append(tail)
    return parts


def _is_combo_service_line(line: str) -> Optional[Tuple[str, bool, bool]]:
    """
    Nhận diện gói dịch vụ gộp, VD:
      - '300k/1 người: Nước, mạng, vs tòa nhà, thu rác'
      - 'Dịch vụ chung 300k/ng gồm nước, wifi, thang máy, vệ sinh'
    Trả về (amount_header, includes_water, includes_internet) hoặc None.
    """
    m = re.match(
        r"^(?:(?:phí\s*|phi\s*)?(?:dịch\s*vụ|dich\s*vu|dvc|dv)(?:\s*(?:chung|trọn\s*gói|tron\s*goi))?\s*[:=]?\s*)?"
        r"(\d[\d.,\s]*(?:[kK]\d?|[.,]\d{3}|đ|d|vnđ|vnd)?(?:\s*/\s*(?:1\s*)?[^\s:,()]{1,12}|\s+1\s+[^\s:,()]{1,12})?)"
        r"\s*(?::|\bbao\s*gồm\b|\bbao\s*gom\b|\bgồm\b|\bgom\b)\s*(.+)$",
        line.strip(),
        re.IGNORECASE,
    )
    if not m:
        return None
    header, body = m.group(1).strip(), m.group(2).strip()
    if extract_fee_amount_vnd(header) is None:
        return None
    fb = fold_vi(body)
    has_service_kw = bool(
        re.search(r"\b(?:vs|ve\s*sinh|rac|thu\s*rac|do\s*rac|thang\s*may|dien\s*chung|giat|say|hanh\s*lang|toa\s*nha|an\s*ninh)\b", fb)
    )
    has_water = bool(re.search(r"\b(?:nuoc|nươc)\b", fb))
    has_net = bool(re.search(r"\b(?:mang|wi-?fi|internet|net)\b", fb))
    # Phải có ít nhất 1 mục dịch vụ + (nước hoặc mạng) để chắc chắn là gói combo
    if has_service_kw and (has_water or has_net):
        return header, has_water, has_net
    # Hoặc không có số tiền riêng trong body và liệt kê cả nước + mạng
    if has_water and has_net and extract_fee_amount_vnd(body) is None:
        return header, True, True
    return None


def _normalize_deposit_text(raw_dep: str) -> str:
    clean = re.sub(r"\s+", " ", strip_stray_quotes(raw_dep)).strip(" ,;:=.-")
    if not clean:
        return ""
    folded = fold_vi(clean)
    m_num = re.match(r"^(\d+(?:[.,]\d+)?)\s*(?:thang|tháng|th\.?)?(?:\s*(?:tien\s*(?:nha|phong)|dong\s*\d+|thanh\s*toan\s*\d+))?$", folded)
    if m_num:
        n_txt = m_num.group(1).replace(".", ",")
        return f"{n_txt} tháng tiền nhà"
    m_cd = re.match(r"^(\d+)\s*(?:đóng|dong|tt|đ)\s*\d+", folded)
    if m_cd:
        return f"{m_cd.group(1)} tháng tiền nhà"
    return clean[:100]


def apply_smart_fee_defaults_dict(fees: Dict[str, str]) -> Dict[str, str]:
    """
    Khớp logic `fillMissingLeaseTerms(..., { applyDefaults: true })` trên website Apartment01:
      - Thiếu `waterFee` -> 'Đã bao gồm trong giá thuê'
      - Thiếu `serviceFees` -> 'Đã bao gồm trong giá thuê'
      - Thiếu `internetFee` -> 'Đã bao gồm trong phí dịch vụ' nếu có phí dịch vụ trả tiền, ngược lại 'Đã bao gồm trong giá thuê'
      - TUYỆT ĐỐI KHÔNG tự điền `electricityFee` khi tin thô không ghi!
    """
    out = dict(fees)
    svc = str(out.get("serviceFees") or "").strip()
    has_paid_svc = bool(svc) and svc not in (_FEE_INCLUDED_RENT, _FEE_FREE)
    if not str(out.get("waterFee") or "").strip():
        out["waterFee"] = _FEE_INCLUDED_RENT
    if not str(out.get("internetFee") or "").strip():
        out["internetFee"] = _FEE_INCLUDED_SERVICE if has_paid_svc else _FEE_INCLUDED_RENT
    if not svc:
        out["serviceFees"] = _FEE_INCLUDED_RENT
    return out


def extract_service_breakdown(
    services_text: str = "",
    notes_text: str = "",
    *,
    commission_text: str = "",
    apply_defaults: bool = False,
    learned_fee_rules: Optional[Dict[Tuple[str, str], str]] = None,
    return_raw_snippets: bool = False,
) -> Dict[str, Any]:
    """
    Tách & chuẩn hóa thông minh chi phí điện/nước/mạng/dịch vụ/xe/pet/cọc/HĐ từ tin thô TP Source.
    Hỗ trợ tách nhiều phí trên cùng 1 dòng (dấu `,`, `;`, `|`, `•`, `+`, `-` dính liền),
    lỗi chính tả tiếng Việt (`điên 4k`, `nươc`), dấu chấm/phẩy (`4.k/số`, `4,200 đ/1 Số`),
    lượng từ tự nhiên (`4k 1 số`, `35k 1 m3`), gói dịch vụ combo (`300k/1 người: Nước, mạng, vs...`)
    và quy tắc định dạng tự học (`learned_fee_rules`).
    """
    result: Dict[str, Any] = {
        "electricityFee": "",
        "waterFee": "",
        "internetFee": "",
        "serviceFees": "",
        "deposit": "",
        "minimumLease": "",
    }
    raw_snippets: Dict[str, str] = {}

    raw_lines = [
        strip_stray_quotes(re.sub(r"^[-•*+–—]\s*", "", line.strip()))
        for line in str(services_text or "").splitlines()
    ]
    raw_lines = [l for l in raw_lines if l]
    merged_lines = _merge_unclosed_parens(raw_lines)

    # Bước 1: tách từng dòng thành các segment phí độc lập (giữ nguyên gói combo & dấu ngoặc)
    segments: List[str] = []
    semi_re = re.compile(r"\s*[;|•]\s*")
    for line in merged_lines:
        for chunk in _split_outside_parens(line, semi_re):
            if _is_combo_service_line(chunk):
                segments.append(chunk)
                continue
            for dash_part in _split_outside_parens(chunk, _FEE_DASH_SPLIT_RE):
                if _is_combo_service_line(dash_part):
                    segments.append(dash_part)
                    continue
                for comma_part in _split_outside_parens(dash_part, _FEE_COMMA_SPLIT_RE):
                    cleaned_seg = re.sub(r"^[-•*+–—]\s*", "", comma_part).strip(" ,;")
                    if cleaned_seg:
                        segments.append(cleaned_seg)

    other_lines: List[str] = []
    seen_other: set[str] = set()

    def _add_service_line(text: str) -> None:
        t = text.strip()
        if not t:
            return
        k = fold_vi(t)
        if k not in seen_other:
            seen_other.add(k)
            other_lines.append(t)

    for seg in segments:
        folded = fold_vi(seg)

        # 0. Gói combo dịch vụ: "300k/1 người: Nước, mạng, vs tòa nhà, thu rác"
        combo = _is_combo_service_line(seg)
        if combo:
            hdr_amt, inc_w, inc_net = combo
            fmt_svc = readable_fee_value_vi(
                hdr_amt, "serviceFees", learned_fee_rules=learned_fee_rules
            )
            if fmt_svc:
                raw_snippets.setdefault("serviceFees", seg)
                _add_service_line(f"Dịch vụ: {fmt_svc}")
            if inc_w and not result["waterFee"]:
                result["waterFee"] = _FEE_INCLUDED_SERVICE
            if inc_net and not result["internetFee"]:
                result["internetFee"] = _FEE_INCLUDED_SERVICE
            continue

        # 1. Cụm đảo "free wifi" / "miễn phí mạng" / "bao nước" / "free gửi xe"
        m_rev = re.match(
            r"^(?:(free|miễn\s*phí|mien\s*phi)|(đã\s*bao|bao(?:\s*gồm)?))\s+(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_rev:
            label_val = _FEE_FREE if m_rev.group(1) else _FEE_INCLUDED_RENT
            target_f = fold_vi(m_rev.group(3))
            matched_rev = False
            if re.search(r"\b(?:dien|điện|điên)\b", target_f) and not result["electricityFee"]:
                result["electricityFee"] = label_val
                matched_rev = True
            if re.search(r"\b(?:nuoc|nươc)\b", target_f) and not result["waterFee"]:
                result["waterFee"] = label_val
                matched_rev = True
            if re.search(r"\b(?:mang|wi-?fi|internet|net)\b", target_f) and not result["internetFee"]:
                result["internetFee"] = label_val
                matched_rev = True
            if re.search(r"\b(?:dv|dvc|dich\s*vu)\b", target_f):
                _add_service_line(f"Dịch vụ: {label_val}")
                matched_rev = True
            if re.search(r"\b(?:xe|gui\s*xe|de\s*xe)\b", target_f):
                _add_service_line(f"Gửi xe: {readable_fee_value_vi(seg, 'vehicle', learned_fee_rules=learned_fee_rules)}")
                matched_rev = True
            if matched_rev:
                continue

        # 2. Điện nước gộp (VD: "Điện nước giá dân")
        m_ew = re.match(
            r"^(?:(?:tiền|tien|phí|phi)\s+)?(?:điện|điên|dien)\s*[,/&]?\s*(?:nước|nươc|nuoc)\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_ew and not result["electricityFee"] and not result["waterFee"]:
            val_raw = m_ew.group(1).strip()
            if val_raw and extract_fee_amount_vnd(val_raw) is None:
                v_e = readable_fee_value_vi(val_raw, "electricityFee", learned_fee_rules=learned_fee_rules)
                v_w = readable_fee_value_vi(val_raw, "waterFee", learned_fee_rules=learned_fee_rules)
                result["electricityFee"] = v_e
                result["waterFee"] = v_w
                raw_snippets["electricityFee"] = val_raw
                raw_snippets["waterFee"] = val_raw
                continue

        # 3. Tiền điện (chịu typo 'điên', 'dien'; tránh 'điện chung')
        m_elec = re.match(
            r"^(?:(?:tiền|tien|phí|phi)\s+)?(?:điện|điên|dien)(?!\s*(?:chung|hành\s*lang|hanh\s*lang|cầu\s*thang|cau\s*thang|thang\s*máy|thang\s*may|tòa\s*nhà|toa\s*nha|thoại|thoai))\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_elec and not result["electricityFee"]:
            val_raw = m_elec.group(1).strip()
            if val_raw and (
                extract_fee_amount_vnd(val_raw) is not None
                or re.search(r"gia dan|nha nuoc|bao gom|bao|free|mien|theo|hoa don|cong to", fold_vi(val_raw))
            ):
                raw_snippets["electricityFee"] = val_raw
                result["electricityFee"] = readable_fee_value_vi(
                    val_raw, "electricityFee", learned_fee_rules=learned_fee_rules
                )
                continue

        # 4. Tiền nước (chịu typo 'nươc', 'nuoc'; tránh 'nước ngoài', 'nước nóng')
        m_water = re.match(
            r"^(?:(?:tiền|tien|phí|phi)\s+)?(?:nước|nươc|nuoc)(?!\s*(?:ngoài|ngoai|nóng|nong|uống|uong|lọc|loc))\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_water and not result["waterFee"]:
            val_raw = m_water.group(1).strip()
            if val_raw and (
                extract_fee_amount_vnd(val_raw) is not None
                or re.search(r"gia dan|nha nuoc|bao gom|bao|free|mien|theo|hoa don|trong dv|trong phi|chung dv", fold_vi(val_raw))
            ):
                raw_snippets["waterFee"] = val_raw
                result["waterFee"] = readable_fee_value_vi(
                    val_raw, "waterFee", learned_fee_rules=learned_fee_rules
                )
                continue

        # 5. Mạng / Wifi / Internet
        m_net = re.match(
            r"^(?:(?:tiền|tien|phí|phi)\s+)?(?:mạng|mang|wi-?fi|internet|net)\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_net and not result["internetFee"]:
            val_raw = m_net.group(1).strip()
            if val_raw:
                raw_snippets["internetFee"] = val_raw
                result["internetFee"] = readable_fee_value_vi(
                    val_raw, "internetFee", learned_fee_rules=learned_fee_rules
                )
                continue

        # 6. Gửi xe (giữ dòng riêng gọn đẹp)
        m_veh = re.match(
            r"^(?:(?:tiền|tien|phí|phi)\s+)?(?:gửi\s*xe|gui\s*xe|để\s*xe|de\s*xe|xe\s*máy|xe\s*may|xe\s*điện|xe\s*dien|ô\s*tô|o\s*to|xe)\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_veh and (
            extract_fee_amount_vnd(m_veh.group(1)) is not None
            or re.search(r"\b(?:free|mien\s*phi|bao\s*gom)\b", fold_vi(m_veh.group(1)))
        ):
            v_val = readable_fee_value_vi(
                m_veh.group(1).strip(), "vehicle", learned_fee_rules=learned_fee_rules
            )
            _add_service_line(f"Gửi xe: {v_val}")
            continue

        # 7. Phụ phí thú cưng / pet (giữ dòng riêng nếu có giá tiền)
        m_pet = re.match(
            r"^(?:(?:phí|phi)\s+)?(?:pet|thú\s*cưng|thu\s*cung)\s*[:=\-]?\s*(.+)$",
            seg,
            re.IGNORECASE,
        )
        if m_pet and extract_fee_amount_vnd(m_pet.group(1)) is not None:
            p_val = readable_fee_value_vi(
                m_pet.group(1).strip(), "pet", learned_fee_rules=learned_fee_rules
            )
            _add_service_line(f"Pet: {p_val}")
            continue

        # 8. Dịch vụ chung / dịch vụ khác / dòng liệt kê thang máy, vệ sinh, rác, giặt sấy -> rút gọn 'Dịch vụ: <giá>/<đơn vị>'
        m_svc = re.match(
            r"^(?:(?:phí|phi)\s+)?(?:dịch\s*vụ(?:\s*(?:khác|chung|cơ\s*bản|tòa\s*nhà))?|dich\s*vu(?:\s*(?:khac|chung))?|dvc|dv(?:\s*(?:chung|khác|khac))?)\s*[:=\-]?\s*(.*)$",
            seg,
            re.IGNORECASE,
        )
        if m_svc:
            val_part = m_svc.group(1).strip()
            if not val_part:
                continue
            # Nếu trong ngoặc/mô tả DV có ghi kèm "bao nước"/"gồm wifi"
            vf = fold_vi(val_part)
            if re.search(r"\b(?:nuoc|nươc)\b", vf) and not result["waterFee"] and extract_fee_amount_vnd(val_part):
                result["waterFee"] = _FEE_INCLUDED_SERVICE
            if re.search(r"\b(?:mang|wi-?fi|internet|net)\b", vf) and not result["internetFee"] and extract_fee_amount_vnd(val_part):
                result["internetFee"] = _FEE_INCLUDED_SERVICE
            amt_svc = extract_fee_amount_vnd(val_part)
            if amt_svc is not None or re.search(r"\b(?:free|mien\s*phi|bao\s*gom)\b", vf):
                fmt_svc = readable_fee_value_vi(
                    val_part, "serviceFees", learned_fee_rules=learned_fee_rules
                )
                raw_snippets.setdefault("serviceFees", val_part)
                _add_service_line(f"Dịch vụ: {fmt_svc}")
            else:
                _add_service_line(val_part)
            continue

        is_verbose_svc = bool(
            re.search(
                r"\b(?:thang\s*may|ve\s*sinh|\bvs\b|do\s*rac|thu\s*rac|\brac\b|dien\s*chung|giat\s*say|may\s*giat|hanh\s*lang|don\s*dep|khoa\s*van\s*tay)\b",
                folded,
            )
        )
        if is_verbose_svc and extract_fee_amount_vnd(seg) is not None:
            fmt_svc = readable_fee_value_vi(
                seg, "serviceFees", learned_fee_rules=learned_fee_rules
            )
            raw_snippets.setdefault("serviceFees", seg)
            _add_service_line(f"Dịch vụ: {fmt_svc}")
            continue

        # Bỏ dòng chỉ là ghi chú cọc/hợp đồng (sẽ trích ở dưới)
        if re.match(r"^(?:đặt\s*)?cọc\s*[:=]?\s*\d", seg, re.IGNORECASE):
            continue
        if re.match(r"^(?:hợp\s*đồng|hđ)\b", seg, re.IGNORECASE):
            continue

        _add_service_line(seg)

    svc_joined = "\n".join(other_lines)[:1000]
    if learned_fee_rules and svc_joined:
        sk = normalize_fee_snippet_key(svc_joined)
        hit_svc = learned_fee_rules.get(("serviceFees", sk))
        if hit_svc and is_same_fee_number(svc_joined, hit_svc):
            svc_joined = hit_svc
    result["serviceFees"] = svc_joined

    # Đặt cọc & Hợp đồng (hỗ trợ viết tắt BĐS: '1c1', '2,3c1', 'cọc 1 đóng 1')
    combined = f"{services_text}\n{notes_text}"
    m_dep = re.search(r"(?:đặt\s*)?cọc\s*:?\s*([^\n,;]{1,45})", combined, re.IGNORECASE)
    if m_dep:
        result["deposit"] = _normalize_deposit_text(m_dep.group(1))
    else:
        combined_with_comm = f"{combined}\n{commission_text}"
        m_short_dep = re.search(r"(?:^|[\s,/(])(?:\d+(?:[.,]\d+)?)?\s*c\s*(\d)\b", fold_vi(combined_with_comm))
        if m_short_dep:
            dep_n = int(m_short_dep.group(1))
            if 1 <= dep_n <= 6:
                result["deposit"] = f"{dep_n} tháng tiền nhà"

    m_lease = re.search(
        r"(?:hợp\s*đồng|hđ)(?:\s*tối\s*thiểu)?\s*:?\s*([^\n,;]{2,45})",
        combined,
        re.IGNORECASE,
    )
    if m_lease:
        result["minimumLease"] = strip_stray_quotes(m_lease.group(1))[:100]

    if apply_defaults:
        result = apply_smart_fee_defaults_dict(result)

    if return_raw_snippets:
        result["_rawSnippets"] = raw_snippets
    return result


def detect_feature_tags(raw_text: str = "") -> List[str]:
    folded = fold_vi(raw_text)
    tags: List[str] = []
    neg_pet = re.search(
        r"\b(?:k|ko|khong|kh|cam|mien|no|not)\s*(?:nhan|nuoi|cho\s*nuoi|receive)?\s*(?:pet|thu\s*cung|cho\s*meo|cho|meo)\b",
        folded,
    )
    pos_pet = re.search(
        r"\b(?:nhan|nuoi|cho\s*nuoi|allow|ok)\s*(?:pet|thu\s*cung|cho\s*meo)\b|\bpet\s*(?:friendly|ok)\b",
        folded,
    )
    if pos_pet and not neg_pet:
        tags.append("pet_friendly")
    if re.search(r"\b(?:view\s*ho|nhin\s*ra\s*ho|lake\s*view)\b", folded):
        tags.append("lake_view")
    return tags


def parse_tp_source_date(date_str: str = "") -> Optional[datetime]:
    m = re.match(
        r"^(?:(\d{1,2}):(\d{2})\s+)?(\d{1,2})/(\d{1,2})/(\d{4})$",
        str(date_str or "").strip(),
    )
    if not m:
        return None
    hour = int(m.group(1) or 0)
    minute = int(m.group(2) or 0)
    day = int(m.group(3))
    month = int(m.group(4))
    year = int(m.group(5))
    try:
        return datetime(year, month, day, hour, minute, 0, tzinfo=VN_TZ)
    except ValueError:
        return None


def extract_posted_date_iso(posted_str: str = "", *, clamp_to_today: bool = False) -> str:
    """
    Chuyển chuỗi ngày đăng TP Source ('10:51 05/12/2026' hoặc '05/12/2026') -> 'YYYY-MM-DD'.
    Trả về '' nếu không đọc được ngày hợp lệ.
    """
    s = str(posted_str or "").strip()
    if not s:
        return ""
    dt = parse_tp_source_date(s)
    if dt:
        iso = dt.strftime("%Y-%m-%d")
    else:
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if not m:
            return ""
        try:
            iso = date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            return ""
    if clamp_to_today:
        today_iso = today_vietnam_iso()
        if iso > today_iso:
            return today_iso
    return iso


def is_date_in_range(
    posted_str: str,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> str:
    """
    Trả về:
      - 'in_range'  : nằm trong khoảng [date_from, date_to] (hoặc không có ngày lọc)
      - 'too_new'   : mới hơn date_to (bỏ qua và cuộn tiếp xuống)
      - 'too_old'   : cũ hơn date_from (dừng cuộn vì danh sách xếp mới -> cũ)
      - 'unknown'   : không parse được ngày trên thẻ
    """
    if not date_from and not date_to:
        return "in_range"
    dt = parse_tp_source_date(posted_str)
    if not dt:
        return "unknown"
    d = dt.date()
    if date_to and d > date_to:
        return "too_new"
    if date_from and d < date_from:
        return "too_old"
    return "in_range"


def build_dedupe_key(
    *,
    source_code: str = "",
    room_name: str = "",
    title: str = "",
    price: float = 0.0,
    area: float = 0.0,
    source_posted_at: str = "",
) -> str:
    norm_code = re.sub(r"\s+", "", fold_vi(source_code)).upper()
    norm_room = re.sub(r"\s+", "", fold_vi(room_name))
    norm_title = re.sub(r"[^a-z0-9]+", " ", fold_vi(title)).strip()
    norm_price = f"{float(price):.2f}" if price and float(price) > 0 else "0"
    norm_area = f"{float(area):.1f}" if area and float(area) > 0 else "0"
    norm_posted = re.sub(r"\s+", " ", str(source_posted_at or "").strip())

    if norm_code:
        identity = f"code:{norm_code}|room:{norm_room}|p:{norm_price}|a:{norm_area}|t:{norm_posted}"
    else:
        identity = f"title:{norm_title}|room:{norm_room}|p:{norm_price}|a:{norm_area}|t:{norm_posted}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"tp_{digest}"


@dataclass
class Bounds:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def cx(self) -> int:
        return round((self.left + self.right) / 2)

    @property
    def cy(self) -> int:
        return round((self.top + self.bottom) / 2)


def parse_bounds(bounds_str: str = "") -> Optional[Bounds]:
    m = re.match(r"^\[(\d+),(\d+)\]\[(\d+),(\d+)\]$", str(bounds_str or "").strip())
    if not m:
        return None
    return Bounds(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))


@dataclass
class UiNode:
    text: str
    content_desc: str
    class_name: str
    package_name: str
    clickable: bool
    long_clickable: bool
    scrollable: bool
    enabled: bool
    selected: bool
    bounds: Optional[Bounds]


def parse_ui_nodes(xml_text: str) -> List[UiNode]:
    if not xml_text:
        return []
    start = xml_text.find("<hierarchy")
    if start < 0:
        start = xml_text.find("<?xml")
    if start < 0:
        return []
    try:
        root = ET.fromstring(xml_text[start:])
    except ET.ParseError:
        return []

    nodes: List[UiNode] = []
    for elem in root.iter("node"):
        attrib = elem.attrib
        nodes.append(
            UiNode(
                text=attrib.get("text", ""),
                content_desc=attrib.get("content-desc", ""),
                class_name=attrib.get("class", ""),
                package_name=attrib.get("package", ""),
                clickable=attrib.get("clickable") == "true",
                long_clickable=attrib.get("long-clickable") == "true",
                scrollable=attrib.get("scrollable") == "true",
                enabled=attrib.get("enabled") == "true",
                selected=attrib.get("selected") == "true",
                bounds=parse_bounds(attrib.get("bounds", "")),
            )
        )
    return nodes


@dataclass
class ListCard:
    title: str
    expected_media_count: int
    room_type_raw: str
    room_type: str
    area: float
    price: float
    commission: str
    district: str
    source_code: str
    room_name: str
    source_posted_at: str
    summary: str
    dedupe_key: str
    bounds: Optional[Bounds] = None
    visible_height: int = 0
    is_safely_tappable: bool = False
    tap_x: int = 0
    tap_y: int = 0


_TS_RE = re.compile(r"^\d{1,2}:\d{2}\s+\d{1,2}/\d{1,2}/\d{4}$")
_DIST_CODE_RE = re.compile(r"^(.+?)\s*-\s*(.+)$")
_ROOM_AREA_RE = re.compile(r"^(.+?)\s*-\s*(\d+(?:[.,]\d+)?)\s*m[²2]?$", re.IGNORECASE)
_PRICE_LINE_RE = re.compile(
    r"^(?:\d{1,3}(?:[.,]\d{3}){2}(?:\s*(?:vnđ|vnd|đ))?|\d+(?:[.,]\d+)?\s*tr(?:iệu)?(?:\s*\d)?)$",
    re.IGNORECASE,
)


def _match_known_district_exact(text: str) -> str:
    folded = fold_vi(text).strip()
    for d in HANOI_DISTRICTS:
        if fold_vi(d) == folded:
            return d
    return ""


def parse_list_card_content_desc(content_desc: str) -> Optional[ListCard]:
    lines = [l.strip() for l in str(content_desc or "").splitlines() if l.strip()]
    if len(lines) < 4:
        return None

    source_posted_at = ""
    ts_idx = -1
    for i in range(len(lines) - 1, -1, -1):
        if _TS_RE.match(lines[i]):
            source_posted_at = lines[i]
            ts_idx = i
            break

    district = ""
    source_code = ""
    dist_idx = -1
    for i, line in enumerate(lines):
        m = _DIST_CODE_RE.match(line)
        if not m:
            continue
        left_part = m.group(1).strip()
        right_part = m.group(2).strip()
        exact_dist = _match_known_district_exact(left_part)
        # Bỏ qua dòng "2n1k - 40 m²" (right_part kết thúc bằng m2/m²)
        if exact_dist:
            district = exact_dist
            source_code = format_source_code(right_part)
            dist_idx = i
            break
        if fold_vi(left_part) == "khong xac dinh":
            district = ""
            source_code = format_source_code(right_part)
            dist_idx = i
            break
        if re.match(r"^[A-ZÀ-ỸĐ]{1,5}\d{3,}[A-Z0-9._-]*$", right_part, re.IGNORECASE):
            district = normalize_district(left_part, right_part) or left_part
            source_code = format_source_code(right_part)
            dist_idx = i
            break

    room_type_raw = ""
    area = 0.0
    for line in lines:
        m = _ROOM_AREA_RE.match(line)
        if m:
            room_type_raw = m.group(1).strip()
            area = parse_area_sqm(f"{m.group(2)} m2")
            break

    price = 0.0
    for line in lines:
        if _PRICE_LINE_RE.match(line):
            p = parse_price_to_millions(line)
            if p > 0:
                price = p
                break

    if not source_code and not source_posted_at:
        return None
    if price == 0.0 and area == 0.0:
        return None

    title = lines[0]
    expected_media = int(lines[1]) if len(lines) > 1 and re.match(r"^\d{1,2}$", lines[1]) else 0

    commission = ""
    for line in lines:
        if "%" in line and len(line) <= 40:
            commission = line
            break

    room_name = ""
    if dist_idx >= 0:
        nxt = dist_idx + 1
        if nxt < len(lines) and nxt != ts_idx and not _TS_RE.match(lines[nxt]):
            room_name = lines[nxt]

    norm_dist = normalize_district(district, source_code, title)
    dedupe_key = build_dedupe_key(
        source_code=source_code,
        room_name=room_name,
        title=title,
        price=price,
        area=area,
        source_posted_at=source_posted_at,
    )

    return ListCard(
        title=title,
        expected_media_count=expected_media,
        room_type_raw=room_type_raw,
        room_type=map_room_type(room_type_raw),
        area=area,
        price=price,
        commission=commission,
        district=norm_dist,
        source_code=source_code,
        room_name=room_name,
        source_posted_at=source_posted_at,
        summary=" | ".join(lines),
        dedupe_key=dedupe_key,
    )


def extract_list_cards(
    xml_text: str,
    screen_height: int = 1920,
    *,
    tap_x_ratio: float = 0.62,
    tap_y_offset: int = 90,
) -> List[ListCard]:
    nodes = parse_ui_nodes(xml_text)
    ratio_x = max(0.15, min(0.90, float(tap_x_ratio or 0.62)))
    off_y = max(30, min(260, int(tap_y_offset or 90)))
    # Tìm top thực tế của ScrollView danh sách (480 khi hiện header tab, 72 khi cuộn xuống)
    list_scroll = next(
        (
            n
            for n in nodes
            if n.package_name == TARGET_PACKAGE
            and n.scrollable
            and n.bounds
            and n.bounds.width >= 900
        ),
        None,
    )
    scroll_top = list_scroll.bounds.top if (list_scroll and list_scroll.bounds) else 100
    scroll_bottom = (
        list_scroll.bounds.bottom
        if (list_scroll and list_scroll.bounds)
        else screen_height - 60
    )

    cards: List[ListCard] = []
    for node in nodes:
        if node.package_name != TARGET_PACKAGE:
            continue
        if not node.clickable or not node.content_desc or not node.bounds:
            continue
        if node.bounds.width < 500:
            continue
        card = parse_list_card_content_desc(node.content_desc)
        if not card:
            continue
        vis_top = max(node.bounds.top, scroll_top)
        vis_bot = min(node.bounds.bottom, scroll_bottom)
        vis_h = vis_bot - vis_top
        card.bounds = node.bounds
        card.visible_height = vis_h
        # Thẻ đầy đủ chiều cao thường ~558px..918px; chỉ bấm khi đủ phần chữ phía trên nằm trọn trong ScrollView
        card.is_safely_tappable = node.bounds.height >= 260 and vis_h >= 240
        # Tap vào vùng chữ thông tin bên phải/trên của thẻ (tránh đè vào ảnh nhỏ / nút tim bên dưới)
        card.tap_x = round(node.bounds.left + node.bounds.width * ratio_x)
        card.tap_y = round(
            min(
                max(vis_top + off_y, scroll_top + 60),
                max(vis_top + min(off_y, 70), vis_bot - 220),
            )
        )
        cards.append(card)
    cards.sort(key=lambda c: c.bounds.top if c.bounds else 0)
    return cards


TP_SOURCE_FILTER_DISTRICTS: List[str] = [
    "Ba Đình",
    "Hoàn Kiếm",
    "Tây Hồ",
    "Long Biên",
    "Cầu Giấy",
    "Đống Đa",
    "Hai Bà Trưng",
    "Hoàng Mai",
    "Thanh Xuân",
    "Nam Từ Liêm",
    "Bắc Từ Liêm",
    "Hà Đông",
]

TP_SOURCE_ROOM_FILTERS: List[Tuple[str, str]] = [
    ("Studio", "studio"),
    ("1n1k", "1n1k"),
    ("2n1k", "2n1k"),
    ("3n1k", "3n1k"),
    ("gác xép", "duplex"),
    ("1n1b", "1n1b"),
    ("Khác", "other"),
]


@dataclass
class ListHeaderElements:
    filter_btn: Optional[UiNode]
    search_box: Optional[UiNode]
    tab_buttons: Dict[str, UiNode]  # folded label -> UiNode (chdv, 8s, yeu thich)


def find_list_header_elements(xml_text: str) -> ListHeaderElements:
    nodes = [n for n in parse_ui_nodes(xml_text) if n.package_name == TARGET_PACKAGE]
    filter_btn = next(
        (
            n
            for n in nodes
            if n.clickable
            and n.bounds
            and "bo loc" in fold_vi(n.content_desc)
            and n.bounds.top < 360
        ),
        None,
    )
    search_box = next(
        (
            n
            for n in nodes
            if n.clickable
            and n.bounds
            and "edittext" in n.class_name.lower()
            and n.bounds.top < 360
        ),
        None,
    )
    tab_buttons: Dict[str, UiNode] = {}
    for n in nodes:
        if not n.clickable or not n.bounds or n.bounds.top > 520:
            continue
        desc = fold_vi(n.content_desc).strip()
        if desc in ("chdv", "8s", "yeu thich"):
            tab_buttons[desc] = n
    return ListHeaderElements(
        filter_btn=filter_btn,
        search_box=search_box,
        tab_buttons=tab_buttons,
    )


@dataclass
class FilterSheetElements:
    is_open: bool
    scroll_view: Optional[UiNode]
    scrim_node: Optional[UiNode]
    cancel_btn: Optional[UiNode]
    apply_btn: Optional[UiNode]
    district_buttons: Dict[str, UiNode]   # exact label -> UiNode
    room_buttons: Dict[str, UiNode]       # exact label -> UiNode
    price_from_box: Optional[UiNode]
    price_to_box: Optional[UiNode]


def find_filter_sheet_elements(xml_text: str) -> FilterSheetElements:
    nodes = [n for n in parse_ui_nodes(xml_text) if n.package_name == TARGET_PACKAGE]
    scrim = next(
        (n for n in nodes if n.clickable and n.bounds and fold_vi(n.content_desc) == "scrim"),
        None,
    )
    cancel_btn = next(
        (n for n in nodes if n.clickable and n.bounds and fold_vi(n.content_desc) == "huy"),
        None,
    )
    apply_btn = next(
        (n for n in nodes if n.clickable and n.bounds and fold_vi(n.content_desc) == "ap dung"),
        None,
    )
    scroll_view = next(
        (
            n
            for n in nodes
            if n.scrollable
            and n.bounds
            and "scrollview" in n.class_name.lower()
        ),
        None,
    )

    dist_map: Dict[str, UiNode] = {}
    room_map: Dict[str, UiNode] = {}
    dist_lookup = {fold_vi(d): d for d in [*TP_SOURCE_FILTER_DISTRICTS, "Không xác định"]}
    room_lookup = {fold_vi(lbl): lbl for lbl, _ in TP_SOURCE_ROOM_FILTERS}

    edit_boxes: List[UiNode] = []
    for n in nodes:
        if not n.bounds:
            continue
        if "edittext" in n.class_name.lower() and n.bounds.top >= 400:
            edit_boxes.append(n)
            continue
        if not n.clickable:
            continue
        desc_folded = fold_vi(n.content_desc).strip()
        if desc_folded in dist_lookup:
            dist_map[dist_lookup[desc_folded]] = n
        elif desc_folded in room_lookup:
            room_map[room_lookup[desc_folded]] = n

    edit_boxes.sort(key=lambda e: e.bounds.left if e.bounds else 0)
    price_from = edit_boxes[0] if len(edit_boxes) >= 1 else None
    price_to = edit_boxes[1] if len(edit_boxes) >= 2 else None

    is_open = bool(
        (cancel_btn and apply_btn)
        or (scrim and (dist_map or room_map))
    )
    return FilterSheetElements(
        is_open=is_open,
        scroll_view=scroll_view,
        scrim_node=scrim,
        cancel_btn=cancel_btn,
        apply_btn=apply_btn,
        district_buttons=dist_map,
        room_buttons=room_map,
        price_from_box=price_from,
        price_to_box=price_to,
    )


def parse_tp_source_raw_text(
    raw_text: str,
    card_hint: Optional[ListCard] = None,
    *,
    strip_house_number: bool = True,
    strip_ngach_to_ngo: bool = True,
    strip_address_in_details: bool = True,
    strip_phone_in_details: bool = True,
    keep_source_code_in_details: bool = True,
    include_room_in_exact_address: bool = False,
    availability_checked_at: str = "",
    building_hint: Optional[Dict[str, Any]] = None,
    learned_fee_rules: Optional[Dict[Tuple[str, str], str]] = None,
    apply_smart_fee_defaults: bool = True,
) -> Dict[str, Any]:
    normalized_raw = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    fields: Dict[str, str] = {
        "roomName": "",
        "addressFull": "",
        "roomType": "",
        "design": "",
        "furniture": "",
        "services": "",
        "price": "",
        "commission": "",
        "notes": "",
        "landlordPhone": "",
        "sourceCode": "",
        "district": "",
        "deposit": "",
        "minimumLease": "",
    }

    current_key: Optional[str] = None
    for raw_line in normalized_raw.split("\n"):
        trimmed = raw_line.strip()
        if not trimmed:
            if current_key and fields[current_key]:
                fields[current_key] += "\n"
            continue
        matched = _match_field_label(trimmed)
        if matched:
            current_key, val = matched
            fields[current_key] = val
        elif current_key:
            fields[current_key] = (
                f"{fields[current_key]}\n{trimmed}" if fields[current_key] else trimmed
            )

    for k in list(fields.keys()):
        fields[k] = strip_stray_quotes(fields[k])

    source_code = format_source_code(
        fields["sourceCode"] or (card_hint.source_code if card_hint else "")
    )
    room_name = fields["roomName"] or (card_hint.room_name if card_hint else "")
    address_full = fields["addressFull"] or (card_hint.title if card_hint else "")

    district = normalize_district(
        fields["district"] or (card_hint.district if card_hint else ""),
        source_code,
        f"{address_full}\n{normalized_raw}",
    )

    # Địa chỉ hiển thị (Ô đầu tiên) — ĐÃ XÓA số nhà / địa chỉ chính xác, tên phòng & dạng phòng
    display_title = sanitize_display_address(
        address_full,
        district,
        strip_house_number=strip_house_number,
        strip_ngach_to_ngo=strip_ngach_to_ngo,
        room_name=room_name,
    )
    if len(display_title) < 5 and source_code:
        display_title = f"Căn hộ {district or source_code}".strip()

    # Địa chỉ chính xác (ô nội bộ bên phải) — GIỮ nguyên số nhà/ngõ/phố, BỎ tên phòng & dạng phòng
    exact_address = sanitize_exact_address(address_full, room_name=room_name)
    if (
        include_room_in_exact_address
        and room_name
        and exact_address
        and fold_vi(room_name) not in fold_vi(exact_address)
    ):
        exact_address = f"{exact_address} - P. {room_name}"
    if not exact_address:
        exact_address = display_title

    room_type = map_room_type(
        fields["roomType"] or (card_hint.room_type_raw if card_hint else "") or normalized_raw
    )
    area = (
        parse_area_sqm(fields["design"])
        or (card_hint.area if card_hint else 0.0)
        or parse_area_sqm(normalized_raw)
        or 0.0
    )
    price = (
        parse_price_to_millions(fields["price"])
        or (card_hint.price if card_hint else 0.0)
        or parse_price_to_millions(normalized_raw)
        or 0.0
    )
    commission = (fields["commission"] or (card_hint.commission if card_hint else ""))[:100]
    phones = normalize_phone_list(fields["landlordPhone"])
    fees_raw = extract_service_breakdown(
        fields["services"],
        fields["notes"],
        commission_text=commission,
        apply_defaults=False,
        learned_fee_rules=learned_fee_rules,
        return_raw_snippets=True,
    )
    raw_fee_snippets: Dict[str, str] = dict(fees_raw.pop("_rawSnippets", {}) or {})
    fees: Dict[str, str] = {k: str(v or "") for k, v in fees_raw.items()}

    # Kế thừa CHỈ CÁC TRƯỜNG CÒN THIẾU từ kho tri thức cùng mã tòa nhà (`building_knowledge`) đã được user duyệt
    if building_hint:
        if not district and building_hint.get("district"):
            district = str(building_hint["district"]).strip()
        if not commission and building_hint.get("commission"):
            commission = str(building_hint["commission"]).strip()[:100]
        for fk in ("electricityFee", "waterFee", "internetFee", "serviceFees"):
            if not fees.get(fk) and building_hint.get(fk):
                fees[fk] = str(building_hint[fk]).strip()

    if apply_smart_fee_defaults:
        fees = apply_smart_fee_defaults_dict(fees)

    # Tiền cọc & Thời hạn tối thiểu luôn cố định chuẩn website: 1 tháng tiền nhà & 1 năm
    deposit = DEFAULT_DEPOSIT
    min_lease = DEFAULT_MINIMUM_LEASE
    tags = detect_feature_tags(normalized_raw)

    # Ô mô tả thô (details) — ĐÃ XÓA địa chỉ & SĐT chủ nhà, GIỮ mã nguồn (đã chuẩn hóa dấu ' - ')
    if source_code and re.search(r"^Mã Nguồn\s*:", normalized_raw, re.IGNORECASE | re.MULTILINE):
        normalized_raw = re.sub(
            r"^(Mã Nguồn\s*:\s*).*$",
            rf"\g<1>{source_code}",
            normalized_raw,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    elif source_code:
        normalized_raw = f"{normalized_raw}\nMã Nguồn: {source_code}".strip()

    sanitized_details = sanitize_raw_details(
        normalized_raw,
        strip_address=strip_address_in_details,
        strip_phone=strip_phone_in_details,
        keep_source_code=keep_source_code_in_details,
    )
    if len(sanitized_details) < 20 and display_title:
        sanitized_details = f"{sanitized_details}\nKhu vực: {display_title}".strip()

    source_posted_at = card_hint.source_posted_at if card_hint else ""
    dedupe_key = (
        card_hint.dedupe_key
        if card_hint
        else build_dedupe_key(
            source_code=source_code,
            room_name=room_name,
            title=address_full,
            price=price,
            area=area,
            source_posted_at=source_posted_at,
        )
    )

    checked_date = (availability_checked_at or "").strip() or today_vietnam_iso()
    category = detect_apartment_category(normalized_raw, fields["roomType"], address_full)
    if (
        building_hint
        and category == "serviced_apartment"
        and str(building_hint.get("category") or "").strip() in ("condo", "whole_house", "office")
    ):
        category = str(building_hint["category"]).strip()

    apt_dict: Dict[str, Any] = {
        "title": display_title[:300],
        "sourceCode": source_code[:100],
        "roomName": room_name[:100],
        "category": category,
        "roomType": room_type,
        "district": district,
        "area": area,
        "price": price,
        "commission": commission,
        "details": sanitized_details[:50000],
        "address": exact_address[:500],
        "landlordPhoneNumber": phones,
        "status": "available",
        "tags": tags,
        "imageUrls": [],
        # 4 trường chi phí tách riêng đã ngừng dùng trên website — giữ rỗng (thông tin điện/nước/DV nằm trực tiếp trong `details`).
        "serviceFees": "",
        "electricityFee": "",
        "waterFee": "",
        "internetFee": "",
        "deposit": deposit,
        "minimumLease": min_lease,
        "availabilityCheckedAt": checked_date,
        "furniture": fields["furniture"],
        "notes": fields["notes"],
    }
    confidence_score, missing_fields = compute_parse_confidence(apt_dict)

    return {
        "dedupeKey": dedupe_key,
        "fields": fields,
        "rawFeeSnippets": raw_fee_snippets,
        "parseConfidence": confidence_score,
        "missingFields": missing_fields,
        "apartment": apt_dict,
    }


def detect_apartment_category(raw_text: str, room_type_raw: str = "", address_full: str = "") -> str:
    combined = fold_vi(f"{room_type_raw}\n{address_full}\n{raw_text}")
    if re.search(r"\b(?:van\s*phong|san\s*van\s*phong|office)\b", combined):
        return "office"
    if re.search(r"\b(?:nha\s*nguyen\s*can|nguyen\s*can|nha\s*rieng|biet\s*thu|lien\s*ke)\b", combined):
        return "whole_house"
    if re.search(
        r"\b(?:chung\s*cu|cc\s*thuong\s*mai|vinhomes|masteri|imperia|times\s*city|royal\s*city|ecopark|sunshine|goldmark|keangnam)\b",
        combined,
    ) and not re.search(r"\b(?:ccmn|chung\s*cu\s*mini|chdv|can\s*ho\s*dich\s*vu)\b", combined):
        return "condo"
    return "serviced_apartment"


def compute_parse_confidence(apt: Dict[str, Any]) -> Tuple[int, List[str]]:
    """
    Chấm điểm mức độ đầy đủ & tin cậy của dữ liệu tự bóc tách (0–100%).
    Dùng làm nền tảng để sau này đánh giá ngưỡng tự động đăng không cần duyệt tay.
    """
    score = 0
    missing: List[str] = []

    checks = [
        ("sourceCode", bool(str(apt.get("sourceCode") or "").strip()), 15, "Mã nguồn"),
        ("title", len(str(apt.get("title") or "").strip()) >= 5, 10, "Địa chỉ hiển thị"),
        ("address", len(str(apt.get("address") or "").strip()) >= 5, 10, "Địa chỉ chính xác"),
        ("district", bool(str(apt.get("district") or "").strip()), 15, "Quận"),
        ("price", float(apt.get("price") or 0) > 0, 15, "Giá thuê"),
        ("area", float(apt.get("area") or 0) > 0, 10, "Diện tích"),
        ("roomType", str(apt.get("roomType") or "other") != "other", 5, "Dạng phòng"),
        ("landlordPhoneNumber", len(str(apt.get("landlordPhoneNumber") or "").strip()) >= 8, 10, "SĐT liên hệ"),
        ("deposit", bool(str(apt.get("deposit") or "").strip()), 5, "Tiền cọc"),
        ("minimumLease", bool(str(apt.get("minimumLease") or "").strip()), 5, "Thời hạn tối thiểu"),
    ]
    for _key, ok, pts, label in checks:
        if ok:
            score += pts
        else:
            missing.append(label)
    return min(100, score), missing


@dataclass
class DetailElements:
    is_detail_screen: bool
    back_btn: Optional[UiNode]
    download_btn: Optional[UiNode]
    copy_btn: Optional[UiNode]
    scrim_node: Optional[UiNode]
    detail_container: Optional[UiNode]
    header_title: str
    first_room_text: str
    safe_long_press_points: List[Tuple[int, int]]


def find_detail_screen_elements(xml_text: str) -> DetailElements:
    nodes = [n for n in parse_ui_nodes(xml_text) if n.package_name == TARGET_PACKAGE]

    back_btn = next(
        (n for n in nodes if n.clickable and n.bounds and fold_vi(n.content_desc) == "back"),
        None,
    )
    download_btn = next(
        (
            n
            for n in nodes
            if n.clickable
            and n.bounds
            and ("tai xuong media" in fold_vi(n.content_desc) or "download" in fold_vi(n.content_desc))
        ),
        None,
    )
    copy_btn = next(
        (
            n
            for n in nodes
            if n.clickable and n.bounds and "copy toan bo thong tin" in fold_vi(n.content_desc)
        ),
        None,
    )
    scrim_node = next(
        (n for n in nodes if n.clickable and n.bounds and fold_vi(n.content_desc) == "scrim"),
        None,
    )
    detail_container = next(
        (
            n
            for n in nodes
            if n.long_clickable
            and n.bounds
            and "ten phong" in fold_vi(n.content_desc)
            and "dia chi" in fold_vi(n.content_desc)
        ),
        None,
    )
    header_node = next(
        (
            n
            for n in nodes
            if not n.clickable
            and n.bounds
            and n.bounds.top < 240
            and n.bounds.left >= 140
            and n.content_desc.strip()
        ),
        None,
    )

    first_room_text = ""
    safe_points: List[Tuple[int, int]] = []
    if detail_container and detail_container.bounds:
        c = detail_container.bounds
        text_nodes = [
            n
            for n in nodes
            if n.text and n.bounds and n.bounds.top >= c.top and n.bounds.bottom <= c.bottom
        ]
        text_nodes.sort(key=lambda n: n.bounds.top if n.bounds else 0)
        if text_nodes:
            first_room_text = text_nodes[0].text.strip()
        text_boxes = [n.bounds for n in text_nodes if n.bounds]

        def is_free(x: int, y: int) -> bool:
            return not any(
                b.left - 18 <= x <= b.right + 18 and b.top - 12 <= y <= b.bottom + 12
                for b in text_boxes
            )

        cand_ys = [
            y
            for y in (
                c.top + 95,
                c.top + 270,
                c.top + 445,
                c.top + 35,
                c.top + 185,
                min(c.bottom - 80, c.top + 610),
            )
            if c.top + 10 < y < c.bottom - 20
        ]
        cand_xs = [
            max(c.left + 80, c.right - 90),
            max(c.left + 80, c.right - 220),
            round((c.left + c.right) / 2),
        ]
        for y in cand_ys:
            for x in cand_xs:
                if is_free(x, y):
                    safe_points.append((x, y))
                    break
            if len(safe_points) >= 4:
                break
        if not safe_points:
            safe_points.append((max(c.left + 80, c.right - 80), min(c.bottom - 60, c.top + 90)))
    else:
        safe_points = [(900, 1200), (900, 1380), (900, 1560)]

    return DetailElements(
        is_detail_screen=bool(back_btn and (download_btn or detail_container)),
        back_btn=back_btn,
        download_btn=download_btn,
        copy_btn=copy_btn,
        scrim_node=scrim_node,
        detail_container=detail_container,
        header_title=header_node.content_desc.strip() if header_node else "",
        first_room_text=first_room_text,
        safe_long_press_points=safe_points,
    )
