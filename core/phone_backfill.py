from __future__ import annotations

import csv
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from PyQt6.QtCore import QThread, pyqtSignal

from .adb_client import AdbClient
from .config import AppConfig
from .database import LocalDatabase
from .firebase_client import FirebaseRestClient
from .parser import (
    HANOI_DISTRICTS,
    SOURCE_CODE_DISTRICT_PREFIXES,
    ListCard,
    _strip_room_and_type_tokens,
    extract_list_cards,
    find_detail_screen_elements,
    fold_vi,
    is_bare_room_or_floor_label,
    normalize_phone_list,
    parse_tp_source_raw_text,
    sanitize_exact_address,
)

DEFAULT_STALE_PHONE_PATTERNS = "Chưa, 0355885851, 0327392110"

_DISTRICT_PREFIX_SET: Set[str] = {p for p, _ in SOURCE_CODE_DISTRICT_PREFIXES}
_DISTRICT_CODE_RE = re.compile(
    r"^([A-Z]{2,3})[\s\-_]*(\d{2,6}[A-Z0-9]*)$",
    re.IGNORECASE,
)
# Mã nhân sự có số đằng sau: VD "Tiến Anh - 10", "QUANG HUY - 35", "Nhung KD1 - 55", "Việt Hoàng 12", "Huy Chung-66"
_STAFF_TRAILING_NUM_RE = re.compile(
    r"(?:[\s\-_/]+|(?<=[a-zA-Z]))(\d{1,5}[A-Za-z]?)\s*$"
)
# Phân biệt mã nhóm phòng KD (VD: "Nhung KD1", "Huy KD2") KHÔNG phải số thứ tự nhà!
_STAFF_ONLY_TEAM_SUFFIX_RE = re.compile(
    r"^.+?\b(?:kd|team|nhom|phong|cs|ctv|sale)\s*\d{1,2}\s*$",
    re.IGNORECASE,
)
_EMPTY_PHONE_MARKERS = {"", "-", "--", "n/a", "na", "none", "null", "khong", "khong co"}


def normalize_source_code_key(raw_code: str = "") -> str:
    """Khóa đối chiếu mã nguồn bất biến dấu/khoảng trắng/gạch ngang (ĐĐ0379 == DD0379, Tiến Anh - 10 == TIENANH10)."""
    return re.sub(r"[^a-z0-9]+", "", fold_vi(str(raw_code or ""))).upper()


def parse_stale_phone_patterns(raw_text: str) -> Tuple[List[str], List[str]]:
    """
    Tách chuỗi cấu hình mẫu SĐT cần thay (VD: 'Chưa, 0355885851, 0327392110') thành:
      - keywords: danh sách từ khóa chữ (đã fold tiếng Việt không dấu, VD: ['chua'])
      - numbers: danh sách số điện thoại chuẩn hóa 0... (VD: ['0355885851', '0327392110'])
    """
    keywords: List[str] = []
    numbers: List[str] = []
    seen_kw: Set[str] = set()
    seen_num: Set[str] = set()

    for part in re.split(r"[,;\n|]+", str(raw_text or "")):
        token = part.strip()
        if not token:
            continue
        digits = re.sub(r"\D", "", token)
        alpha = re.sub(r"[^a-zA-ZÀ-ỹĐđ]+", "", token)
        if len(digits) >= 8 and not alpha:
            if digits.startswith("84") and 10 <= len(digits) <= 12:
                digits = "0" + digits[2:]
            if digits not in seen_num:
                seen_num.add(digits)
                numbers.append(digits)
        else:
            kw = re.sub(r"\s+", " ", fold_vi(token)).strip()
            if kw and kw not in seen_kw:
                seen_kw.add(kw)
                keywords.append(kw)
    return keywords, numbers


def match_stale_phone(
    raw_phone: Any,
    *,
    keywords: Sequence[str],
    numbers: Sequence[str],
    include_empty: bool = True,
) -> Optional[str]:
    """
    Kiểm tra 1 giá trị `landlordPhoneNumber` có thuộc diện cần quét cập nhật SĐT không.
    Trả về chuỗi lý do ngắn (VD: "Chứa 'Chưa'", "SĐT mẫu 0355885851", "SĐT trống") hoặc None nếu hợp lệ.
    """
    raw = str(raw_phone or "").strip()
    folded = re.sub(r"\s+", " ", fold_vi(raw)).strip()

    if not raw or folded in _EMPTY_PHONE_MARKERS:
        return "SĐT trống" if include_empty else None

    for kw in keywords:
        if kw and kw in folded:
            return f"Chứa '{kw}'"

    # Kiểm tra các số điện thoại có mặt trong chuỗi
    norm_list = normalize_phone_list(raw, max_phones=10)
    phone_items = [p.strip() for p in norm_list.split(",") if p.strip()]
    if not phone_items:
        # Không tách được số hợp lệ nào (>=8 chữ số)
        return "SĐT không hợp lệ" if include_empty else None

    num_set = set(numbers)
    hit_nums = [p for p in phone_items if p in num_set]
    if hit_nums:
        return f"SĐT mẫu {', '.join(hit_nums)}"

    return None


@dataclass
class SourceCodeClassification:
    raw_code: str
    normalized_key: str
    category: str  # "district_code" | "staff_code_with_number" | "skipped_staff_no_number" | "skipped_missing_code"
    searchable: bool
    search_queries: List[str] = field(default_factory=list)
    skip_reason: str = ""
    category_label: str = ""


def _build_unique_queries(candidates: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for q in candidates:
        s = re.sub(r"\s+", " ", str(q or "")).strip()
        if not s:
            continue
        k = s.lower()
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


def classify_source_code_for_lookup(
    raw_code: str,
    *,
    allow_staff_with_number: bool = True,
) -> SourceCodeClassification:
    """
    Phân loại mã nguồn cho tác vụ tra cứu SĐT trên TP Source:
      1. Mã quận chuẩn (HK0111, BĐ0249, ĐĐ0379, TX0145, CG0542, HBT012...): tìm tự động.
      2. Mã nhân sự CÓ số đằng sau (Tiến Anh - 10, QUANG HUY - 35, Nhung KD1 - 55...):
         tìm tự động nếu `allow_staff_with_number=True`, ngược lại ghi chú & bỏ qua.
      3. Mã nhân sự KHÔNG có số đằng sau (Việt Hoàng, Nhung, Việt Hoàng -, Nhung KD1):
         luôn ghi chú & tạm bỏ qua!
      4. Thiếu mã nguồn / mã ẩn '888': ghi chú & bỏ qua.
    """
    cleaned = re.sub(r"\s+", " ", str(raw_code or "")).strip()
    cleaned_trim_dash = re.sub(r"[\s\-–—]+$", "", cleaned).strip()
    norm_key = normalize_source_code_key(cleaned)

    if not cleaned_trim_dash or norm_key in ("", "888", "NA", "NONE", "NULL"):
        return SourceCodeClassification(
            raw_code=cleaned,
            normalized_key="",
            category="skipped_missing_code",
            searchable=False,
            skip_reason="Thiếu mã nguồn nội bộ",
            category_label="Thiếu mã",
        )

    # 1. Kiểm tra mã theo quận chuẩn: HK0111, BĐ0249, ĐĐ0379, TX0145, HBT012...
    folded_upper = fold_vi(cleaned_trim_dash).upper()
    m_dist = _DISTRICT_CODE_RE.match(folded_upper)
    if m_dist and m_dist.group(1) in _DISTRICT_PREFIX_SET:
        ascii_code = f"{m_dist.group(1)}{m_dist.group(2)}"
        # Tạo bản nguyên dấu gọn (bỏ khoảng trắng/gạch thừa giữa prefix & số)
        compact_accent = re.sub(r"[\s\-_]+", "", cleaned_trim_dash).upper()
        queries = _build_unique_queries([compact_accent, ascii_code])
        return SourceCodeClassification(
            raw_code=compact_accent,
            normalized_key=ascii_code,
            category="district_code",
            searchable=True,
            search_queries=queries,
            category_label="Mã quận",
        )

    # 2. Mã nhân sự: kiểm tra có số nhà/mã số đằng sau hay không
    # Lưu ý: "Nhung KD1" chỉ là tên nhóm KD1, không có dấu '-' và số nhà theo sau -> coi là không có số.
    has_trailing_number = False
    if _STAFF_TRAILING_NUM_RE.search(cleaned_trim_dash):
        if "-" in cleaned_trim_dash or "–" in cleaned_trim_dash:
            # Có dấu gạch ngang rồi tới số ở cuối (VD: "Nhung KD1 - 55", "Tiến Anh - 10")
            tail = re.split(r"[-–—]", cleaned_trim_dash)[-1].strip()
            has_trailing_number = bool(re.search(r"\d", tail))
        elif not _STAFF_ONLY_TEAM_SUFFIX_RE.match(cleaned_trim_dash):
            has_trailing_number = True

    if has_trailing_number:
        # Tạo biến thể tìm kiếm chuẩn cho app TP Source (có dấu & không dấu, có/không space quanh '-')
        compact_dash = re.sub(r"\s*[-–—]\s*", "-", cleaned_trim_dash)
        spaced_dash = re.sub(r"\s*[-–—]\s*", " - ", cleaned_trim_dash)
        folded_spaced = fold_vi(spaced_dash)
        queries = _build_unique_queries([spaced_dash, compact_dash, cleaned_trim_dash, folded_spaced])
        if allow_staff_with_number:
            return SourceCodeClassification(
                raw_code=cleaned_trim_dash,
                normalized_key=norm_key,
                category="staff_code_with_number",
                searchable=True,
                search_queries=queries,
                category_label="Mã nhân sự (có số)",
            )
        return SourceCodeClassification(
            raw_code=cleaned_trim_dash,
            normalized_key=norm_key,
            category="skipped_staff_no_number",
            searchable=False,
            skip_reason="Mã nhân sự (đang tắt chế độ tìm mã nhân sự)",
            category_label="Mã nhân sự (bỏ qua)",
        )

    # 3. Mã nhân sự chỉ có tên (VD: "Việt Hoàng", "Nhung", "Quang Huy - ") -> Ghi chú & bỏ qua
    return SourceCodeClassification(
        raw_code=cleaned_trim_dash,
        normalized_key=norm_key,
        category="skipped_staff_no_number",
        searchable=False,
        skip_reason="Mã nhân sự không có số đằng sau — ghi chú & tạm bỏ qua",
        category_label="Nhân sự (không số)",
    )


def generate_web_search_keywords(text: str, max_gram: int = 4) -> List[str]:
    """Khớp logic `generateSearchKeywords` trong Apartment01/Apartment02 `src/lib/utils.ts`."""
    s = fold_vi(str(text or ""))
    s = re.sub(r"[/\\⁄∕|,\-_?.:;()\[\]{}#]+", " ", s)
    s = re.sub(r"(^|\s)(ngo|ngach|hem|kiet|so|sn)(\d)", r"\1\2 \3", s)
    s = re.sub(r"(\d)(?=[a-z]{3,})", r"\1 ", s)
    words = [w for w in s.split() if w]
    if not words:
        return []

    keywords: Set[str] = set(words)
    n = len(words)
    for i in range(n):
        combined = ""
        for j in range(i, min(i + max_gram, n)):
            combined = f"{combined} {words[j]}" if combined else words[j]
            keywords.add(combined)

    for kw in list(keywords):
        dotted = re.sub(r"\bd", "đ", kw)
        if dotted != kw:
            keywords.add(dotted)

    return sorted(keywords)


def build_apartment_search_keywords(
    apt: Dict[str, Any],
    new_phone: str,
    *,
    new_address: Optional[str] = None,
) -> List[str]:
    eff_address = (
        str(new_address).strip()
        if (new_address is not None and str(new_address).strip())
        else str(apt.get("address") or "").strip()
    )
    parts = [
        str(apt.get("title") or "").strip(),
        eff_address,
        str(apt.get("district") or "").strip(),
        str(apt.get("sourceCode") or "").strip(),
        str(new_phone or "").strip(),
    ]
    full = " ".join(p for p in parts if p).strip()
    return generate_web_search_keywords(full)


@dataclass
class PhoneTargetApartment:
    apartment_id: str
    public_number: Optional[int]
    source_code: str
    title: str
    address: str
    district: str
    old_phone: str
    match_reason: str
    raw_doc: Dict[str, Any]


@dataclass
class PhoneLookupGroup:
    normalized_key: str
    display_code: str
    category: str
    category_label: str
    search_queries: List[str]
    apartments: List[PhoneTargetApartment]
    web_hint_phone: str = ""  # SĐT tham khảo từ căn khác cùng mã đang có trên Web (chỉ để hiện gợi ý)
    status: str = "pending"  # pending | running | updated | partial_updated | dry_found | address_mismatch | not_found | no_phone | error
    found_phone: str = ""
    matched_tp_address: str = ""
    note: str = ""


@dataclass
class PhoneSkippedEntry:
    apartment_id: str
    public_number: Optional[int]
    source_code: str
    district: str
    title: str
    old_phone: str
    match_reason: str
    skip_reason: str
    category: str
    suggested_phone: str = ""
    tp_address: str = ""


@dataclass
class PhoneAuditPlan:
    total_live_apartments: int
    total_stale_apartments: int
    ready_groups: List[PhoneLookupGroup]
    skipped_items: List[PhoneSkippedEntry]
    keywords: List[str]
    numbers: List[str]


def build_phone_audit_plan(
    live_apartments: Sequence[Dict[str, Any]],
    *,
    patterns_text: str = DEFAULT_STALE_PHONE_PATTERNS,
    include_empty: bool = True,
    include_staff_with_number: bool = True,
) -> PhoneAuditPlan:
    """
    Bước 1 & Bước 2: Quét toàn bộ căn hộ trên DB, lọc các căn dính SĐT mẫu/trống,
    rồi gom nhóm theo Mã nguồn chuẩn hóa để mỗi tòa nhà chỉ cần tra TP Source đúng 1 lần.
    """
    keywords, numbers = parse_stale_phone_patterns(patterns_text)

    # Thu thập SĐT hợp lệ hiện có trên web theo từng mã nguồn (chỉ làm cột tham khảo nhanh)
    web_valid_phone_by_code: Dict[str, str] = {}
    for apt in live_apartments:
        raw_phone = str(apt.get("landlordPhoneNumber") or "").strip()
        if match_stale_phone(raw_phone, keywords=keywords, numbers=numbers, include_empty=True) is not None:
            continue
        norm_p = normalize_phone_list(raw_phone)
        if not norm_p:
            continue
        ck = normalize_source_code_key(str(apt.get("sourceCode") or ""))
        if ck and ck not in web_valid_phone_by_code:
            web_valid_phone_by_code[ck] = norm_p

    groups_map: Dict[str, PhoneLookupGroup] = {}
    skipped_items: List[PhoneSkippedEntry] = []
    total_stale = 0

    for apt in live_apartments:
        aid = str(apt.get("id") or "").strip()
        if not aid:
            continue
        old_phone = str(apt.get("landlordPhoneNumber") or "").strip()
        reason = match_stale_phone(
            old_phone,
            keywords=keywords,
            numbers=numbers,
            include_empty=include_empty,
        )
        if not reason:
            continue

        total_stale += 1
        raw_code = str(apt.get("sourceCode") or "").strip()
        pub_raw = apt.get("publicNumber")
        pub_num = int(pub_raw) if isinstance(pub_raw, (int, float)) and pub_raw > 0 else None
        title = str(apt.get("title") or "").strip()
        address = str(apt.get("address") or "").strip()
        district = str(apt.get("district") or "").strip()

        cls = classify_source_code_for_lookup(
            raw_code,
            allow_staff_with_number=include_staff_with_number,
        )
        if not cls.searchable:
            skipped_items.append(
                PhoneSkippedEntry(
                    apartment_id=aid,
                    public_number=pub_num,
                    source_code=raw_code,
                    district=district,
                    title=title,
                    old_phone=old_phone,
                    match_reason=reason,
                    skip_reason=cls.skip_reason,
                    category=cls.category,
                )
            )
            continue

        target = PhoneTargetApartment(
            apartment_id=aid,
            public_number=pub_num,
            source_code=raw_code,
            title=title,
            address=address,
            district=district,
            old_phone=old_phone,
            match_reason=reason,
            raw_doc=dict(apt),
        )
        grp = groups_map.get(cls.normalized_key)
        if grp is None:
            grp = PhoneLookupGroup(
                normalized_key=cls.normalized_key,
                display_code=cls.raw_code,
                category=cls.category,
                category_label=cls.category_label,
                search_queries=list(cls.search_queries),
                apartments=[target],
                web_hint_phone=web_valid_phone_by_code.get(cls.normalized_key, ""),
            )
            groups_map[cls.normalized_key] = grp
        else:
            grp.apartments.append(target)

    # Sắp xếp: ưu tiên mã quận chuẩn trước, nhóm nhiều căn trước, rồi theo mã A-Z
    ready_groups = sorted(
        groups_map.values(),
        key=lambda g: (
            0 if g.category == "district_code" else 1,
            -len(g.apartments),
            g.display_code,
        ),
    )
    skipped_items.sort(key=lambda s: (s.category, s.source_code or "zzz", s.title))

    return PhoneAuditPlan(
        total_live_apartments=len(live_apartments),
        total_stale_apartments=total_stale,
        ready_groups=ready_groups,
        skipped_items=skipped_items,
        keywords=keywords,
        numbers=numbers,
    )


_HANOI_DISTRICT_FOLD_MAP: Dict[str, str] = {
    **{fold_vi(d): d for d in HANOI_DISTRICTS},
    "hbt": "Hai Bà Trưng",
    "ntl": "Nam Từ Liêm",
    "btl": "Bắc Từ Liêm",
    "tx": "Thanh Xuân",
    "cg": "Cầu Giấy",
    "dd": "Đống Đa",
    "bd": "Ba Đình",
    "hk": "Hoàn Kiếm",
    "th": "Tây Hồ",
    "hm": "Hoàng Mai",
    "lb": "Long Biên",
    "hd": "Hà Đông",
}

_HANOI_DISTRICT_FOLDED_NAMES: Tuple[str, ...] = tuple(
    sorted({fold_vi(d) for d in HANOI_DISTRICTS}, key=len, reverse=True)
)

_EXPLICIT_ALLEY_TOKEN_RE = re.compile(
    r"\b(?:ngo|ngach|hem|kiet|ng\.)\s*([0-9][0-9a-zA-Z/?\-]*)",
    re.IGNORECASE,
)
_LEADING_ADDR_NUM_RE = re.compile(
    r"^(?:(?:so\s*nha|so|sn|mat\s*pho|mp|mat\s*duong|mat\s*ngo)\s*)?"
    r"([0-9?]+(?:\s*/\s*[0-9?a-zA-Z]+)*)(?=\s|$|,|\.)",
    re.IGNORECASE,
)
_ALLEY_PART_RE = re.compile(r"^0*(\d{1,4})[a-z]?$", re.IGNORECASE)

_STREET_NOISE_PHRASES_RE = re.compile(
    r"\b(?:"
    r"so\s*nha|mat\s*pho|mat\s*duong|mat\s*ngo|khu\s*do\s*thi|toa\s*nha|"
    r"full\s*noi\s*that|full\s*do|ban\s*cong|cua\s*so|cho\s*thue|gia\s*re|"
    r"thang\s*may|khong\s*chung\s*chu|can\s*ho\s*dich\s*vu|can\s*ho|"
    r"tp\s*ha\s*noi|ha\s*noi|viet\s*nam|doi\s*dien|ben\s*canh"
    r")\b",
    re.IGNORECASE,
)
_STREET_STOPWORDS: Set[str] = {
    "so",
    "sn",
    "ngo",
    "ngach",
    "hem",
    "kiet",
    "ng",
    "pho",
    "duong",
    "d",
    "mp",
    "phuong",
    "p",
    "quan",
    "q",
    "tp",
    "hn",
    "kdt",
    "toa",
    "nha",
    "khu",
    "gan",
    "sau",
    "truoc",
    "tai",
    "studio",
    "duplex",
    "penthouse",
    "chdv",
    "ccmn",
    "dep",
    "moi",
    "rong",
    "thoang",
    "vip",
}


def normalize_hanoi_district_only(raw_district: str = "") -> str:
    """Chuẩn hóa tên quận Hà Nội (VD 'Quận Tây Hồ' -> 'Tây Hồ'); trả '' nếu không rõ."""
    s = fold_vi(str(raw_district or ""))
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    s = re.sub(r"\b(?:quan|q|tp|ha\s*noi|hn)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    if s in _HANOI_DISTRICT_FOLD_MAP:
        return _HANOI_DISTRICT_FOLD_MAP[s]
    for df in _HANOI_DISTRICT_FOLDED_NAMES:
        if re.search(rf"(?:^|\s){re.escape(df)}(?:\s|$)", s):
            return _HANOI_DISTRICT_FOLD_MAP[df]
    return ""


@dataclass(frozen=True)
class AddressComponents:
    raw: str
    district: str
    street_core: str
    street_tokens: Tuple[str, ...]
    alley_nums: Tuple[str, ...]
    is_bare: bool = False


@dataclass(frozen=True)
class AddressMatchResult:
    verified: bool
    level: str  # exact_alley | street_match | district_only_fallback | alley_conflict | address_mismatch | district_mismatch
    score: int
    reason: str
    db_summary: str = ""
    tp_summary: str = ""


def _parse_alley_num_tokens(raw_chunk: str) -> List[str]:
    out: List[str] = []
    for part in re.split(r"[/\-]+", str(raw_chunk or "")):
        tok = part.strip()
        if not tok or tok == "?":
            continue
        m = _ALLEY_PART_RE.match(tok)
        if m:
            num = m.group(1)
            if num not in out:
                out.append(num)
    return out


def extract_address_components(raw_address: str, district_hint: str = "") -> AddressComponents:
    """
    Tách địa chỉ tiếng Việt kiểu BĐS Hà Nội thành (quận, tên phố chuẩn hóa, danh sách số ngõ/ngách):
      - '32/18/? Tô Ngọc Vân'           -> street='to ngoc van', alleys=('32', '18')
      - 'Ngõ 32 ngách 18 Tô Ngọc Vân'   -> street='to ngoc van', alleys=('32', '18')
      - 'Số 5 ngõ 32/18 Tô Ngọc Vân'    -> street='to ngoc van', alleys=('32', '18') (bỏ số nhà 5 trước ngõ)
      - '466/? La Thành'                -> street='la thanh',    alleys=('466',)
      - '? Bờ Sông Sét'                 -> street='bo song set', alleys=()
    """
    raw = re.sub(r"\s+", " ", str(raw_address or "")).strip()
    norm_dist = normalize_hanoi_district_only(district_hint)

    if not raw or is_bare_room_or_floor_label(raw):
        return AddressComponents(
            raw=raw,
            district=norm_dist,
            street_core="",
            street_tokens=(),
            alley_nums=(),
            is_bare=True,
        )

    cleaned = _strip_room_and_type_tokens(raw)
    cleaned = cleaned.replace("⁄", "/").replace("∕", "/").replace("\\", "/")
    s = fold_vi(cleaned)

    # Tách quận nếu có ghi rõ sau dấu phẩy hoặc sau chữ 'quận' / 'q.'
    if not norm_dist:
        m_q = re.search(
            r"(?:\bquan\b|\bq\.?)\s*(" + "|".join(re.escape(d) for d in _HANOI_DISTRICT_FOLDED_NAMES) + r")\b",
            s,
        )
        if m_q:
            norm_dist = _HANOI_DISTRICT_FOLD_MAP.get(m_q.group(1), "")

    # Bỏ hậu tố thành phố & cụm 'quận <tên quận>'
    s = re.sub(r",?\s*\b(?:tp\.?\s*)?(?:ha\s*noi|tphn|viet\s*nam)\b", " ", s)
    for df in _HANOI_DISTRICT_FOLDED_NAMES:
        s = re.sub(rf",?\s*\b(?:quan|q\.?)\s*{re.escape(df)}\b", " ", s)

    # Nếu có dấu phẩy và đoạn cuối sau dấu phẩy là tên quận (VD '165/? Quan Nhân, Thanh Xuân')
    # thì tách quận đó ra (nhưng chỉ bỏ khi phần trước vẫn còn chữ tên phố!)
    if "," in s:
        segs = [seg.strip() for seg in s.split(",") if seg.strip()]
        while len(segs) >= 2:
            tail_dist = normalize_hanoi_district_only(segs[-1])
            head_joined = " ".join(segs[:-1])
            if tail_dist and sum(1 for ch in head_joined if ch.isalpha()) >= 3:
                if not norm_dist:
                    norm_dist = tail_dist
                segs.pop()
            else:
                break
        # Bỏ đoạn 'phường <...>' / 'p. <...>' nếu đứng sau tên phố
        filtered_segs: List[str] = []
        for idx, seg in enumerate(segs):
            if idx > 0 and re.match(r"^(?:phuong|p\.?)\s+[a-z]", seg):
                continue
            filtered_segs.append(seg)
        s = " ".join(filtered_segs or segs)

    # Dọn thêm nhãn phòng/tầng/diện tích còn sót
    s = re.sub(r"\b(?:phong|p\.?|tang|lau)\s*[a-z]?\d+[a-z]?\b", " ", s)
    s = re.sub(r"\b\d+(?:[.,]\d+)?\s*m2\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,;:-–—|")

    # 1) Trích xuất số ngõ / ngách / hẻm / số đầu đường
    alleys: List[str] = []
    explicit_matches = _EXPLICIT_ALLEY_TOKEN_RE.findall(s)
    if explicit_matches:
        for chunk in explicit_matches:
            for num in _parse_alley_num_tokens(chunk):
                if num not in alleys:
                    alleys.append(num)
    else:
        m_lead = _LEADING_ADDR_NUM_RE.match(s)
        if m_lead:
            for num in _parse_alley_num_tokens(m_lead.group(1)):
                if num not in alleys:
                    alleys.append(num)

    # 2) Trích xuất tên đường / phố chuẩn hóa
    street_work = _STREET_NOISE_PHRASES_RE.sub(" ", s)
    # Bỏ phần số nhà / ngõ / ngách ở dạng '32/18/?', '466/?', '18a', '128'
    street_work = re.sub(r"[0-9?]+(?:\s*[/\-]\s*[0-9?a-zA-Z]+)*", " ", street_work)
    street_work = re.sub(r"[^a-z\s]+", " ", street_work)
    raw_tokens = [t for t in street_work.split() if t and t not in _STREET_STOPWORDS and len(t) >= 2]

    # Nếu tên quận dính liền ở cuối không có dấu phẩy (VD '165/? Quan Nhân Thanh Xuân')
    # thì cắt tên quận cuối đi miễn là vẫn còn ít nhất 2 từ tên phố ở phía trước.
    if len(raw_tokens) >= 4:
        joined_tmp = " ".join(raw_tokens)
        for df in _HANOI_DISTRICT_FOLDED_NAMES:
            if joined_tmp.endswith(" " + df):
                prefix_toks = joined_tmp[: -(len(df) + 1)].split()
                if len(prefix_toks) >= 2:
                    if not norm_dist:
                        norm_dist = _HANOI_DISTRICT_FOLD_MAP[df]
                    raw_tokens = prefix_toks
                    break

    street_core = " ".join(raw_tokens)
    return AddressComponents(
        raw=raw,
        district=norm_dist,
        street_core=street_core,
        street_tokens=tuple(raw_tokens),
        alley_nums=tuple(alleys),
        is_bare=not bool(street_core),
    )


def _streets_match(a: AddressComponents, b: AddressComponents) -> Tuple[bool, int]:
    if not a.street_core or not b.street_core:
        return False, 0
    if a.street_core == b.street_core:
        return True, 100

    shorter, longer = (
        (a, b) if len(a.street_core) <= len(b.street_core) else (b, a)
    )
    if (len(shorter.street_tokens) >= 2 or len(shorter.street_core) >= 4) and re.search(
        rf"(?:^|\s){re.escape(shorter.street_core)}(?:\s|$)",
        longer.street_core,
    ):
        return True, 94

    set_a = set(a.street_tokens)
    set_b = set(b.street_tokens)
    min_len = min(len(set_a), len(set_b))
    overlap = len(set_a & set_b)
    if min_len >= 2 and overlap >= 2 and (overlap / min_len) >= 0.75:
        return True, 86

    return False, 0


def _format_comp_summary(c: AddressComponents) -> str:
    if not c.street_core:
        return c.raw[:50] or "(Trống)"
    if c.alley_nums:
        return f"ngõ {'/'.join(c.alley_nums)} {c.street_core}"
    return c.street_core


def verify_address_match(
    db_addresses: Sequence[str],
    db_district: str,
    tp_addresses: Sequence[str],
    tp_district: str,
) -> AddressMatchResult:
    """
    Đối chiếu thông minh địa chỉ giữa căn hộ trên DB và tin tìm thấy trên TP Source:
      - Khớp phố + có ít nhất 1 số ngõ/ngách chung -> `verified=True` (`exact_alley`)
      - Khớp phố + 1 trong 2 bên không ghi số ngõ (VD '? Bờ Sông Sét' <-> '128 Bờ Sông Sét') -> `verified=True` (`street_match`)
      - Cùng phố nhưng cả 2 bên ghi rõ số ngõ/nhà KHÁC NHAU hoàn toàn (VD '466/? La Thành' vs '120 Đê La Thành') -> CHẶN (`alley_conflict`)
      - Khác tên phố (VD 'Nguyễn Xiển' vs 'Trần Duy Hưng') -> CHẶN (`address_mismatch`)
      - Khác quận và không khớp phố -> CHẶN (`district_mismatch`)
      - Hỗ trợ tuyến phố giáp ranh 2 quận (VD Nguyễn Xiển: Thanh Xuân/Hoàng Mai, Đê La Thành: Ba Đình/Đống Đa):
        nếu trùng phố & ngõ thì vẫn cho qua kèm ghi chú rõ ràng.
    """
    db_dist = normalize_hanoi_district_only(db_district)
    tp_dist = normalize_hanoi_district_only(tp_district)

    db_comps = [
        extract_address_components(addr, db_dist)
        for addr in db_addresses
        if str(addr or "").strip()
    ]
    tp_comps = [
        extract_address_components(addr, tp_dist)
        for addr in tp_addresses
        if str(addr or "").strip()
    ]

    if not db_dist:
        db_dist = next((c.district for c in db_comps if c.district), "")
    if not tp_dist:
        tp_dist = next((c.district for c in tp_comps if c.district), "")

    db_street_comps = [c for c in db_comps if c.street_core]
    tp_street_comps = [c for c in tp_comps if c.street_core]
    dist_diff = bool(db_dist and tp_dist and db_dist != tp_dist)

    best_verified: Optional[AddressMatchResult] = None
    best_alley_conflict: Optional[AddressMatchResult] = None

    for dc in db_street_comps:
        for tc in tp_street_comps:
            matched, street_score = _streets_match(dc, tc)
            if not matched:
                continue

            if dc.alley_nums and tc.alley_nums:
                tp_set = set(tc.alley_nums)
                shared = [n for n in dc.alley_nums if n in tp_set]
                if shared:
                    score = min(100, street_score + (6 if len(shared) >= 2 else 3) - (3 if dist_diff else 0))
                    border_note = f" (giáp ranh {db_dist}/{tp_dist})" if dist_diff else ""
                    cand = AddressMatchResult(
                        verified=True,
                        level="exact_alley",
                        score=score,
                        reason=f"Khớp phố & ngõ {'/'.join(shared)}{border_note}",
                        db_summary=_format_comp_summary(dc),
                        tp_summary=_format_comp_summary(tc),
                    )
                    if best_verified is None or cand.score > best_verified.score:
                        best_verified = cand
                else:
                    cand_conf = AddressMatchResult(
                        verified=False,
                        level="alley_conflict",
                        score=35,
                        reason=(
                            f"Cùng phố '{dc.street_core}' nhưng lệch ngõ/số "
                            f"({'/'.join(dc.alley_nums)} ≠ {'/'.join(tc.alley_nums)})"
                        ),
                        db_summary=_format_comp_summary(dc),
                        tp_summary=_format_comp_summary(tc),
                    )
                    if best_alley_conflict is None or cand_conf.score > best_alley_conflict.score:
                        best_alley_conflict = cand_conf
            else:
                # 1 hoặc cả 2 bên không ghi số ngõ (VD '? Bờ Sông Sét' hoặc 'Mặt phố Dịch Vọng Hậu')
                score = min(92, street_score - (6 if dist_diff else 2))
                border_note = f" (giáp ranh {db_dist}/{tp_dist})" if dist_diff else ""
                cand = AddressMatchResult(
                    verified=True,
                    level="street_match",
                    score=score,
                    reason=f"Khớp phố '{dc.street_core}'{border_note}",
                    db_summary=_format_comp_summary(dc),
                    tp_summary=_format_comp_summary(tc),
                )
                if best_verified is None or cand.score > best_verified.score:
                    best_verified = cand

    if best_verified is not None:
        return best_verified

    if best_alley_conflict is not None:
        return best_alley_conflict

    if db_street_comps and tp_street_comps:
        dc0 = db_street_comps[0]
        tc0 = tp_street_comps[0]
        if dist_diff:
            return AddressMatchResult(
                verified=False,
                level="district_mismatch",
                score=0,
                reason=f"Lệch quận ({db_dist} ≠ {tp_dist}) & khác phố ('{dc0.street_core}' ≠ '{tc0.street_core}')",
                db_summary=_format_comp_summary(dc0),
                tp_summary=_format_comp_summary(tc0),
            )
        return AddressMatchResult(
            verified=False,
            level="address_mismatch",
            score=0,
            reason=f"Khác phố (DB: '{dc0.street_core}' ≠ App: '{tc0.street_core}')",
            db_summary=_format_comp_summary(dc0),
            tp_summary=_format_comp_summary(tc0),
        )

    if dist_diff:
        return AddressMatchResult(
            verified=False,
            level="district_mismatch",
            score=0,
            reason=f"Lệch quận (DB: {db_dist} ≠ App: {tp_dist})",
            db_summary=db_dist,
            tp_summary=tp_dist,
        )

    return AddressMatchResult(
        verified=True,
        level="district_only_fallback",
        score=60,
        reason="Thiếu tên phố để đối chiếu — khớp mã nguồn & quận",
        db_summary=db_dist or "(Không rõ)",
        tp_summary=tp_dist or "(Không rõ)",
    )


def rank_matching_search_cards(
    cards: Sequence[ListCard],
    target_norm_key: str,
    *,
    db_addresses: Sequence[str] = (),
    db_district: str = "",
) -> List[ListCard]:
    """
    Lọc tất cả thẻ có `source_code` chuẩn hóa khớp 100% với mã cần tìm, rồi xếp hạng ưu tiên:
      1. Thẻ khớp cả phố + ngõ trên tiêu đề thẻ danh sách.
      2. Thẻ khớp tên phố.
      3. Thẻ có tiêu đề chỉ ghi số phòng/tầng (VD '503', 'Tầng 4') -> vẫn giữ để mở chi tiết đọc Địa chỉ full.
      4. Thẻ bị lệch địa chỉ/quận đẩy xuống cuối.
    Trong cùng mức ưu tiên, ưu tiên thẻ đang bấm an toàn (`is_safely_tappable`).
    """
    want = normalize_source_code_key(target_norm_key)
    if not want:
        return []
    hits = [c for c in cards if normalize_source_code_key(c.source_code) == want]
    if not hits:
        return []

    has_db_addr = any(str(a or "").strip() for a in db_addresses) or bool(db_district)

    def _card_rank(idx_card: Tuple[int, ListCard]) -> Tuple[int, int, int]:
        idx, c = idx_card
        tappable_pen = 0 if c.is_safely_tappable else 1
        if not has_db_addr:
            return (0, tappable_pen, idx)

        card_comp = extract_address_components(c.title, c.district)
        if card_comp.is_bare:
            # Tiêu đề thẻ chỉ là số phòng/tầng ('503', 'P.302') -> chờ mở chi tiết kiểm tra Địa chỉ full
            db_d = normalize_hanoi_district_only(db_district)
            tp_d = normalize_hanoi_district_only(c.district)
            if db_d and tp_d and db_d != tp_d:
                return (4, tappable_pen, idx)
            return (2, tappable_pen, idx)

        res = verify_address_match(db_addresses, db_district, [c.title], c.district)
        if res.verified:
            tier = 0 if res.level == "exact_alley" else 1
            return (tier, tappable_pen, -res.score)
        if res.level == "alley_conflict":
            return (3, tappable_pen, idx)
        return (5, tappable_pen, idx)

    ranked = sorted(enumerate(hits), key=_card_rank)
    return [c for _, c in ranked]


def pick_matching_search_card(
    cards: Sequence[ListCard],
    target_norm_key: str,
    *,
    db_addresses: Sequence[str] = (),
    db_district: str = "",
) -> Optional[ListCard]:
    """Chọn thẻ khớp mã nguồn tốt nhất (ưu tiên khớp thêm địa chỉ phố/ngõ nếu truyền vào)."""
    ranked = rank_matching_search_cards(
        cards,
        target_norm_key,
        db_addresses=db_addresses,
        db_district=db_district,
    )
    return ranked[0] if ranked else None


def export_phone_backfill_report_csv(
    out_path: Path,
    groups: Sequence[PhoneLookupGroup],
    skipped_items: Sequence[PhoneSkippedEntry],
) -> int:
    """Xuất báo cáo đầy đủ (UTF-8 BOM cho Excel mở chuẩn tiếng Việt) gồm cả mã bỏ qua, lệch địa chỉ & kết quả chạy."""
    rows: List[List[str]] = []
    for g in groups:
        for a in g.apartments:
            hr = f"HR-{a.public_number:06d}" if a.public_number else ""
            rows.append(
                [
                    g.status,
                    g.category_label,
                    g.display_code,
                    hr,
                    a.apartment_id,
                    a.district,
                    a.title,
                    g.matched_tp_address,
                    a.old_phone or "(Trống)",
                    g.found_phone,
                    a.match_reason,
                    g.note or (f"Gợi ý Web cùng mã: {g.web_hint_phone}" if g.web_hint_phone else ""),
                ]
            )
    for s in skipped_items:
        hr = f"HR-{s.public_number:06d}" if s.public_number else ""
        row_status = "address_mismatch" if s.category == "address_mismatch" else "skipped_note"
        row_cat = "Lệch địa chỉ (đã chặn)" if s.category == "address_mismatch" else "Ghi chú bỏ qua"
        rows.append(
            [
                row_status,
                row_cat,
                s.source_code or "(Trống)",
                hr,
                s.apartment_id,
                s.district,
                s.title,
                s.tp_address,
                s.old_phone or "(Trống)",
                s.suggested_phone,
                s.match_reason,
                s.skip_reason,
            ]
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "Trạng thái",
                "Phân loại mã",
                "Mã nguồn",
                "Mã HR",
                "Document ID",
                "Quận",
                "Địa chỉ DB",
                "Địa chỉ TP Source",
                "SĐT cũ",
                "SĐT mới / gợi ý",
                "Lý do quét",
                "Ghi chú",
            ]
        )
        w.writerows(rows)
    return len(rows)


def export_phone_backfill_history_csv(
    out_path: Path,
    rows: Sequence[Dict[str, Any]],
) -> int:
    """Xuất bảng Lịch sử kiểm tra & Ngoại lệ đang lọc ra file CSV (UTF-8 BOM cho Excel)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "Trạng thái",
                "Mã nguồn",
                "Mã HR / ID",
                "Quận",
                "Địa chỉ hiển thị",
                "SĐT cũ",
                "SĐT mới / gợi ý",
                "Lý do / Chi tiết",
                "Cập nhật lúc",
            ]
        )
        for it in rows:
            pub = it.get("public_number")
            hr = f"HR-{int(pub):06d}" if pub else str(it.get("apartment_id") or "")
            w.writerow(
                [
                    str(it.get("status_label") or it.get("status") or ""),
                    str(it.get("source_code") or "(Trống)"),
                    hr,
                    str(it.get("district") or ""),
                    str(it.get("title") or ""),
                    str(it.get("old_phone") or ""),
                    str(it.get("new_phone") or ""),
                    str(it.get("reason") or ""),
                    str(it.get("updated_at_vn") or it.get("updated_at") or ""),
                ]
            )
    return len(rows)


def choose_exact_address_update(
    db_current_address: str,
    tp_exact_address: str,
) -> Optional[str]:
    """
    Quyết định có nên cập nhật trường `address` (Địa chỉ chính xác nội bộ) trên Firestore hay không:
      - TP Source phải có địa chỉ sạch, đủ tên phố (không phải nhãn phòng/tầng trần như '503').
      - Không ghi đè nếu 2 bên đã giống hệt nhau.
      - Không hạ cấp địa chỉ DB đang sạch (không '?') bằng địa chỉ còn dấu '?' hoặc thiếu số nhà/ngõ.
      - Ngược lại (DB đang có '?', trống, hoặc TP Source có địa chỉ đầy đủ không '?') -> trả về chuỗi mới.
    """
    tp_clean = re.sub(r"\s+", " ", str(tp_exact_address or "")).strip(" ,;-–—|")
    db_clean = re.sub(r"\s+", " ", str(db_current_address or "")).strip(" ,;-–—|")
    if not tp_clean or len(tp_clean) < 5 or is_bare_room_or_floor_label(tp_clean):
        return None

    tp_comp = extract_address_components(tp_clean)
    if not tp_comp.street_core:
        return None

    if tp_clean == db_clean:
        return None

    db_comp = extract_address_components(db_clean) if db_clean else None
    db_has_real_street = bool(db_comp and db_comp.street_core and not is_bare_room_or_floor_label(db_clean))
    db_has_q = "?" in db_clean
    tp_has_q = "?" in tp_clean

    if tp_has_q:
        # Không thay địa chỉ đã có tên phố trên DB bằng chuỗi TP Source còn dấu '?'
        if db_has_real_street:
            return None
        return tp_clean[:500]

    # TP Source không có '?': tránh hạ cấp nếu DB đã có số nhà/ngõ sạch mà TP lại chỉ có mỗi tên phố
    if not tp_comp.alley_nums and db_has_real_street and not db_has_q and db_comp and db_comp.alley_nums:
        return None

    return tp_clean[:500]


@dataclass
class PhoneBackfillJobOptions:
    groups: List[PhoneLookupGroup]
    stale_keywords: List[str]
    stale_numbers: List[str]
    clear_filters_first: bool = True
    fallback_8s_tab: bool = True
    update_search_keywords: bool = True
    update_exact_address: bool = True
    verify_address: bool = True
    always_copy_paste_search: bool = True
    dry_run: bool = False
    max_groups: int = 0  # 0 = tất cả
    delay_between_codes_s: float = 1.4


@dataclass
class _PhoneLookupOutcome:
    status: str  # found | address_mismatch | no_phone | not_found | stopped
    found_phone: str = ""
    tp_address: str = ""
    tp_exact_address: str = ""
    tp_district: str = ""
    note: str = ""
    per_apartment_matches: Dict[str, AddressMatchResult] = field(default_factory=dict)
    last_clip: str = ""


class PhoneBackfillWorker(QThread):
    """Worker chạy nền: Copy-Paste mã nguồn trên TP Source -> kiểm tra khớp địa chỉ phố/ngõ -> lấy SĐT chuẩn -> cập nhật Firestore."""

    log_emitted = pyqtSignal(str, str)  # (level, message)
    status_changed = pyqtSignal(str)
    group_updated = pyqtSignal(dict)
    progress_updated = pyqtSignal(dict)
    finished_summary = pyqtSignal(dict)
    fatal_error = pyqtSignal(str)

    def __init__(
        self,
        config: AppConfig,
        options: PhoneBackfillJobOptions,
        db: LocalDatabase,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.cfg = config
        self.opts = options
        self.local_db = db
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.clear()
            self._log("warn", "Đã tạm dừng cập nhật SĐT — bấm Tiếp tục để chạy tiếp.")
            self.status_changed.emit("Đang tạm dừng...")
        else:
            self._pause_event.set()
            self._log("info", "Tiếp tục quét & cập nhật SĐT...")

    def _wait_if_paused(self) -> bool:
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return False
            time.sleep(0.15)
        return not self._stop_event.is_set()

    def _sleep_interruptible(self, seconds: float) -> None:
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self._stop_event.is_set():
                return
            self._wait_if_paused()
            time.sleep(min(0.15, max(0.0, end - time.time())))

    def _log(self, level: str, msg: str) -> None:
        self.log_emitted.emit(level, msg)

    @staticmethod
    def _group_address_hints(group: PhoneLookupGroup) -> Tuple[List[str], str]:
        addrs: List[str] = []
        seen: Set[str] = set()
        dist = ""
        for a in group.apartments:
            if not dist and a.district:
                dist = a.district
            for val in (a.address, a.title):
                s = str(val or "").strip()
                if s and s.lower() not in seen:
                    seen.add(s.lower())
                    addrs.append(s)
        return addrs, dist

    def _lookup_phone_for_group(
        self, adb: AdbClient, group: PhoneLookupGroup, last_clip: str
    ) -> _PhoneLookupOutcome:
        tabs = ["chdv", "8s"] if self.opts.fallback_8s_tab else ["chdv"]
        queries = group.search_queries[:3] or [group.display_code]
        db_addrs, db_dist = self._group_address_hints(group)

        visited_card_sigs: Set[str] = set()
        best_mismatch: Optional[_PhoneLookupOutcome] = None
        no_phone_fallback: Optional[_PhoneLookupOutcome] = None

        for tab_idx, tab_name in enumerate(tabs):
            if self._stop_event.is_set():
                return _PhoneLookupOutcome(status="stopped", note="Đã dừng", last_clip=last_clip)
            tab_queries = queries if tab_idx == 0 else queries[:1]
            tried_folded_in_tab: Set[str] = set()

            for q in tab_queries:
                if self._stop_event.is_set():
                    return _PhoneLookupOutcome(status="stopped", note="Đã dừng", last_clip=last_clip)
                # Khi phiên đang chạy nhập ASCII không dấu, tránh tìm lặp 2 từ khóa chỉ khác dấu tiếng Việt
                q_fold_key = re.sub(r"\s+", " ", fold_vi(q)).strip()
                if (
                    adb._clipboard_paste_supported is False
                    or not self.opts.always_copy_paste_search
                ) and q_fold_key in tried_folded_in_tab:
                    continue
                tried_folded_in_tab.add(q_fold_key)

                try:
                    _xml, cards = adb.search_in_tp_source(
                        q,
                        source_tab=tab_name,
                        wait_results_s=1.35,
                        prefer_clipboard_paste=self.opts.always_copy_paste_search,
                        log_fn=self._log,
                    )
                except Exception as exc:
                    self._log("warn", f"[{group.display_code}] Lỗi tìm '{q}' ({tab_name}): {exc}")
                    continue

                ranked_cards = rank_matching_search_cards(
                    cards,
                    group.normalized_key,
                    db_addresses=db_addrs,
                    db_district=db_dist,
                )
                # Nếu kết quả trả về nhiều nhà khác cùng đầu tên (VD TIẾN ANH - 10 đứng trên TIẾN ANH - 06)
                # thì cuộn xuống thêm tối đa 2 trang để tìm thẻ khớp mã nằm phía dưới!
                if not ranked_cards and cards:
                    prev_sig = ",".join(c.dedupe_key for c in cards)
                    for _scroll_try in range(2):
                        if self._stop_event.is_set():
                            return _PhoneLookupOutcome(status="stopped", note="Đã dừng", last_clip=last_clip)
                        adb.scroll_list_down(fraction=0.62, settle_s=0.72)
                        sc_xml = adb.dump_ui_xml()
                        sc_cards = extract_list_cards(sc_xml, adb.screen_height)
                        if not sc_cards:
                            break
                        sc_sig = ",".join(c.dedupe_key for c in sc_cards)
                        ranked_cards = rank_matching_search_cards(
                            sc_cards,
                            group.normalized_key,
                            db_addresses=db_addrs,
                            db_district=db_dist,
                        )
                        if ranked_cards or sc_sig == prev_sig:
                            break
                        prev_sig = sc_sig

                if not ranked_cards:
                    continue

                # Thử tối đa 3 thẻ khớp mã nguồn (nếu thẻ đầu lệch địa chỉ sẽ tự thoát ra thử thẻ kế tiếp)
                tried_here = 0
                for cand_idx in range(min(3, len(ranked_cards))):
                    if self._stop_event.is_set():
                        return _PhoneLookupOutcome(status="stopped", note="Đã dừng", last_clip=last_clip)

                    card = ranked_cards[cand_idx]
                    card_sig = card.dedupe_key or f"{normalize_source_code_key(card.source_code)}|{card.room_name}|{card.title}"
                    if card_sig in visited_card_sigs:
                        continue
                    visited_card_sigs.add(card_sig)

                    # Nếu từ ứng viên thứ 2 trở đi sau khi vừa thoát chi tiết, đọc lại XML mới nhất để lấy tọa độ chính xác
                    if tried_here > 0:
                        fresh_xml = adb.dump_ui_xml()
                        fresh_cards = rank_matching_search_cards(
                            extract_list_cards(fresh_xml, adb.screen_height),
                            group.normalized_key,
                            db_addresses=db_addrs,
                            db_district=db_dist,
                        )
                        refound = next(
                            (
                                c
                                for c in fresh_cards
                                if (c.dedupe_key or f"{normalize_source_code_key(c.source_code)}|{c.room_name}|{c.title}") == card_sig
                            ),
                            None,
                        )
                        if refound is not None:
                            card = refound

                    tried_here += 1

                    # Căn giữa thẻ nếu nằm sát mép rồi bấm vào chi tiết
                    if not card.is_safely_tappable and card.bounds:
                        if adb.center_card_in_viewport(card.bounds):
                            xml2 = adb.dump_ui_xml()
                            cards2 = rank_matching_search_cards(
                                extract_list_cards(xml2, adb.screen_height),
                                group.normalized_key,
                                db_addresses=db_addrs,
                                db_district=db_dist,
                            )
                            card = (
                                next(
                                    (
                                        c
                                        for c in cards2
                                        if (c.dedupe_key or f"{normalize_source_code_key(c.source_code)}|{c.room_name}|{c.title}") == card_sig
                                    ),
                                    None,
                                )
                                or (cards2[0] if cards2 else card)
                            )

                    adb.tap(card.tap_x, card.tap_y, jitter=3)
                    time.sleep(random.uniform(0.95, 1.35))

                    detail_xml = adb.dump_ui_xml()
                    detail_el = find_detail_screen_elements(detail_xml)
                    if not detail_el.is_detail_screen:
                        time.sleep(0.75)
                        detail_xml = adb.dump_ui_xml()
                        detail_el = find_detail_screen_elements(detail_xml)

                    if not detail_el.is_detail_screen:
                        adb.return_to_list_screen(max_attempts=3)
                        continue

                    try:
                        raw_text = adb.copy_detail_raw_text(
                            detail_xml,
                            expected_source_code=card.source_code,
                            expected_room_name=card.room_name,
                            last_known_clip=last_clip,
                        )
                        last_clip = raw_text
                        parsed = parse_tp_source_raw_text(raw_text, card)
                        apt_parsed = parsed.get("apartment") or {}
                        raw_fields = parsed.get("fields") or {}
                        got_code_key = normalize_source_code_key(apt_parsed.get("sourceCode") or card.source_code)
                        if got_code_key and got_code_key != group.normalized_key:
                            self._log(
                                "warn",
                                f"[{group.display_code}] Tin vừa copy lệch mã ({apt_parsed.get('sourceCode')}) -> bỏ qua.",
                            )
                            continue

                        raw_addr_full = str(raw_fields.get("addressFull") or "").strip()
                        tp_room_name = str(raw_fields.get("roomName") or card.room_name or "").strip()
                        tp_exact_addr = sanitize_exact_address(
                            raw_addr_full or str(apt_parsed.get("address") or ""),
                            room_name=tp_room_name,
                        )
                        if is_bare_room_or_floor_label(tp_exact_addr):
                            tp_exact_addr = ""

                        tp_addrs: List[str] = []
                        for cand_a in (
                            raw_addr_full,
                            tp_exact_addr,
                            str(apt_parsed.get("address") or "").strip(),
                            str(apt_parsed.get("title") or "").strip(),
                            card.title,
                        ):
                            if cand_a and cand_a not in tp_addrs:
                                tp_addrs.append(cand_a)
                        tp_dist = str(apt_parsed.get("district") or card.district or "").strip()
                        tp_addr_display = tp_exact_addr or (tp_addrs[0] if tp_addrs else (tp_dist or "(Không rõ địa chỉ)"))

                        new_phone = normalize_phone_list(str(apt_parsed.get("landlordPhoneNumber") or ""))
                        still_stale = (
                            match_stale_phone(
                                new_phone,
                                keywords=self.opts.stale_keywords,
                                numbers=self.opts.stale_numbers,
                                include_empty=True,
                            )
                            if new_phone
                            else "SĐT trống"
                        )

                        # Đối chiếu địa chỉ (phố / ngõ / quận) cho từng căn trong nhóm
                        per_apt_matches: Dict[str, AddressMatchResult] = {}
                        if self.opts.verify_address:
                            for a in group.apartments:
                                per_apt_matches[a.apartment_id] = verify_address_match(
                                    [a.address, a.title],
                                    a.district,
                                    tp_addrs,
                                    tp_dist,
                                )
                            verified_list = [m for m in per_apt_matches.values() if m.verified]
                            if not verified_list:
                                sample_m = next(iter(per_apt_matches.values()))
                                self._log(
                                    "warn",
                                    f"[{group.display_code}] ⚠ Lệch địa chỉ với tin '{tp_addr_display}' "
                                    f"({sample_m.reason}) -> thử thẻ khác nếu có.",
                                )
                                if best_mismatch is None or (new_phone and not best_mismatch.found_phone):
                                    best_mismatch = _PhoneLookupOutcome(
                                        status="address_mismatch",
                                        found_phone=new_phone if (new_phone and not still_stale) else "",
                                        tp_address=tp_addr_display,
                                        tp_district=tp_dist,
                                        note=f"Lệch địa chỉ: {sample_m.reason} | TP: {tp_addr_display}",
                                        per_apartment_matches=per_apt_matches,
                                        last_clip=last_clip,
                                    )
                                continue

                        if not new_phone:
                            if no_phone_fallback is None:
                                no_phone_fallback = _PhoneLookupOutcome(
                                    status="no_phone",
                                    tp_address=tp_addr_display,
                                    tp_district=tp_dist,
                                    note=f"TP Source ({tab_name.upper()}) không có SĐT cho mã này ({tp_addr_display})",
                                    per_apartment_matches=per_apt_matches,
                                    last_clip=last_clip,
                                )
                            continue

                        if still_stale:
                            if no_phone_fallback is None:
                                no_phone_fallback = _PhoneLookupOutcome(
                                    status="no_phone",
                                    tp_address=tp_addr_display,
                                    tp_district=tp_dist,
                                    note=f"SĐT trên TP Source ({new_phone}) vẫn là mẫu cũ ({still_stale})",
                                    per_apartment_matches=per_apt_matches,
                                    last_clip=last_clip,
                                )
                            continue

                        best_m_reason = ""
                        if per_apt_matches:
                            top_m = max(
                                (m for m in per_apt_matches.values() if m.verified),
                                key=lambda x: x.score,
                            )
                            best_m_reason = f" · {top_m.reason}"
                        return _PhoneLookupOutcome(
                            status="found",
                            found_phone=new_phone,
                            tp_address=tp_addr_display,
                            tp_exact_address=tp_exact_addr,
                            tp_district=tp_dist,
                            note=f"{tab_name.upper()} ('{q}'){best_m_reason}",
                            per_apartment_matches=per_apt_matches,
                            last_clip=last_clip,
                        )
                    finally:
                        adb.return_to_list_screen(max_attempts=4)
                        time.sleep(0.35)

        if best_mismatch is not None:
            best_mismatch.last_clip = last_clip
            return best_mismatch
        if no_phone_fallback is not None:
            no_phone_fallback.last_clip = last_clip
            return no_phone_fallback
        return _PhoneLookupOutcome(
            status="not_found",
            note="Không tìm thấy mã nguồn trên TP Source",
            last_clip=last_clip,
        )

    def run(self) -> None:
        batch_id = f"phone_{uuid.uuid4().hex[:8]}"
        groups = list(self.opts.groups)
        if self.opts.max_groups and self.opts.max_groups > 0:
            groups = groups[: self.opts.max_groups]

        summary: Dict[str, Any] = {
            "batch_id": batch_id,
            "total_groups": len(groups),
            "processed_groups": 0,
            "updated_groups": 0,
            "updated_apartments": 0,
            "updated_addresses": 0,
            "mismatch_groups": 0,
            "mismatch_apartments": 0,
            "not_found_groups": 0,
            "no_phone_groups": 0,
            "error_groups": 0,
            "dry_run": self.opts.dry_run,
            "stopped": False,
        }

        if not groups:
            self.finished_summary.emit(summary)
            return

        fb: Optional[FirebaseRestClient] = None
        adb = AdbClient(self.cfg.adb_path, self.cfg.device_serial)
        revalidated_ids: List[str] = []

        try:
            self.status_changed.emit("Đang kết nối LDPlayer 9...")
            serial, w, h = adb.connect()
            adb.ensure_target_app()
            self._log("ok", f"Kết nối LDPlayer ({serial}, {w}x{h}) — TP Source sẵn sàng.")

            if not self.opts.dry_run:
                fb = FirebaseRestClient(
                    self.cfg.service_account_path, self.cfg.storage_bucket
                )
                self._log("info", f"Kết nối Firebase project: {fb.project_id}")
            else:
                self._log("warn", "Chế độ CHẠY THỬ (Dry-run): chỉ tra cứu TP Source & kiểm tra địa chỉ, KHÔNG ghi Firestore.")

            # Đưa về màn danh sách & gỡ bộ lọc nếu bật
            adb.return_to_list_screen(max_attempts=4)
            if self.opts.clear_filters_first:
                self.status_changed.emit("Đang gỡ bộ lọc trên TP Source...")
                try:
                    adb.clear_tp_source_native_filters(source_tab="chdv", log_fn=self._log)
                except Exception as exc:
                    self._log("warn", f"Không gỡ được bộ lọc tự động ({exc}) — tiếp tục tìm kiếm.")

            last_clip = ""
            total_g = len(groups)

            for idx, grp in enumerate(groups, start=1):
                if self._stop_event.is_set() or not self._wait_if_paused():
                    summary["stopped"] = True
                    break

                self.status_changed.emit(
                    f"[{idx}/{total_g}] Đang tìm mã {grp.display_code} ({len(grp.apartments)} căn)..."
                )
                self.group_updated.emit(
                    {
                        "key": grp.normalized_key,
                        "status": "running",
                        "found_phone": "",
                        "tp_address": "",
                        "note": "Đang Copy-Paste tìm & đối chiếu địa chỉ...",
                    }
                )

                try:
                    outcome = self._lookup_phone_for_group(adb, grp, last_clip)
                    last_clip = outcome.last_clip

                    if outcome.status == "stopped":
                        summary["stopped"] = True
                        break

                    summary["processed_groups"] += 1
                    grp.matched_tp_address = outcome.tp_address

                    if outcome.status == "address_mismatch":
                        summary["mismatch_groups"] += 1
                        summary["mismatch_apartments"] += len(grp.apartments)
                        grp.status = "address_mismatch"
                        grp.found_phone = outcome.found_phone
                        grp.note = outcome.note
                        self._log(
                            "warn",
                            f"[{idx}/{total_g}] ⚠ {grp.display_code}: CHẶN CẬP NHẬT do {outcome.note}"
                            + (f" (SĐT gợi ý: {outcome.found_phone})" if outcome.found_phone else ""),
                        )

                        mismatch_entries: List[Dict[str, Any]] = []
                        db_notes: List[Dict[str, Any]] = []
                        for a in grp.apartments:
                            m_res = outcome.per_apartment_matches.get(a.apartment_id)
                            reason_txt = (
                                f"Lệch địa chỉ ({m_res.reason}) | TP: {outcome.tp_address}"
                                if m_res
                                else outcome.note
                            )
                            if outcome.found_phone:
                                reason_txt += f" | SĐT app: {outcome.found_phone}"
                            db_notes.append(
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "new_phone": outcome.found_phone,
                                    "status": "address_mismatch",
                                    "reason": reason_txt,
                                }
                            )
                            mismatch_entries.append(
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "match_reason": a.match_reason,
                                    "skip_reason": reason_txt,
                                    "category": "address_mismatch",
                                    "suggested_phone": outcome.found_phone,
                                    "tp_address": outcome.tp_address,
                                }
                            )
                        self.local_db.upsert_phone_backfill_notes(db_notes)
                        self.group_updated.emit(
                            {
                                "key": grp.normalized_key,
                                "status": "address_mismatch",
                                "found_phone": outcome.found_phone,
                                "tp_address": outcome.tp_address,
                                "note": outcome.note,
                                "mismatch_entries": mismatch_entries,
                            }
                        )

                    elif outcome.status in ("not_found", "no_phone"):
                        st = outcome.status
                        if st == "no_phone":
                            summary["no_phone_groups"] += 1
                        else:
                            summary["not_found_groups"] += 1
                        grp.status = st
                        grp.note = outcome.note
                        self._log("warn", f"[{idx}/{total_g}] {grp.display_code}: {outcome.note}")
                        self.local_db.upsert_phone_backfill_notes(
                            [
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "new_phone": "",
                                    "status": st,
                                    "reason": outcome.note,
                                }
                                for a in grp.apartments
                            ]
                        )
                        self.group_updated.emit(
                            {
                                "key": grp.normalized_key,
                                "status": st,
                                "found_phone": "",
                                "tp_address": outcome.tp_address,
                                "note": outcome.note,
                            }
                        )

                    else:
                        # outcome.status == "found"
                        found_phone = outcome.found_phone
                        grp.found_phone = found_phone

                        matched_apts: List[PhoneTargetApartment] = []
                        mismatched_apts: List[Tuple[PhoneTargetApartment, AddressMatchResult]] = []
                        if self.opts.verify_address and outcome.per_apartment_matches:
                            for a in grp.apartments:
                                m_res = outcome.per_apartment_matches.get(a.apartment_id)
                                if m_res is None or m_res.verified:
                                    matched_apts.append(a)
                                else:
                                    mismatched_apts.append((a, m_res))
                        else:
                            matched_apts = list(grp.apartments)

                        mismatch_entries = []
                        mismatch_db_notes: List[Dict[str, Any]] = []
                        for a, m_res in mismatched_apts:
                            reason_txt = (
                                f"Lệch địa chỉ trong cùng mã ({m_res.reason}) | "
                                f"TP: {outcome.tp_address} | SĐT app: {found_phone}"
                            )
                            mismatch_db_notes.append(
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "new_phone": found_phone,
                                    "status": "address_mismatch",
                                    "reason": reason_txt,
                                }
                            )
                            mismatch_entries.append(
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "match_reason": a.match_reason,
                                    "skip_reason": reason_txt,
                                    "category": "address_mismatch",
                                    "suggested_phone": found_phone,
                                    "tp_address": outcome.tp_address,
                                }
                            )

                        if mismatched_apts:
                            summary["mismatch_apartments"] += len(mismatched_apts)
                            self.local_db.upsert_phone_backfill_notes(mismatch_db_notes)

                        if self.opts.dry_run:
                            grp.status = "dry_found"
                            addr_would_update = (
                                sum(
                                    1
                                    for a in matched_apts
                                    if choose_exact_address_update(a.address, outcome.tp_exact_address)
                                )
                                if self.opts.update_exact_address
                                else 0
                            )
                            extra_blk = f", chặn {len(mismatched_apts)} căn lệch ĐC" if mismatched_apts else ""
                            extra_addr = (
                                f" · sửa ĐC chính xác {addr_would_update} căn -> '{outcome.tp_exact_address}'"
                                if addr_would_update > 0
                                else ""
                            )
                            grp.note = (
                                f"[Dry-run] Khớp {len(matched_apts)}/{len(grp.apartments)} căn → {found_phone}"
                                f"{extra_addr}{extra_blk} ({outcome.note})"
                            )
                            summary["updated_groups"] += 1
                            summary["updated_apartments"] += len(matched_apts)
                            summary["updated_addresses"] += addr_would_update
                            self._log(
                                "ok",
                                f"[{idx}/{total_g}] [Dry-run] {grp.display_code}: {grp.note}",
                            )
                            self.group_updated.emit(
                                {
                                    "key": grp.normalized_key,
                                    "status": "dry_found",
                                    "found_phone": found_phone,
                                    "tp_address": outcome.tp_address,
                                    "note": grp.note,
                                    "mismatch_entries": mismatch_entries,
                                }
                            )
                        else:
                            assert fb is not None
                            updated_here = 0
                            updated_addr_here = 0
                            updated_cache_docs: List[Dict[str, Any]] = []
                            note_entries: List[Dict[str, Any]] = []
                            for a in matched_apts:
                                addr_to_write = (
                                    choose_exact_address_update(a.address, outcome.tp_exact_address)
                                    if self.opts.update_exact_address
                                    else None
                                )
                                kw_list = (
                                    build_apartment_search_keywords(
                                        a.raw_doc,
                                        found_phone,
                                        new_address=addr_to_write,
                                    )
                                    if self.opts.update_search_keywords
                                    else None
                                )
                                new_updated_at = fb.update_apartment_phone(
                                    a.apartment_id,
                                    found_phone,
                                    new_address=addr_to_write,
                                    search_keywords=kw_list,
                                    skip_revalidate=True,
                                )
                                revalidated_ids.append(a.apartment_id)
                                self.local_db.record_phone_change(
                                    apartment_id=a.apartment_id,
                                    public_number=a.public_number,
                                    source_code=a.source_code or grp.display_code,
                                    title=a.title,
                                    old_phone=a.old_phone,
                                    new_phone=found_phone,
                                    mode="batch_source_lookup",
                                    batch_id=batch_id,
                                )
                                doc_copy = dict(a.raw_doc)
                                doc_copy["landlordPhoneNumber"] = found_phone
                                if addr_to_write:
                                    doc_copy["address"] = addr_to_write
                                    a.address = addr_to_write
                                    updated_addr_here += 1
                                doc_copy["updatedAt"] = new_updated_at
                                updated_cache_docs.append(doc_copy)
                                m_ok = outcome.per_apartment_matches.get(a.apartment_id)
                                ok_reason = (
                                    f"{outcome.note} ({m_ok.reason})" if m_ok else outcome.note
                                )
                                if addr_to_write:
                                    ok_reason += f" | ĐC chính xác -> {addr_to_write}"
                                note_entries.append(
                                    {
                                        "apartment_id": a.apartment_id,
                                        "public_number": a.public_number,
                                        "source_code": grp.display_code,
                                        "district": a.district,
                                        "title": a.title,
                                        "old_phone": a.old_phone,
                                        "new_phone": found_phone,
                                        "status": "updated",
                                        "reason": ok_reason,
                                    }
                                )
                                updated_here += 1

                            if updated_cache_docs:
                                self.local_db.upsert_live_cache(updated_cache_docs)
                            if note_entries:
                                self.local_db.upsert_phone_backfill_notes(note_entries)
                            summary["updated_groups"] += 1
                            summary["updated_apartments"] += updated_here
                            summary["updated_addresses"] += updated_addr_here
                            st_done = "partial_updated" if mismatched_apts else "updated"
                            grp.status = st_done
                            extra_addr = (
                                f" · sửa ĐC chính xác {updated_addr_here} căn -> '{outcome.tp_exact_address}'"
                                if updated_addr_here > 0
                                else ""
                            )
                            extra_blk = (
                                f", giữ nguyên {len(mismatched_apts)} căn lệch ĐC"
                                if mismatched_apts
                                else ""
                            )
                            grp.note = (
                                f"Đã cập nhật {updated_here}/{len(grp.apartments)} căn"
                                f"{extra_addr}{extra_blk} ({outcome.note})"
                            )
                            self._log(
                                "ok",
                                f"[{idx}/{total_g}] ✅ {grp.display_code}: {grp.note} → {found_phone}",
                            )
                            self.group_updated.emit(
                                {
                                    "key": grp.normalized_key,
                                    "status": st_done,
                                    "found_phone": found_phone,
                                    "tp_address": outcome.tp_address,
                                    "note": grp.note,
                                    "mismatch_entries": mismatch_entries,
                                }
                            )
                except Exception as exc:
                    summary["error_groups"] += 1
                    err_msg = str(exc)
                    grp.status = "error"
                    grp.note = f"Lỗi: {err_msg[:140]}"
                    self._log("error", f"[{idx}/{total_g}] Lỗi mã {grp.display_code}: {err_msg}")
                    try:
                        self.local_db.upsert_phone_backfill_notes(
                            [
                                {
                                    "apartment_id": a.apartment_id,
                                    "public_number": a.public_number,
                                    "source_code": grp.display_code,
                                    "district": a.district,
                                    "title": a.title,
                                    "old_phone": a.old_phone,
                                    "new_phone": "",
                                    "status": "error",
                                    "reason": f"Lỗi thao tác: {err_msg[:220]}",
                                }
                                for a in grp.apartments
                            ]
                        )
                    except Exception:
                        pass
                    self.group_updated.emit(
                        {
                            "key": grp.normalized_key,
                            "status": "error",
                            "found_phone": "",
                            "tp_address": "",
                            "note": grp.note,
                        }
                    )
                    try:
                        adb.return_to_list_screen(max_attempts=3)
                    except Exception:
                        pass

                self.progress_updated.emit(dict(summary))
                if idx < total_g and not self._stop_event.is_set():
                    self._sleep_interruptible(
                        max(0.4, float(self.opts.delay_between_codes_s)) + random.uniform(0.0, 0.45)
                    )

            # Dọn ô tìm kiếm & ping revalidate cache web 1 lần cho toàn bộ căn đã sửa
            adb.clear_search_query()
            if fb is not None and revalidated_ids:
                self.status_changed.emit(f"Đang làm mới cache web cho {len(revalidated_ids)} căn...")
                for i in range(0, len(revalidated_ids), 80):
                    fb.revalidate_apartments_batch(
                        revalidated_ids[i : i + 80],
                        web_base_url=self.cfg.web_base_url,
                        revalidate_secret=self.cfg.revalidate_secret,
                    )

            self.status_changed.emit("Hoàn tất cập nhật SĐT!")
            self.finished_summary.emit(summary)
        except Exception as exc:
            self._log("error", f"Lỗi nghiêm trọng: {exc}")
            self.fatal_error.emit(str(exc))
        finally:
            if fb is not None:
                fb.close()
