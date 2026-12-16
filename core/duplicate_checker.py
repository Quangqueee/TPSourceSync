from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .parser import VN_TZ, fold_vi, parse_tp_source_date

_STOP_WORDS = {
    "ha", "noi", "quan", "phuong", "duong", "pho", "so", "nha",
    "ngo", "ngach", "hem", "can", "ho", "cho", "thue", "chung",
    "cu", "mini", "chdv", "phong", "p", "tang", "lau",
}


def normalize_source_code_key(code: str) -> str:
    """Chuẩn hóa mã nguồn nội bộ để đối chiếu chắc chắn (ĐĐ0124 -> DD0124, BĐ0042 -> BD0042)."""
    return re.sub(r"[^A-Z0-9]", "", fold_vi(code).upper())


def _addr_tokens(text: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9\s/]", " ", fold_vi(text))
    return {t for t in clean.split() if len(t) >= 2 and t not in _STOP_WORDS}


def extract_room_tokens(text: str) -> set[str]:
    """Trích xuất mã số phòng (VD: '301,401', 'P.504', 'Phòng 603A') -> {'301', '401'}."""
    found = set()
    for part in re.split(r"[,;/\s&+-]+", fold_vi(text)):
        p = re.sub(r"^(?:p\.?|phòng|phong)\s*", "", part.strip())
        if re.match(r"^\d{2,4}[a-z]?$", p):
            found.add(p)
    return found


def extract_live_room_tokens(apt: Dict[str, Any]) -> set[str]:
    text = f"{apt.get('address') or ''} {apt.get('title') or ''} {apt.get('details') or ''}"
    chunks = re.findall(
        r"(?:p\.?|phòng|phong)\s*([0-9a-zA-Z,./&\s-]{2,18})",
        text,
        re.IGNORECASE,
    )
    tokens: set[str] = set()
    for chunk in chunks:
        tokens.update(extract_room_tokens(chunk))
    return tokens


def parse_iso_utc(value: Any) -> Optional[datetime]:
    s = str(value or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=VN_TZ)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def get_live_apartment_freshness(apt: Dict[str, Any]) -> Tuple[Optional[datetime], str]:
    """
    Lấy mốc thời gian mới nhất của căn hộ trên web: max(createdAt, updatedAt).
    Trả về (datetime UTC, chuỗi hiển thị dd/mm/yyyy HH:MM theo giờ VN).
    """
    c_dt = parse_iso_utc(apt.get("createdAt"))
    u_dt = parse_iso_utc(apt.get("updatedAt"))
    candidates = [d for d in (c_dt, u_dt) if d is not None]
    if not candidates:
        chk = str(apt.get("availabilityCheckedAt") or "").strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", chk):
            d = datetime.fromisoformat(f"{chk}T00:00:00+07:00").astimezone(timezone.utc)
            return d, chk
        return None, "Chưa rõ ngày"
    latest = max(candidates)
    vn_str = latest.astimezone(VN_TZ).strftime("%H:%M %d/%m/%Y")
    return latest, vn_str


def evaluate_auto_push_eligibility(
    *,
    source_posted_at: str,
    live_apt: Dict[str, Any],
    cand_price: float,
    only_same_price: bool = True,
    min_age_hours: int = 12,
    last_pushed_at: Optional[datetime] = None,
    cooldown_hours: int = 12,
) -> Tuple[bool, str, float]:
    """
    Kiểm tra căn trùng CHẮC CHẮN có đủ điều kiện Push lên đầu website hay không:
      1. TP Source phải có ngày đăng hợp lệ và MỚI HƠN căn trên web ít nhất `min_age_hours` giờ.
      2. Không nằm trong cooldown đã push gần đây.
      3. Giá không thay đổi (nếu `only_same_price=True`).
    """
    src_dt = parse_tp_source_date(source_posted_at)
    if not src_dt:
        return False, "Tin TP Source không có ngày giờ đăng để so sánh.", 0.0

    src_utc = src_dt.astimezone(timezone.utc)
    web_dt, web_str = get_live_apartment_freshness(live_apt)
    if not web_dt:
        return False, "Căn trên web chưa có mốc ngày createdAt/updatedAt.", 0.0

    diff_hours = (src_utc - web_dt).total_seconds() / 3600.0
    if diff_hours < float(min_age_hours):
        if diff_hours <= 0:
            return False, f"Bản trên web ({web_str}) mới hơn hoặc bằng TP Source ({source_posted_at}).", diff_hours
        return (
            False,
            f"TP Source mới hơn web {diff_hours:.1f}h (chưa đủ ngưỡng tối thiểu {min_age_hours}h).",
            diff_hours,
        )

    if last_pushed_at is not None:
        now_utc = datetime.now(timezone.utc)
        lp = last_pushed_at if last_pushed_at.tzinfo else last_pushed_at.replace(tzinfo=timezone.utc)
        since_push_h = (now_utc - lp.astimezone(timezone.utc)).total_seconds() / 3600.0
        if since_push_h < float(cooldown_hours):
            return (
                False,
                f"Đã Push căn này cách đây {since_push_h:.1f}h (cooldown {cooldown_hours}h).",
                diff_hours,
            )

    web_price = float(live_apt.get("price") or 0)
    if only_same_price and cand_price > 0 and web_price > 0 and abs(cand_price - web_price) > 0.05:
        return (
            False,
            f"Giá thay đổi (TP Source: {cand_price}tr vs Web: {web_price}tr) — không tự Push, chờ kiểm tra giá.",
            diff_hours,
        )

    return (
        True,
        f"TP Source ({source_posted_at}) mới hơn web ({web_str}) +{diff_hours:.1f}h",
        diff_hours,
    )


class LiveDuplicateIndex:
    """Chỉ mục tiền xử lý cho danh sách căn live để giảm chi phí quét trùng lặp trong batch lớn."""

    def __init__(self, live_apartments: List[Dict[str, Any]]) -> None:
        self.entries: List[Tuple[Any, ...]] = []
        self.by_code: Dict[str, List[int]] = {}
        self.by_district: Dict[str, List[int]] = {}
        self.no_district: List[int] = []
        for apt in live_apartments:
            self.add(apt)

    def add(self, apt: Dict[str, Any]) -> None:
        idx = len(self.entries)
        ex_code = normalize_source_code_key(str(apt.get("sourceCode") or ""))
        ex_dist = fold_vi(str(apt.get("district") or ""))
        ex_type = str(apt.get("roomType") or "").lower()
        ex_price = float(apt.get("price") or 0)
        ex_area = float(apt.get("area") or 0)
        ex_title = str(apt.get("title") or "")
        ex_addr = str(apt.get("address") or "")
        ex_addr_tokens = _addr_tokens(f"{ex_title} {ex_addr}")
        ex_room_tokens = extract_live_room_tokens(apt)
        self.entries.append(
            (
                apt,
                ex_code,
                ex_dist,
                ex_type,
                ex_price,
                ex_area,
                ex_title,
                ex_addr,
                ex_addr_tokens,
                ex_room_tokens,
            )
        )
        if len(ex_code) >= 3:
            self.by_code.setdefault(ex_code, []).append(idx)
        if ex_dist:
            self.by_district.setdefault(ex_dist, []).append(idx)
        else:
            self.no_district.append(idx)

    def candidate_entries(self, cand_code: str, cand_dist: str) -> List[Tuple[Any, ...]]:
        if not cand_dist:
            return self.entries
        seen: set[int] = set()
        out: List[Tuple[Any, ...]] = []
        buckets: List[List[int]] = [
            self.by_district.get(cand_dist, []),
            self.no_district,
        ]
        if len(cand_code) >= 3:
            buckets.append(self.by_code.get(cand_code, []))
        for b in buckets:
            for idx in b:
                if idx not in seen:
                    seen.add(idx)
                    out.append(self.entries[idx])
        return out


def find_live_duplicates(
    candidate: Dict[str, Any],
    live_apartments: List[Dict[str, Any]],
    max_results: int = 3,
    *,
    index: Optional[LiveDuplicateIndex] = None,
) -> List[Dict[str, Any]]:
    """
    So khớp ứng viên với danh sách căn hộ đang có trên website (`apartments`).
    Lấy **Mã nguồn nội bộ (`sourceCode`)** làm khóa đối chiếu chính (KHÔNG dùng mã HR để so).
    Gắn cờ `exactPushEligible = True` chỉ khi khớp CHẮC CHẮN DUY NHẤT 1 phòng.
    """
    if index is None and not live_apartments:
        return []
    if index is not None and not index.entries:
        return []

    cand_code = normalize_source_code_key(str(candidate.get("sourceCode") or ""))
    cand_room = str(candidate.get("roomName") or "").strip()
    cand_room_tokens = extract_room_tokens(cand_room)
    cand_dist = fold_vi(str(candidate.get("district") or ""))
    cand_type = str(candidate.get("roomType") or "").lower()
    cand_price = float(candidate.get("price") or 0)
    cand_area = float(candidate.get("area") or 0)
    cand_addr_tokens = _addr_tokens(
        f"{candidate.get('title') or ''} {candidate.get('address') or ''}"
    )

    matches: List[Dict[str, Any]] = []

    if index is not None:
        iter_items = index.candidate_entries(cand_code, cand_dist)
    else:
        iter_items = [
            (
                apt,
                normalize_source_code_key(str(apt.get("sourceCode") or "")),
                fold_vi(str(apt.get("district") or "")),
                str(apt.get("roomType") or "").lower(),
                float(apt.get("price") or 0),
                float(apt.get("area") or 0),
                str(apt.get("title") or ""),
                str(apt.get("address") or ""),
                None,
                None,
            )
            for apt in live_apartments
        ]

    for (
        apt,
        ex_code,
        ex_dist,
        ex_type,
        ex_price,
        ex_area,
        ex_title,
        ex_addr,
        pre_addr_tokens,
        pre_room_tokens,
    ) in iter_items:
        price_diff = abs(cand_price - ex_price) if (cand_price > 0 and ex_price > 0) else 999.0
        area_diff = abs(cand_area - ex_area) if (cand_area > 0 and ex_area > 0) else 999.0
        same_type = bool(cand_type and ex_type and cand_type == ex_type and cand_type != "other")

        score = 0
        exact_room_confirmed = False
        reasons: List[str] = []

        if cand_code and len(cand_code) >= 3 and ex_code == cand_code:
            ex_room_tokens = (
                pre_room_tokens if pre_room_tokens is not None else extract_live_room_tokens(apt)
            )
            shared_rooms = cand_room_tokens & ex_room_tokens
            if shared_rooms and price_diff <= 1.0 and area_diff <= 4.0:
                score = 99
                exact_room_confirmed = True
                reasons.append(
                    f"Trùng mã nội bộ {apt.get('sourceCode')} + cùng phòng {', '.join(sorted(shared_rooms))}"
                )
            elif shared_rooms:
                score = 90
                reasons.append(
                    f"Trùng mã nội bộ {apt.get('sourceCode')} + phòng {', '.join(sorted(shared_rooms))} (lệch giá/DT)"
                )
            elif cand_room_tokens and ex_room_tokens and not shared_rooms:
                # Khác hẳn số phòng trong cùng tòa (VD: 504 vs 301) -> KHÔNG coi là trùng phòng
                continue
            elif same_type and price_diff <= 0.3 and area_diff <= 2.5:
                score = 93
                reasons.append(
                    f"Trùng mã nội bộ {apt.get('sourceCode')}, cùng loại phòng, giá & DT"
                )
            elif price_diff <= 0.4 and area_diff <= 3.0:
                score = 84
                reasons.append(
                    f"Trùng mã nội bộ {apt.get('sourceCode')}, giá & DT sát nhau"
                )
            elif same_type and (price_diff <= 1.0 or area_diff <= 5.0):
                score = 68
                reasons.append(f"Cùng mã nội bộ {apt.get('sourceCode')} & loại phòng")
            else:
                continue
        else:
            if cand_dist and ex_dist and cand_dist != ex_dist:
                continue
            if not cand_addr_tokens:
                continue
            ex_tokens = (
                pre_addr_tokens
                if pre_addr_tokens is not None
                else _addr_tokens(f"{ex_title} {ex_addr}")
            )
            if not ex_tokens:
                continue
            overlap = len(cand_addr_tokens & ex_tokens) / max(
                1, min(len(cand_addr_tokens), len(ex_tokens))
            )
            ex_room_tokens = (
                pre_room_tokens if pre_room_tokens is not None else extract_live_room_tokens(apt)
            )
            shared_rooms = cand_room_tokens & ex_room_tokens
            if overlap >= 0.8 and shared_rooms and same_type and price_diff <= 0.3:
                score = 94
                exact_room_confirmed = True
                reasons.append(f"Trùng địa chỉ, phòng {', '.join(sorted(shared_rooms))} & giá")
            elif overlap >= 0.75 and same_type and price_diff <= 0.2 and area_diff <= 2.0:
                score = 85
                reasons.append("Cùng địa chỉ, loại phòng, giá & diện tích")
            elif overlap >= 0.78 and price_diff <= 0.2 and area_diff <= 2.0:
                score = 72
                reasons.append("Địa chỉ, giá & diện tích gần trùng")
            else:
                continue

        if score < 65:
            continue

        confidence = "high" if score >= 82 else "medium"
        pub_num = apt.get("publicNumber")
        _dt, web_fresh_str = get_live_apartment_freshness(apt)
        matches.append(
            {
                "id": str(apt.get("id") or ""),
                "publicNumber": int(pub_num) if isinstance(pub_num, (int, float)) and pub_num > 0 else None,
                "sourceCode": str(apt.get("sourceCode") or ""),
                "title": ex_title[:160],
                "address": ex_addr[:200],
                "price": ex_price,
                "area": ex_area,
                "roomType": ex_type,
                "landlordPhoneNumber": str(apt.get("landlordPhoneNumber") or "").strip(),
                "status": str(apt.get("status") or ""),
                "source": "web_live",
                "webFreshnessStr": web_fresh_str,
                "createdAt": apt.get("createdAt"),
                "updatedAt": apt.get("updatedAt"),
                "availabilityCheckedAt": apt.get("availabilityCheckedAt"),
                "confidence": confidence,
                "exactRoomConfirmed": exact_room_confirmed,
                "reason": "; ".join(reasons),
                "_score": score,
            }
        )

    matches.sort(key=lambda m: m["_score"], reverse=True)
    # Chỉ đánh dấu exactPushEligible khi có ĐÚNG 1 ứng viên top >= 92 (tránh push nhầm nếu nhiều căn giống hệt)
    top_high_count = sum(1 for m in matches if m["_score"] >= 90)
    cleaned: List[Dict[str, Any]] = []
    for idx, m in enumerate(matches[:max_results]):
        item = dict(m)
        score_val = item.pop("_score", 0)
        item["exactPushEligible"] = (
            idx == 0
            and top_high_count == 1
            and (item.get("exactRoomConfirmed") or score_val >= 93)
        )
        cleaned.append(item)
    return cleaned


def find_inbox_room_duplicate(
    candidate: Dict[str, Any],
    inbox_items: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """
    Kiểm tra xem cùng (mã nguồn nội bộ + phòng + giá + DT) đã nằm trong Hộp thư nháp chưa
    (ngay cả khi TP Source vừa đăng lại ở ngày/giờ khác).
    """
    cand_code = normalize_source_code_key(str(candidate.get("sourceCode") or ""))
    if not cand_code:
        return None
    cand_rooms = extract_room_tokens(str(candidate.get("roomName") or ""))
    cand_price = float(candidate.get("price") or 0)
    cand_area = float(candidate.get("area") or 0)

    for item in inbox_items:
        apt = item.get("apartment") or {}
        ex_code = normalize_source_code_key(str(apt.get("sourceCode") or ""))
        if ex_code != cand_code:
            continue
        ex_rooms = extract_room_tokens(str(apt.get("roomName") or ""))
        if cand_rooms and ex_rooms and not (cand_rooms & ex_rooms):
            continue
        ex_price = float(apt.get("price") or 0)
        ex_area = float(apt.get("area") or 0)
        if abs(cand_price - ex_price) <= 0.2 and abs(cand_area - ex_area) <= 2.0:
            return item
    return None
