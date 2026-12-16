from __future__ import annotations

import os
import random
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import win32clipboard
import win32con

from .parser import (
    TARGET_PACKAGE,
    TP_SOURCE_FILTER_DISTRICTS,
    TP_SOURCE_ROOM_FILTERS,
    Bounds,
    extract_list_cards,
    find_detail_screen_elements,
    find_filter_sheet_elements,
    find_list_header_elements,
    fold_vi,
    parse_tp_source_raw_text,
    parse_ui_nodes,
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SENTINEL_PREFIX = "__TPSYNC_CLIP_"


def get_clipboard_text(retries: int = 12) -> str:
    """Đọc clipboard Windows UTF-16/Unicode trực tiếp qua Win32 API (tự retry nếu LDPlayer đang khóa clipboard)."""
    for attempt in range(max(1, retries)):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    val = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    return str(val or "")
                return ""
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(min(0.10, 0.03 + 0.012 * attempt))
    return ""


def set_clipboard_text(text: str, retries: int = 12) -> bool:
    """Ghi chuỗi UTF-16 vào clipboard Windows an toàn, chống lỗi Access Denied khi LDPlayer đang đồng bộ."""
    payload = str(text or "")
    for attempt in range(max(1, retries)):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, payload)
                return True
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(min(0.10, 0.03 + 0.012 * attempt))
    return False


def force_refresh_clipboard(text: str, *, settle_s: float = 0.40) -> bool:
    """Ép Windows phát lại sự kiện WM_CLIPBOARDUPDATE để LDPlayer 9 đồng bộ lại clipboard PC -> Android."""
    payload = str(text or "")
    set_clipboard_text("")
    time.sleep(0.06)
    ok = set_clipboard_text(payload)
    if ok and settle_s > 0:
        time.sleep(settle_s)
    return ok


def is_sentinel(text: str) -> bool:
    return str(text or "").strip().startswith(_SENTINEL_PREFIX)


def _norm_token(s: str) -> str:
    return re.sub(r"\s+", "", fold_vi(str(s or "")))


def _check_clip_matches_card(
    clip_text: str,
    expected_source_code: str = "",
    expected_room_name: str = "",
) -> Tuple[bool, str]:
    text = str(clip_text or "").strip()
    if len(text) < 15:
        return False, "Clipboard quá ngắn"
    parsed = parse_tp_source_raw_text(text, None)
    apt = parsed["apartment"]
    got_code = _norm_token(apt.get("sourceCode", ""))
    got_room = _norm_token(apt.get("roomName", ""))
    exp_code = _norm_token(expected_source_code)
    exp_room = _norm_token(expected_room_name)

    if exp_code and got_code and exp_code != got_code:
        return False, f"Lệch mã nguồn (kỳ vọng {expected_source_code}, đọc được {apt.get('sourceCode')})"
    if exp_room and got_room and exp_room != got_room:
        # Cho phép khớp lỏng nếu 1 bên là "301,401" và bên kia là "301, 401" (đã xóa space)
        return False, f"Lệch tên phòng (kỳ vọng {expected_room_name}, đọc được {apt.get('roomName')})"
    if not got_code and not apt.get("address"):
        return False, "Clipboard không chứa dữ liệu căn hộ TP Source"
    return True, ""


class AdbClient:
    def __init__(self, adb_path: str = "adb", serial: str = "") -> None:
        self.adb_path = adb_path or "adb"
        self.serial = serial.strip()
        self.screen_width = 1080
        self.screen_height = 1920
        # Tự dò 1 lần mỗi phiên xem Flutter EditText trên LDPlayer có nhận KEYCODE_PASTE không
        self._clipboard_paste_supported: Optional[bool] = None

    def _run_raw(self, args: List[str], *, timeout: float = 15.0) -> bytes:
        cmd = [self.adb_path]
        if self.serial:
            cmd.extend(["-s", self.serial])
        cmd.extend(args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(err or f"ADB thoát mã {proc.returncode}")
        return proc.stdout

    def run(self, args: List[str], *, timeout: float = 15.0) -> str:
        return self._run_raw(args, timeout=timeout).decode("utf-8", errors="replace")

    def list_devices(self) -> List[str]:
        proc = subprocess.run(
            [self.adb_path, "devices"],
            capture_output=True,
            timeout=15.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = proc.stdout.decode("utf-8", errors="replace")
        devices: List[str] = []
        for raw_line in out.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("List of") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices

    def connect(self) -> Tuple[str, int, int]:
        devices = self.list_devices()
        if not devices:
            raise RuntimeError(
                "Không thấy LDPlayer 9 kết nối qua ADB. Hãy mở LDPlayer và bật Debug ADB -> Bật kết nối local."
            )
        if self.serial:
            if self.serial not in devices:
                raise RuntimeError(
                    f"Thiết bị '{self.serial}' không online. Đang có: {', '.join(devices)}"
                )
        else:
            self.serial = next(
                (d for d in devices if d.startswith("emulator-")), devices[0]
            )
        try:
            size_out = self.run(["shell", "wm", "size"], timeout=8.0)
            m = re.search(r"(\d+)x(\d+)", size_out)
            if m:
                self.screen_width = int(m.group(1))
                self.screen_height = int(m.group(2))
        except Exception:
            pass
        return self.serial, self.screen_width, self.screen_height

    def get_focused_package(self) -> Tuple[str, str]:
        out = self.run(["shell", "dumpsys", "window"], timeout=12.0)
        for line in out.splitlines():
            if "mCurrentFocus=" in line or "mFocusedApp=" in line:
                m = re.search(r"([a-zA-Z0-9_.]+/[a-zA-Z0-9_.$]+)", line)
                if m:
                    comp = m.group(1)
                    return comp.split("/", 1)[0], comp
        return "", ""

    def ensure_target_app(self) -> None:
        pkg, comp = self.get_focused_package()
        if pkg != TARGET_PACKAGE:
            raise RuntimeError(
                f"LDPlayer chưa mở app TP Source ({TARGET_PACKAGE}). Hiện đang mở: {comp or 'không rõ'}."
            )

    def dump_ui_xml(self, retries: int = 2) -> str:
        remote = "/sdcard/tpsync_ui.xml"
        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                self.run(["shell", "uiautomator", "dump", remote], timeout=15.0)
                try:
                    raw = self._run_raw(["exec-out", "cat", remote], timeout=10.0)
                    xml = raw.decode("utf-8", errors="replace")
                except Exception:
                    tmp = os.path.join(tempfile.gettempdir(), f"tpsync_{os.getpid()}.xml")
                    self.run(["pull", remote, tmp], timeout=10.0)
                    with open(tmp, "r", encoding="utf-8", errors="replace") as fh:
                        xml = fh.read()
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                idx = xml.find("<?xml")
                if idx >= 0:
                    return xml[idx:]
                idx2 = xml.find("<hierarchy")
                if idx2 >= 0:
                    return xml[idx2:]
                raise RuntimeError("UI XML dump rỗng.")
            except Exception as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(0.55)
        raise last_err or RuntimeError("Không đọc được giao diện LDPlayer.")

    def tap(self, x: int, y: int, jitter: int = 4) -> None:
        tx = max(1, min(self.screen_width - 1, round(x + random.randint(-jitter, jitter))))
        ty = max(1, min(self.screen_height - 1, round(y + random.randint(-jitter, jitter))))
        self.run(["shell", "input", "tap", str(tx), str(ty)], timeout=10.0)

    def long_press(self, x: int, y: int, duration_ms: int = 920) -> None:
        tx = max(1, min(self.screen_width - 1, round(x)))
        ty = max(1, min(self.screen_height - 1, round(y)))
        self.run(
            ["shell", "input", "swipe", str(tx), str(ty), str(tx), str(ty), str(duration_ms)],
            timeout=10.0,
        )

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 480) -> None:
        self.run(
            ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)],
            timeout=10.0,
        )

    def key_back(self) -> None:
        self.run(["shell", "input", "keyevent", "4"], timeout=8.0)

    def scroll_list_down(self, fraction: float = 0.56, settle_s: float = 0.85) -> None:
        x = round(self.screen_width * 0.5) + random.randint(-24, 24)
        start_y = round(self.screen_height * 0.82)
        end_y = max(140, round(start_y - self.screen_height * fraction))
        dur = random.randint(340, 480) if fraction >= 0.68 else random.randint(420, 600)
        self.swipe(x, start_y, x, end_y, dur)
        wait_s = max(0.25, float(settle_s) + random.uniform(-0.08, 0.12))
        time.sleep(wait_s)

    def scroll_list_to_top(self, max_swipes: int = 4) -> str:
        """Cuộn ngược lên đầu danh sách để lộ thanh tìm kiếm & nút Bộ lọc."""
        for _ in range(max_swipes):
            xml = self.dump_ui_xml()
            hdr = find_list_header_elements(xml)
            if hdr.filter_btn and hdr.filter_btn.bounds:
                return xml
            x = round(self.screen_width * 0.5)
            self.swipe(x, round(self.screen_height * 0.30), x, round(self.screen_height * 0.84), 380)
            time.sleep(0.55)
        return self.dump_ui_xml()

    def scroll_to_very_top(
        self,
        *,
        max_swipes: int = 8,
        force_check: bool = False,
    ) -> Tuple[str, int]:
        """
        Cuộn về đầu danh sách thật sự (so sánh chữ ký viewport để không bị đánh lừa bởi thanh header nổi).
        Trả về `(xml_sau_cung, so_lan_cuon)`.
        """
        xml = self.dump_ui_xml()
        hdr = find_list_header_elements(xml)
        cards = extract_list_cards(xml, self.screen_height)
        last_sig = ",".join(c.dedupe_key for c in cards)
        if hdr.filter_btn and hdr.filter_btn.bounds and not force_check:
            return xml, 0

        swiped = 0
        for _ in range(max(1, max_swipes)):
            x = round(self.screen_width * 0.5)
            self.swipe(
                x,
                round(self.screen_height * 0.28),
                x,
                round(self.screen_height * 0.88),
                260,
            )
            swiped += 1
            time.sleep(0.45)
            xml = self.dump_ui_xml()
            cards = extract_list_cards(xml, self.screen_height)
            sig = ",".join(c.dedupe_key for c in cards)
            if sig and sig == last_sig:
                break
            last_sig = sig
        return xml, swiped

    def center_card_in_viewport(self, bounds: Optional[Bounds]) -> bool:
        """Dịch nhẹ danh sách để đưa thẻ sát mép trên/dưới vào giữa màn hình trước khi bấm lại."""
        if not bounds:
            return False
        target_y = round(self.screen_height * 0.42)
        dy = target_y - bounds.cy
        if abs(dy) < 95:
            return False
        x = round(self.screen_width * 0.5)
        start_y = round(self.screen_height * 0.52)
        end_y = max(200, min(self.screen_height - 200, round(start_y + dy * 0.72)))
        if abs(end_y - start_y) < 40:
            return False
        self.swipe(x, start_y, x, end_y, 340)
        time.sleep(0.55)
        return True

    def inspect_viewport_calibration(
        self,
        *,
        tap_x_ratio: float = 0.62,
        tap_y_offset: int = 90,
    ) -> Dict[str, Any]:
        """Đọc nhanh màn hình TP Source hiện tại để hiển thị tọa độ bấm & kiểm tra căn chỉnh."""
        serial, w, h = self.connect()
        self.ensure_target_app()
        xml = self.dump_ui_xml()
        nodes = parse_ui_nodes(xml)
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
        hdr = find_list_header_elements(xml)
        detail = find_detail_screen_elements(xml)
        cards = extract_list_cards(
            xml,
            h,
            tap_x_ratio=tap_x_ratio,
            tap_y_offset=tap_y_offset,
        )
        scroll_rect = (
            f"[{list_scroll.bounds.left},{list_scroll.bounds.top}]"
            f"[{list_scroll.bounds.right},{list_scroll.bounds.bottom}]"
            if (list_scroll and list_scroll.bounds)
            else "Không thấy"
        )
        return {
            "serial": serial,
            "width": w,
            "height": h,
            "is_detail_screen": detail.is_detail_screen,
            "has_filter_btn": bool(hdr.filter_btn and hdr.filter_btn.bounds),
            "filter_btn_pos": (
                (hdr.filter_btn.bounds.cx, hdr.filter_btn.bounds.cy)
                if (hdr.filter_btn and hdr.filter_btn.bounds)
                else None
            ),
            "scroll_bounds": scroll_rect,
            "cards": [
                {
                    "source_code": c.source_code or "?",
                    "title": c.title,
                    "room_name": c.room_name or "-",
                    "posted_at": c.source_posted_at or "-",
                    "bounds": (
                        f"[{c.bounds.left},{c.bounds.top}][{c.bounds.right},{c.bounds.bottom}]"
                        if c.bounds
                        else ""
                    ),
                    "visible_height": c.visible_height,
                    "tappable": c.is_safely_tappable,
                    "tap_x": c.tap_x,
                    "tap_y": c.tap_y,
                }
                for c in cards
            ],
        }

    def _find_ldconsole_path(self) -> Optional[str]:
        """Tìm `ldconsole.exe` nằm cùng thư mục với `adb.exe` của LDPlayer 9."""
        try:
            adb_p = os.path.abspath(self.adb_path)
            if os.path.isfile(adb_p):
                cand = os.path.join(os.path.dirname(adb_p), "ldconsole.exe")
                if os.path.isfile(cand):
                    return cand
        except Exception:
            pass
        return None

    def _resolve_ldplayer_index(self) -> Optional[int]:
        """Suy luận chỉ số giả lập LDPlayer từ serial (emulator-5554 -> 0, emulator-5556 -> 1...)."""
        s = str(self.serial or "").strip()
        m_emu = re.match(r"^emulator-(\d+)$", s)
        if m_emu:
            port = int(m_emu.group(1))
            if port >= 5554 and (port - 5554) % 2 == 0:
                return (port - 5554) // 2
        m_ip = re.match(r"^127\.0\.0\.1:(\d+)$", s)
        if m_ip:
            port = int(m_ip.group(1))
            if port >= 5555 and (port - 5555) % 2 == 0:
                return (port - 5555) // 2
        return None

    def _ldconsole_input_text(self, text: str) -> bool:
        """Bơm text trực tiếp qua `ldconsole.exe action --key call.input` (không phụ thuộc clipboard Windows)."""
        clean = str(text or "").strip()
        if not clean:
            return False
        ldc = self._find_ldconsole_path()
        idx = self._resolve_ldplayer_index()
        if not ldc or idx is None:
            return False
        try:
            proc = subprocess.run(
                [ldc, "action", "--index", str(idx), "--key", "call.input", "--value", clean],
                capture_output=True,
                timeout=8.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            return proc.returncode == 0
        except Exception:
            return False

    @staticmethod
    def _is_search_placeholder(text: str) -> bool:
        t = re.sub(r"[^a-z0-9\s]+", " ", fold_vi(str(text or ""))).strip()
        if not t:
            return True
        return any(
            t.startswith(p)
            for p in ("tim kiem", "nhap tu khoa", "search", "nhap ma", "tim nha", "tim phong")
        )

    def _clear_focused_edit_text(self, *, char_count_hint: int = 24) -> None:
        """
        Xóa sạch ô EditText đang focus (tương thích 100% Android 9 / LDPlayer 9 & Flutter).
        Không dùng `input keycombination` (chỉ tồn tại từ Android 12+).
        """
        del_n = max(18, min(72, int(char_count_hint or 24) + 10))
        self.run(["shell", "input", "keyevent", "123"], timeout=5.0)  # MOVE_END
        self.run(["shell", "input", "keyevent", *(["67"] * del_n)], timeout=7.0)  # DEL
        self.run(["shell", "input", "keyevent", *(["112"] * 8)], timeout=5.0)  # FORWARD_DEL

    def clear_and_type_text(self, text: str, *, prefer_clipboard_paste: bool = True) -> None:
        """Xóa sạch ô EditText đang focus rồi nhập/dán chuỗi mới."""
        self._clear_focused_edit_text()
        clean = str(text or "").strip()
        if clean:
            self.input_unicode_text(
                clean,
                allow_clipboard_paste=True,
                prefer_clipboard_paste=prefer_clipboard_paste,
            )

    def is_soft_keyboard_shown(self) -> bool:
        try:
            out = self.run(["shell", "dumpsys", "input_method"], timeout=6.0)
            return "mInputShown=true" in out
        except Exception:
            return False

    def hide_soft_keyboard_safe(self) -> None:
        if self.is_soft_keyboard_shown():
            self.key_back()
            time.sleep(0.35)

    def input_unicode_text(
        self,
        text: str,
        *,
        allow_clipboard_paste: bool = True,
        prefer_clipboard_paste: bool = True,
        settle_s: float = 0.32,
    ) -> bool:
        """
        Nhập chuỗi vào ô EditText đang focus:
          - Khi `prefer_clipboard_paste=True`: đưa vào clipboard Windows (LDPlayer 9 đồng bộ 2 chiều)
            và gửi `KEYCODE_PASTE` (279).
          - Fallback `input text` khi tắt clipboard hoặc clipboard lỗi.
        """
        clean = str(text or "").strip()
        if not clean:
            return True

        is_simple_ascii = bool(re.match(r"^[A-Za-z0-9._-]+$", clean))
        if allow_clipboard_paste and (prefer_clipboard_paste or not is_simple_ascii):
            try:
                if get_clipboard_text().strip() != clean:
                    set_clipboard_text(clean)
                    if settle_s > 0:
                        time.sleep(settle_s)
                else:
                    time.sleep(min(0.15, max(0.05, settle_s * 0.4)))
                self.run(["shell", "input", "keyevent", "279"], timeout=6.0)  # KEYCODE_PASTE
                time.sleep(0.30)
                return True
            except Exception:
                pass

        if is_simple_ascii:
            self.run(["shell", "input", "text", clean], timeout=8.0)
            return True

        ascii_fallback = re.sub(r"[^A-Za-z0-9._\- ]+", "", fold_vi(clean)).strip()
        if ascii_fallback:
            escaped = ascii_fallback.replace(" ", "%s")
            self.run(["shell", "input", "text", escaped], timeout=8.0)
            return True
        return False

    def _find_popup_action_button(
        self, xml_text: str, target_labels: Tuple[str, ...]
    ) -> Optional[Tuple[int, int]]:
        """Tìm nút thao tác trên thanh popup nổi (VD 'Dán'/'Paste' hoặc 'Chọn tất cả'/'Select all')."""
        nodes = parse_ui_nodes(xml_text)
        wanted = {fold_vi(lbl).strip() for lbl in target_labels if lbl}
        for n in nodes:
            if not n.clickable or not n.bounds:
                continue
            b = n.bounds
            if b.width > 420 or b.height > 180 or b.width < 20 or b.height < 20:
                continue
            txt = fold_vi(n.text).strip()
            desc = fold_vi(n.content_desc).strip()
            if txt in wanted or desc in wanted:
                return (b.cx, b.cy)
        return None

    def _find_paste_popup_button(self, xml_text: str) -> Optional[Tuple[int, int]]:
        """Tìm nút 'Dán' / 'Paste' trong thanh popup khi long-press ô nhập liệu."""
        return self._find_popup_action_button(xml_text, ("dan", "paste"))

    def _verify_search_box_text(
        self,
        expected_query: str,
        *,
        strict_accents: bool = False,
    ) -> Tuple[bool, str, str]:
        """
        Đọc lại text thực tế trong ô tìm kiếm TP Source để xác nhận đã paste đúng chuỗi.
        Trả về `(matched, got_text, latest_xml)`.
        """
        try:
            xml = self.dump_ui_xml()
            hdr = find_list_header_elements(xml)
            raw_got = (hdr.search_box.text if hdr.search_box else "").strip()
            if self._is_search_placeholder(raw_got):
                return False, "", xml

            if strict_accents:
                exp_exact = re.sub(r"\s+", "", str(expected_query or "")).lower()
                got_exact = re.sub(r"\s+", "", raw_got).lower()
                if exp_exact and got_exact == exp_exact:
                    return True, raw_got, xml

            exp_norm = re.sub(r"\s+", "", fold_vi(expected_query))
            got_norm = re.sub(r"\s+", "", fold_vi(raw_got))
            if not exp_norm or not got_norm:
                return False, raw_got, xml
            if strict_accents:
                # Khi yêu cầu giữ dấu tiếng Việt (VD ĐĐ0379), nếu mất dấu coi như chưa đạt ở lượt đầu
                return False, raw_got, xml
            if got_norm == exp_norm:
                return True, raw_got, xml
            if exp_norm in got_norm and len(got_norm) <= len(exp_norm) + 3:
                return True, raw_got, xml
            return False, raw_got, xml
        except Exception:
            return False, "", ""

    def _find_search_clear_button(
        self,
        xml_text: str,
        search_box_bounds: Bounds,
        filter_btn_bounds: Optional[Bounds] = None,
    ) -> Optional[Tuple[int, int]]:
        """
        Tìm nút 'Xoá' (icon X) trong ô tìm kiếm TP Source.
        Thực tế trên LDPlayer 1080x1920:
          - EditText: [144,108][1080,252]
          - Nút 'Xoá': Button content-desc='Xoá', bounds=[792,108][936,252] (144x144!)
          - Nút 'Bộ lọc': Button content-desc='Bộ lọc', bounds=[936,108][1080,252]
        """
        nodes = parse_ui_nodes(xml_text)
        right_limit = (
            filter_btn_bounds.left + 16
            if filter_btn_bounds is not None
            else search_box_bounds.right + 20
        )
        left_limit = max(search_box_bounds.left + search_box_bounds.width // 2, right_limit - 220)

        # Ưu tiên tuyệt đối nút có nhãn rõ ràng 'Xoá' / 'Clear' nằm trên hàng ô tìm kiếm
        for n in nodes:
            if n.package_name != TARGET_PACKAGE or not n.clickable or not n.bounds:
                continue
            desc = fold_vi(n.content_desc).strip()
            if "bo loc" in desc:
                continue
            b = n.bounds
            if (
                any(k in desc for k in ("xoa", "clear", "close", "dong"))
                and b.width <= 180
                and b.height <= 180
                and b.left >= search_box_bounds.left
                and b.right <= right_limit
                and abs(b.cy - search_box_bounds.cy) <= 56
            ):
                return (b.cx, b.cy)

        # Dự phòng theo vị trí (nếu app đổi/bỏ content-desc của nút X)
        for n in nodes:
            if n.package_name != TARGET_PACKAGE or not n.clickable or not n.bounds:
                continue
            desc = fold_vi(n.content_desc).strip()
            if "bo loc" in desc:
                continue
            b = n.bounds
            if b.width > 175 or b.height > 175 or b.width < 18 or b.height < 18:
                continue
            if (
                b.left >= left_limit
                and b.right <= right_limit
                and abs(b.cy - search_box_bounds.cy) <= 56
            ):
                if not desc:
                    return (b.cx, b.cy)
        return None

    def _search_box_focus_xs(
        self, sb_bounds: Bounds, filter_bounds: Optional[Bounds]
    ) -> Tuple[int, int]:
        """Trả về `(tap_focus_x, right_end_x)` an toàn bên trái nút 'Bộ lọc'."""
        usable_right = (
            min(sb_bounds.right, filter_bounds.left - 18)
            if filter_bounds is not None
            else sb_bounds.right - 20
        )
        usable_w = max(80, usable_right - sb_bounds.left)
        tap_x = sb_bounds.left + min(220, max(44, usable_w // 3))
        right_x = max(tap_x, usable_right - 36)
        return tap_x, right_x

    def _clear_search_box_reliably(
        self,
        xml: str,
        hdr: Any,
        *,
        ensure_focused: bool = True,
    ) -> Tuple[str, Any]:
        """
        Đảm bảo ô tìm kiếm TP Source SẠCH 100% trước khi dán/nhập (xử lý cả khi vừa paste nhầm tin dài).
        """
        sb = hdr.search_box
        if not (sb and sb.bounds):
            return xml, hdr
        fb = hdr.filter_btn.bounds if (hdr.filter_btn and hdr.filter_btn.bounds) else None
        tap_x, right_x = self._search_box_focus_xs(sb.bounds, fb)

        cur_txt = (sb.text or "").strip()
        if self._is_search_placeholder(cur_txt):
            if ensure_focused:
                self.tap(tap_x, sb.bounds.cy, jitter=2)
                time.sleep(0.28)
            return xml, hdr

        # 1. Ưu tiên bấm nút X xóa nhanh nếu đang hiện
        clr = self._find_search_clear_button(xml, sb.bounds, fb)
        if clr:
            self.tap(clr[0], clr[1], jitter=2)
            time.sleep(0.32)
            xml = self.dump_ui_xml()
            hdr = find_list_header_elements(xml)
            if hdr.search_box and self._is_search_placeholder(hdr.search_box.text):
                if ensure_focused:
                    self.tap(tap_x, sb.bounds.cy, jitter=2)
                    time.sleep(0.25)
                return xml, hdr

        # 2. Tap sát mép PHẢI vùng nhập để đưa con trỏ về cuối chuỗi rồi xóa bằng DEL + FORWARD_DEL
        self.tap(right_x, sb.bounds.cy, jitter=2)
        time.sleep(0.30)
        rem_txt = (hdr.search_box.text if hdr.search_box else cur_txt).strip()
        self._clear_focused_edit_text(char_count_hint=len(rem_txt))
        time.sleep(0.18)

        # 3. Nếu trước đó lỡ dính chuỗi dài (>35 ký tự), kiểm tra lại và dùng Long-press -> Chọn tất cả -> DEL
        if len(rem_txt) > 35:
            xml = self.dump_ui_xml()
            hdr = find_list_header_elements(xml)
            still = (hdr.search_box.text if hdr.search_box else "").strip()
            if not self._is_search_placeholder(still):
                self.long_press(tap_x, sb.bounds.cy, duration_ms=700)
                time.sleep(0.40)
                pop_xml = self.dump_ui_xml()
                sel_all = self._find_popup_action_button(
                    pop_xml, ("chon tat ca", "select all")
                )
                if sel_all:
                    self.tap(sel_all[0], sel_all[1], jitter=2)
                    time.sleep(0.20)
                    self.run(["shell", "input", "keyevent", "67"], timeout=5.0)
                    time.sleep(0.18)
                else:
                    self._clear_focused_edit_text(char_count_hint=len(still))
        return xml, hdr

    def clear_tp_source_native_filters(
        self,
        *,
        source_tab: str = "chdv",
        log_fn=None,
    ) -> bool:
        """Gỡ toàn bộ bộ lọc quận/loại phòng/giá trên app TP Source để tìm kiếm không bị ẩn kết quả."""
        return self.apply_tp_source_native_filter(
            source_tab=source_tab,
            districts=[],
            room_labels=[],
            price_from=None,
            price_to=None,
            log_fn=log_fn,
        )

    def clear_search_query(self) -> None:
        """Xóa từ khóa đang gõ trong ô tìm kiếm TP Source để trả danh sách về bình thường."""
        try:
            xml = self.scroll_list_to_top(max_swipes=3)
            hdr = find_list_header_elements(xml)
            if not (hdr.search_box and hdr.search_box.bounds):
                return
            self._clear_search_box_reliably(xml, hdr, ensure_focused=False)
            self.run(["shell", "input", "keyevent", "66"], timeout=5.0)
            time.sleep(0.45)
            self.hide_soft_keyboard_safe()
        except Exception:
            pass

    def _type_ascii_into_search_verified(
        self,
        ascii_q: str,
        sb_bounds: Bounds,
        fb_bounds: Optional[Bounds],
        *,
        max_attempts: int = 2,
    ) -> Tuple[bool, str, str]:
        """
        Gõ từ khóa ASCII (không dấu, `%s` cho khoảng trắng) trực tiếp qua `adb shell input text`
        và đọc lại `EditText.text` để CHẮC CHẮN ô tìm kiếm đã hiển thị đúng từ khóa trước khi nhấn Enter.
        """
        tap_x, _right_x = self._search_box_focus_xs(sb_bounds, fb_bounds)
        escaped = ascii_q.replace(" ", "%s")
        got_text = ""
        cur_xml = ""

        for attempt in range(max(1, max_attempts)):
            if attempt > 0:
                cur_hdr = find_list_header_elements(cur_xml) if cur_xml else None
                if cur_hdr and cur_hdr.search_box:
                    self._clear_search_box_reliably(cur_xml, cur_hdr, ensure_focused=True)
                else:
                    self.tap(tap_x, sb_bounds.cy, jitter=2)
                    time.sleep(0.32)
            self.run(["shell", "input", "text", escaped], timeout=8.0)
            time.sleep(0.24)
            ok, got_text, cur_xml = self._verify_search_box_text(ascii_q, strict_accents=False)
            if ok:
                return True, got_text, cur_xml
        return False, got_text, cur_xml

    def search_in_tp_source(
        self,
        query: str,
        *,
        source_tab: str = "chdv",
        wait_results_s: float = 1.35,
        prefer_clipboard_paste: bool = True,
        log_fn=None,
    ) -> Tuple[str, List[Any]]:
        """
        Tìm kiếm tối ưu cho LDPlayer 9 (Android 9) + Flutter TP Source:
          - Tìm & bấm chính xác nút 'Xoá' (144x144) bên trái 'Bộ lọc' để xóa sạch từ khóa cũ.
          - Tự dò 1 lần mỗi phiên xem Flutter EditText có nhận KEYCODE_PASTE (279) không:
            nếu nhận thì dùng Copy->Paste; nếu LDPlayer/Flutter bỏ qua KEYCODE_PASTE thì tự
            chuyển thẳng sang nhập ADB xác minh siêu tốc (`adb shell input text` không dấu —
            đã kiểm chứng TP Source tìm chuẩn 100% cả ĐĐ/BĐ lẫn mã nhân sự như 'Tiến Anh - 49',
            'Trần Dũng - 01', nhanh hơn gấp 10 lần và luôn đọc lại `EditText.text` trước khi Enter).
        """
        clean_q = str(query or "").strip()
        if not clean_q:
            raise ValueError("Từ khóa tìm kiếm rỗng.")

        has_non_ascii = not bool(re.match(r"^[A-Za-z0-9._-]+$", clean_q))
        try_paste_this_time = bool(prefer_clipboard_paste and self._clipboard_paste_supported is not False)

        # Đẩy trước vào clipboard Windows nếu phiên này vẫn cho phép thử Copy->Paste
        if try_paste_this_time:
            set_clipboard_text(clean_q)

        self.ensure_target_app()
        xml = self.scroll_list_to_top(max_swipes=4)
        hdr = find_list_header_elements(xml)

        tab_key = fold_vi(source_tab).strip()
        if tab_key and tab_key != "keep" and tab_key in hdr.tab_buttons:
            t_btn = hdr.tab_buttons[tab_key]
            if not t_btn.selected and t_btn.bounds:
                if log_fn:
                    log_fn("info", f"Chuyển sang tab '{t_btn.content_desc}' trên TP Source...")
                self.tap(t_btn.bounds.cx, t_btn.bounds.cy, jitter=3)
                time.sleep(0.75)
                xml = self.dump_ui_xml()
                hdr = find_list_header_elements(xml)

        if not (hdr.search_box and hdr.search_box.bounds):
            raise RuntimeError(
                "Không tìm thấy ô tìm kiếm (EditText) trên đầu màn hình TP Source. "
                "Hãy đảm bảo LDPlayer đang ở màn hình danh sách chính."
            )

        sb = hdr.search_box
        fb = hdr.filter_btn.bounds if (hdr.filter_btn and hdr.filter_btn.bounds) else None

        # Xóa sạch ô tìm kiếm (bấm nút 'Xoá' nếu có) & tap focus chắc chắn
        xml, hdr = self._clear_search_box_reliably(xml, hdr, ensure_focused=True)
        if hdr.search_box and hdr.search_box.bounds:
            sb = hdr.search_box
        if hdr.filter_btn and hdr.filter_btn.bounds:
            fb = hdr.filter_btn.bounds

        ok = False
        got_text = ""
        cur_xml = xml

        if try_paste_this_time:
            if get_clipboard_text().strip() != clean_q:
                force_refresh_clipboard(clean_q, settle_s=0.32)
            self.run(["shell", "input", "keyevent", "279"], timeout=6.0)
            time.sleep(0.30)
            ok, got_text, cur_xml = self._verify_search_box_text(
                clean_q, strict_accents=has_non_ascii
            )
            if ok:
                self._clipboard_paste_supported = True
            else:
                # LDPlayer 9 + Flutter TP Source bỏ qua KEYCODE_PASTE -> ghi nhớ cho cả phiên để không tốn 18s/mã nữa
                self._clipboard_paste_supported = False
                if log_fn:
                    log_fn(
                        "info",
                        "LDPlayer/TP Source không nhận KEYCODE_PASTE -> tự chuyển sang chế độ nhập ADB xác minh siêu tốc.",
                    )
                cur_hdr = find_list_header_elements(cur_xml) if cur_xml else hdr
                xml, hdr = self._clear_search_box_reliably(cur_xml or xml, cur_hdr, ensure_focused=True)

        if not ok:
            ascii_q = re.sub(r"[^A-Za-z0-9._\- ]+", "", fold_vi(clean_q)).strip()
            if ascii_q:
                ok, got_text, cur_xml = self._type_ascii_into_search_verified(
                    ascii_q,
                    sb.bounds,
                    fb,
                    max_attempts=2,
                )
                if not ok and log_fn:
                    log_fn(
                        "warn",
                        f"Ô tìm kiếm chưa khớp sau khi nhập '{ascii_q}' (đọc được: '{got_text[:40]}').",
                    )

        # Nhấn Enter để chạy tìm kiếm
        self.run(["shell", "input", "keyevent", "66"], timeout=6.0)  # KEYCODE_ENTER
        time.sleep(max(0.85, float(wait_results_s)))
        self.hide_soft_keyboard_safe()

        res_xml = self.dump_ui_xml()
        cards = extract_list_cards(res_xml, self.screen_height)
        return res_xml, cards

    def apply_tp_source_native_filter(
        self,
        *,
        source_tab: str = "chdv",  # chdv | 8s | yeu thich | keep
        districts: Optional[List[str]] = None,
        room_labels: Optional[List[str]] = None,
        price_from: Optional[float] = None,
        price_to: Optional[float] = None,
        log_fn=None,
    ) -> bool:
        """
        Tự động thao tác đúng giao diện thật của app TP Source:
          1. Chọn tab nguồn (CHDV / 8s / Yêu thích) nếu được yêu cầu.
          2. Bấm nút 'Bộ lọc' ở góc trên bên phải.
          3. Bật/tắt đúng các quận & loại phòng (đọc thuộc tính `selected="true"`),
             điền khoảng giá (nếu có), rồi bấm 'Áp dụng'.
        Trả về True nếu áp dụng thành công, False nếu không tìm thấy nút Bộ lọc.
        """
        def _log(msg: str) -> None:
            if log_fn:
                log_fn("info", msg)

        xml = self.scroll_list_to_top(max_swipes=5)
        hdr = find_list_header_elements(xml)

        # 1. Chọn tab nguồn nếu cần
        tab_key = fold_vi(source_tab).strip()
        if tab_key and tab_key != "keep" and tab_key in hdr.tab_buttons:
            t_btn = hdr.tab_buttons[tab_key]
            if not t_btn.selected and t_btn.bounds:
                _log(f"Chuyển tab nguồn trên app sang '{t_btn.content_desc}'...")
                self.tap(t_btn.bounds.cx, t_btn.bounds.cy, jitter=3)
                time.sleep(0.8)
                xml = self.dump_ui_xml()
                hdr = find_list_header_elements(xml)

        if not (hdr.filter_btn and hdr.filter_btn.bounds):
            return False

        # 2. Mở popup Bộ lọc
        _log("Mở Bộ lọc trên app TP Source...")
        self.tap(hdr.filter_btn.bounds.cx, hdr.filter_btn.bounds.cy, jitter=3)
        time.sleep(0.7)

        sheet_xml = self.dump_ui_xml()
        sheet = find_filter_sheet_elements(sheet_xml)
        if not sheet.is_open:
            return False

        # Đưa popup Bộ lọc lên trên cùng để thấy toàn bộ 12 quận
        if not ("Ba Đình" in sheet.district_buttons and sheet.district_buttons["Ba Đình"].bounds and sheet.district_buttons["Ba Đình"].bounds.top >= 900):
            self.swipe(540, 500, 540, 1550, 420)
            time.sleep(0.55)
            sheet_xml = self.dump_ui_xml()
            sheet = find_filter_sheet_elements(sheet_xml)

        # App TP Source chỉ cho chọn tối đa 10 quận; nếu chọn 0 hoặc > 10 -> bỏ tick hết để lấy tất cả
        target_districts: set[str] = set()
        if districts:
            valid_d = [d for d in districts if d in TP_SOURCE_FILTER_DISTRICTS]
            if 1 <= len(valid_d) <= 10:
                target_districts = set(valid_d)

        # Đồng bộ từng quận (tắt cái thừa trước để không chạm trần 10 của app!)
        for pass_order in ("deselect", "select"):
            for d_name in [*TP_SOURCE_FILTER_DISTRICTS, "Không xác định"]:
                btn = sheet.district_buttons.get(d_name)
                if not btn or not btn.bounds:
                    continue
                # Chỉ tap nếu nút nằm lọt hoàn toàn trên màn hình
                if btn.bounds.top < 280 or btn.bounds.bottom > self.screen_height - 140:
                    continue
                want = d_name in target_districts
                if pass_order == "deselect" and btn.selected and not want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)
                elif pass_order == "select" and not btn.selected and want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)

        # Cuộn xuống phần Loại phòng + Giá + nút Áp dụng
        self.swipe(540, 1550, 540, 420, 460)
        time.sleep(0.6)
        sheet_xml = self.dump_ui_xml()
        sheet = find_filter_sheet_elements(sheet_xml)

        # Kiểm tra nốt các quận phần dưới (Thanh Xuân, Nam Từ Liêm, Bắc Từ Liêm, Hà Đông, Không xác định)
        for pass_order in ("deselect", "select"):
            for d_name in ("Thanh Xuân", "Nam Từ Liêm", "Bắc Từ Liêm", "Hà Đông", "Không xác định"):
                btn = sheet.district_buttons.get(d_name)
                if not btn or not btn.bounds:
                    continue
                if btn.bounds.top < 280 or btn.bounds.bottom > self.screen_height - 220:
                    continue
                want = d_name in target_districts
                if pass_order == "deselect" and btn.selected and not want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)
                elif pass_order == "select" and not btn.selected and want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)

        # Đồng bộ Loại phòng nếu có cấu hình
        target_rooms = set(room_labels or []) & {lbl for lbl, _ in TP_SOURCE_ROOM_FILTERS}
        for pass_order in ("deselect", "select"):
            for r_lbl, _ in TP_SOURCE_ROOM_FILTERS:
                btn = sheet.room_buttons.get(r_lbl)
                if not btn or not btn.bounds:
                    continue
                want = r_lbl in target_rooms
                if pass_order == "deselect" and btn.selected and not want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)
                elif pass_order == "select" and not btn.selected and want:
                    self.tap(btn.bounds.cx, btn.bounds.cy, jitter=2)
                    time.sleep(0.25)

        # Điền khoảng giá nếu user có nhập (chỉ tap khi giá khác None hoặc ô hiện đang có text)
        if price_from is not None or (sheet.price_from_box and sheet.price_from_box.text.strip()):
            if sheet.price_from_box and sheet.price_from_box.bounds:
                self.tap(sheet.price_from_box.bounds.cx, sheet.price_from_box.bounds.cy, jitter=2)
                time.sleep(0.3)
                val_str = "" if price_from is None else (str(int(price_from)) if float(price_from).is_integer() else str(price_from))
                self.clear_and_type_text(val_str)
                self.key_back()  # Ẩn bàn phím nếu mở
                time.sleep(0.3)

        if price_to is not None or (sheet.price_to_box and sheet.price_to_box.text.strip()):
            sheet_xml = self.dump_ui_xml()
            sheet = find_filter_sheet_elements(sheet_xml)
            if sheet.price_to_box and sheet.price_to_box.bounds:
                self.tap(sheet.price_to_box.bounds.cx, sheet.price_to_box.bounds.cy, jitter=2)
                time.sleep(0.3)
                val_str = "" if price_to is None else (str(int(price_to)) if float(price_to).is_integer() else str(price_to))
                self.clear_and_type_text(val_str)
                self.key_back()
                time.sleep(0.3)

        # Bấm Áp dụng
        sheet_xml = self.dump_ui_xml()
        sheet = find_filter_sheet_elements(sheet_xml)
        if sheet.apply_btn and sheet.apply_btn.bounds:
            _log(
                "Bấm 'Áp dụng' bộ lọc trên TP Source"
                + (f" (Quận: {', '.join(sorted(target_districts))})" if target_districts else " (Tất cả quận)")
                + (f" (Loại: {', '.join(sorted(target_rooms))})" if target_rooms else "")
                + "..."
            )
            self.tap(sheet.apply_btn.bounds.cx, sheet.apply_btn.bounds.cy, jitter=3)
            time.sleep(1.4)
            return True

        # Fallback đóng nếu mất nút Áp dụng
        if sheet.cancel_btn and sheet.cancel_btn.bounds:
            self.tap(sheet.cancel_btn.bounds.cx, sheet.cancel_btn.bounds.cy, jitter=2)
        return False

    def return_to_list_screen(self, max_attempts: int = 4) -> bool:
        for _ in range(max_attempts):
            xml = self.dump_ui_xml()
            if extract_list_cards(xml, self.screen_height):
                return True
            el = find_detail_screen_elements(xml)
            if el.scrim_node and el.scrim_node.bounds:
                self.tap(el.scrim_node.bounds.cx, el.scrim_node.bounds.cy, jitter=2)
                time.sleep(0.35)
                continue
            if el.back_btn and el.back_btn.bounds:
                self.tap(el.back_btn.bounds.cx, el.back_btn.bounds.cy, jitter=3)
            else:
                self.key_back()
            time.sleep(random.uniform(0.65, 0.95))
        return bool(extract_list_cards(self.dump_ui_xml(), self.screen_height))

    def copy_detail_raw_text(
        self,
        detail_xml: str,
        *,
        expected_source_code: str = "",
        expected_room_name: str = "",
        last_known_clip: str = "",
    ) -> str:
        """
        Nhấn giữ điểm trống -> bấm 'Copy toàn bộ thông tin' -> đọc clipboard UTF-8 tức thời.
        Tối ưu chống lỗi LDPlayer 9:
          - Ghi sentinel TRƯỚC khi long-press để tránh xung đột đồng bộ 2 chiều ngay lúc bấm Copy.
          - Đóng scrim còn sót trước mỗi lượt thử lại.
          - Tự phát hiện tap hụt khi bottom sheet đang animation và bấm lại nút Copy thêm 1 lần.
          - Nếu 2 điểm đầu không mở được sheet, cuộn nhẹ thân chi tiết rồi lấy điểm mới thử tiếp.
        """
        el = find_detail_screen_elements(detail_xml)
        eff_room = expected_room_name or el.first_room_text
        current_clip = get_clipboard_text().strip()
        prev_valid = current_clip if (current_clip and not is_sentinel(current_clip)) else last_known_clip

        last_reason = "Không hiện nút 'Copy toàn bộ thông tin'"
        points = list(el.safe_long_press_points[:4])
        nudged_scroll = False

        idx = 0
        while idx < len(points):
            px, py = points[idx]
            idx += 1

            # Đặt sentinel SỚM trước long_press để tránh race PC->Android khi bấm Copy
            sentinel = f"{_SENTINEL_PREFIX}{int(time.time() * 1000)}_{random.randint(1000, 9999)}__"
            set_clipboard_text(sentinel)

            self.long_press(px, py, duration_ms=920)
            time.sleep(0.72)

            sheet_xml = self.dump_ui_xml()
            sheet_el = find_detail_screen_elements(sheet_xml)
            if not (sheet_el.copy_btn and sheet_el.copy_btn.bounds):
                if sheet_el.scrim_node and sheet_el.scrim_node.bounds:
                    self.tap(sheet_el.scrim_node.bounds.cx, sheet_el.scrim_node.bounds.cy, jitter=2)
                    time.sleep(0.35)
                if idx >= 2 and not nudged_scroll:
                    nudged_scroll = True
                    # Cuộn nhẹ nội dung chi tiết 180px để lộ vùng trống long-press sạch hơn
                    self.swipe(
                        round(self.screen_width * 0.5),
                        round(self.screen_height * 0.72),
                        round(self.screen_width * 0.5),
                        round(self.screen_height * 0.58),
                        300,
                    )
                    time.sleep(0.45)
                    fresh_el = find_detail_screen_elements(self.dump_ui_xml())
                    for np_xy in fresh_el.safe_long_press_points[:2]:
                        if np_xy not in points:
                            points.append(np_xy)
                continue

            self.tap(sheet_el.copy_btn.bounds.cx, sheet_el.copy_btn.bounds.cy, jitter=2)

            def _poll_clip(wait_s: float) -> str:
                end_t = time.time() + wait_s
                while time.time() < end_t:
                    time.sleep(0.08)
                    c = get_clipboard_text().strip()
                    if c and c != sentinel and not is_sentinel(c):
                        return c
                return ""

            got_new = _poll_clip(3.0)

            # Nếu clipboard chưa đổi, kiểm tra xem nút Copy vẫn đang hiện (do tap dính lúc animation) -> bấm lại 1 lần
            if not got_new:
                re_xml = self.dump_ui_xml()
                re_el = find_detail_screen_elements(re_xml)
                if re_el.copy_btn and re_el.copy_btn.bounds:
                    self.tap(re_el.copy_btn.bounds.cx, re_el.copy_btn.bounds.cy, jitter=2)
                    got_new = _poll_clip(2.6)
                elif re_el.scrim_node and re_el.scrim_node.bounds:
                    self.tap(re_el.scrim_node.bounds.cx, re_el.scrim_node.bounds.cy, jitter=2)
                    time.sleep(0.30)

            if got_new:
                if expected_source_code or eff_room:
                    ok, reason = _check_clip_matches_card(got_new, expected_source_code, eff_room)
                    if ok:
                        return got_new
                    last_reason = reason
                    time.sleep(0.35)
                    continue
                return got_new

            # LDPlayer đôi khi không phát sự kiện đổi nếu Android đã copy sẵn đúng nội dung căn này
            if prev_valid and (expected_source_code or eff_room):
                ok, reason = _check_clip_matches_card(prev_valid, expected_source_code, eff_room)
                if ok:
                    return prev_valid
                last_reason = f"Clipboard không đổi ({reason})"
            else:
                last_reason = "Clipboard Windows không nhận được dữ liệu sau khi bấm Copy"

        raise RuntimeError(f"Copy thông tin thất bại: {last_reason}")
