from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from PIL import Image, ImageOps

_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


@dataclass
class ImageFingerprint:
    orig_name: str
    canonical_name: str
    sha256: str
    dhash: str
    file_size: int


def extract_canonical_media_name(name_or_path: str) -> str:
    """
    Chuẩn hóa tên file ảnh tải từ TP Source để nhận diện ảnh tái sử dụng:
      - VD: 'storage_2b854b25-3546-4795-9583-53f6272898b1 (1).png.png'
        -> '2b854b25-3546-4795-9583-53f6272898b1' (UUID gốc Firebase Storage).
      - Nếu không có UUID: bỏ đuôi trùng (.png.png) & hậu tố Android '(1)'/'(2)'.
    """
    base = os.path.basename(str(name_or_path or "")).strip()
    if not base:
        return ""
    m = _UUID_RE.search(base)
    if m:
        return m.group(0).lower()
    stem = base.lower()
    while True:
        new_stem = re.sub(r"\.(?:png|jpe?g|webp|heic|heif|avif|bmp|gif)$", "", stem)
        if new_stem == stem:
            break
        stem = new_stem
    stem = re.sub(r"\s*\(\d+\)$", "", stem).strip()
    return stem


def compute_image_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Tính 64-bit difference hash (dHash) bằng Pillow (~1ms/ảnh) để nhận diện ảnh giống thị giác."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
    pixels = gray.tobytes()
    bits = 0
    row_w = hash_size + 1
    for r in range(hash_size):
        row_off = r * row_w
        for c in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_off + c] > pixels[row_off + c + 1] else 0)
    return f"{bits:016x}"


def hamming_distance_hex(h1: str, h2: str) -> int:
    if not h1 or not h2 or len(h1) != len(h2):
        return 64
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except ValueError:
        return 64


def compute_file_fingerprint(file_path: Path) -> Optional[ImageFingerprint]:
    try:
        raw = file_path.read_bytes()
        if not raw:
            return None
        sha = hashlib.sha256(raw).hexdigest()
        dhash = ""
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                dhash = compute_image_dhash(img)
        except Exception:
            dhash = ""
        return ImageFingerprint(
            orig_name=file_path.name,
            canonical_name=extract_canonical_media_name(file_path.name),
            sha256=sha,
            dhash=dhash,
            file_size=len(raw),
        )
    except OSError:
        return None


def compute_staged_fingerprints(image_files: List[Path]) -> List[ImageFingerprint]:
    if len(image_files) >= 3:
        with ThreadPoolExecutor(max_workers=min(4, len(image_files))) as pool:
            raw_fps = list(pool.map(compute_file_fingerprint, image_files))
    else:
        raw_fps = [compute_file_fingerprint(p) for p in image_files]

    out: List[ImageFingerprint] = []
    seen_sha: Set[str] = set()
    for fp in raw_fps:
        if not fp or fp.sha256 in seen_sha:
            continue
        seen_sha.add(fp.sha256)
        out.append(fp)
    return out


def backfill_local_media_fingerprints(media_dir: str, db: Any) -> Tuple[int, int]:
    """
    Quét toàn bộ ảnh đã lưu trước đó trong `_synced/<batch>/<dedupe_key>/`
    và nạp vào bảng `media_fingerprints` của SQLite (chỉ nạp những căn chưa có vân tay).
    Trả về `(so_can_moi, so_anh_moi)`.
    """
    root = Path(media_dir) / "_synced"
    if not root.is_dir():
        return 0, 0
    existing_keys: Set[str] = db.get_fingerprinted_dedupe_keys()
    apt_count = 0
    img_count = 0
    for batch_dir in sorted(root.iterdir()):
        if not batch_dir.is_dir():
            continue
        for item_dir in sorted(batch_dir.iterdir()):
            if not item_dir.is_dir():
                continue
            dkey = item_dir.name
            if not dkey.startswith("tp_") or dkey in existing_keys:
                continue
            imgs = [
                f
                for f in sorted(item_dir.iterdir())
                if f.is_file() and classify_file(f.name) == "image"
            ]
            if not imgs:
                continue
            fps = compute_staged_fingerprints(imgs)
            if not fps:
                continue
            row = db.get_scanned(dkey) or {}
            db.save_media_fingerprints(
                dedupe_key=dkey,
                draft_id=str(row.get("draft_id") or dkey),
                source_code=str(row.get("source_code") or ""),
                room_name=str(row.get("room_name") or ""),
                title=str(row.get("title") or ""),
                fingerprints=[
                    {
                        "orig_name": fp.orig_name,
                        "canonical_name": fp.canonical_name,
                        "sha256": fp.sha256,
                        "dhash": fp.dhash,
                        "file_size": fp.file_size,
                    }
                    for fp in fps
                ],
            )
            existing_keys.add(dkey)
            apt_count += 1
            img_count += len(fps)
    return apt_count, img_count

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".bmp", ".gif"
}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".3gp", ".avi", ".m4v"}
TEMP_SUFFIXES = (".tmp", ".part", ".crdownload", ".download", ".pending")


def _is_ignored(name: str) -> bool:
    if not name or name.startswith(".") or name.startswith("_"):
        return True
    low = name.lower()
    return low.endswith(TEMP_SUFFIXES)


def classify_file(name: str) -> str:
    ext = Path(name.lower()).suffix
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return "other"


def snapshot_media_dir(media_dir: str) -> Dict[str, Tuple[int, float]]:
    """Trả về map {filename: (size, mtime)} của các file hiện có trong thư mục gốc."""
    root = Path(media_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"Không tìm thấy thư mục ảnh: {media_dir}")
    snap: Dict[str, Tuple[int, float]] = {}
    for entry in os.scandir(root):
        if entry.is_file() and not _is_ignored(entry.name):
            try:
                st = entry.stat()
                snap[entry.name] = (st.st_size, st.st_mtime)
            except OSError:
                pass
    return snap


def wait_dir_quiet(
    media_dir: str,
    quiet_s: float = 1.2,
    max_wait_s: float = 6.0,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, Tuple[int, float]]:
    """Đảm bảo không còn file nào đang ghi dở trước khi mở căn hộ kế tiếp."""
    start = time.time()
    prev = snapshot_media_dir(media_dir)
    stable_since = start
    while time.time() - start < max_wait_s:
        if stop_event and stop_event.is_set():
            break
        time.sleep(0.35)
        curr = snapshot_media_dir(media_dir)
        if curr == prev:
            if time.time() - stable_since >= quiet_s:
                return curr
        else:
            prev = curr
            stable_since = time.time()
    return prev


def _verify_image_readable(file_path: Path) -> bool:
    try:
        with Image.open(file_path) as img:
            img.verify()
        return True
    except Exception:
        return False


def _move_file_safe(src: Path, dest_dir: Path) -> Optional[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():
        dest = dest_dir / f"{int(time.time() * 1000)}_{src.name}"
    for _ in range(4):
        try:
            shutil.move(str(src), str(dest))
            return dest
        except Exception:
            time.sleep(0.2)
    try:
        shutil.copy2(str(src), str(dest))
        src.unlink(missing_ok=True)
        return dest
    except Exception:
        return None


@dataclass
class StagedMedia:
    staging_dir: Path
    all_files: List[Path]
    image_files: List[Path]
    video_files: List[Path]
    reached_expected: bool


def wait_and_stage_media(
    media_dir: str,
    before_snap: Dict[str, Tuple[int, float]],
    draft_id: str,
    *,
    expected_count: int = 0,
    timeout_s: float = 40.0,
    settle_s: float = 5.5,
    no_file_timeout_s: float = 14.0,
    poll_s: float = 0.4,
    stop_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int, int, str], None]] = None,
) -> StagedMedia:
    """
    Chờ TOÀN BỘ file media mới tải về `media_dir` ổn định (size đứng yên >= 3 vòng
    và Pillow verify mở được ảnh), sau đó CÔ LẬP ngay sang `_staging/<draft_id>/`
    để tuyệt đối không bao giờ lẫn ảnh giữa các căn hộ.
    """
    root = Path(media_dir)
    before_names: Set[str] = set(before_snap.keys())
    start = time.time()
    last_activity = start

    # filename -> dict
    trackers: Dict[str, Dict] = {}
    last_reported = (-1, -1)

    while time.time() - start < timeout_s:
        if stop_event and stop_event.is_set():
            break

        saw_change = False
        for entry in os.scandir(root):
            if not entry.is_file() or _is_ignored(entry.name):
                continue
            if entry.name in before_names:
                continue
            kind = classify_file(entry.name)
            if kind == "other":
                continue
            try:
                st = entry.stat()
            except OSError:
                continue

            prev = trackers.get(entry.name)
            if prev is None:
                trackers[entry.name] = {
                    "name": entry.name,
                    "path": Path(entry.path),
                    "kind": kind,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "stable_hits": 1 if st.st_size > 0 else 0,
                    "verified": False,
                    "first_seen": time.time(),
                }
                saw_change = True
            elif st.st_size != prev["size"] or st.st_size == 0:
                prev["size"] = st.st_size
                prev["mtime"] = st.st_mtime
                prev["stable_hits"] = 0
                prev["verified"] = False
                saw_change = True
            else:
                prev["stable_hits"] += 1
                if prev["stable_hits"] >= 3 and not prev["verified"]:
                    if kind == "image":
                        if _verify_image_readable(prev["path"]):
                            prev["verified"] = True
                        else:
                            # File vẫn đang flush buffer từ LDPlayer
                            prev["stable_hits"] = 1
                            saw_change = True
                    else:
                        prev["verified"] = True

        if saw_change:
            last_activity = time.time()

        items = list(trackers.values())
        img_cnt = sum(1 for it in items if it["kind"] == "image")
        vid_cnt = sum(1 for it in items if it["kind"] == "video")
        ready_cnt = sum(1 for it in items if it["verified"] and it["size"] > 0)

        if on_progress and (img_cnt, vid_cnt) != last_reported:
            last_reported = (img_cnt, vid_cnt)
            on_progress(
                img_cnt,
                vid_cnt,
                expected_count,
                f"Đang nhận ảnh: {img_cnt} ảnh"
                + (f", {vid_cnt} video" if vid_cnt else "")
                + (f" / {expected_count}" if expected_count else ""),
            )

        all_ready = bool(items) and ready_cnt == len(items)
        if expected_count > 0 and len(items) >= expected_count and all_ready:
            # Đợi thêm 0.6s đề phòng LDPlayer đang flush file phụ cuối cùng
            time.sleep(0.6)
            break

        idle = time.time() - last_activity
        if items and all_ready and idle >= settle_s:
            break
        if not items and (time.time() - start) >= no_file_timeout_s:
            break

        time.sleep(poll_s)

    # Quét chốt 1 lượt cuối rồi cô lập toàn bộ vào _staging/<draft_id>/
    staging_dir = root / "_staging" / draft_id
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    sorted_items = sorted(
        [it for it in trackers.values() if it["size"] > 0 and it["path"].is_file()],
        key=lambda it: (it["mtime"], it["first_seen"], it["name"]),
    )

    staged_all: List[Path] = []
    staged_imgs: List[Path] = []
    staged_vids: List[Path] = []

    for it in sorted_items:
        moved = _move_file_safe(it["path"], staging_dir)
        if moved:
            staged_all.append(moved)
            if it["kind"] == "image":
                staged_imgs.append(moved)
            elif it["kind"] == "video":
                staged_vids.append(moved)

    reached = expected_count <= 0 or len(staged_all) >= expected_count
    return StagedMedia(
        staging_dir=staging_dir,
        all_files=staged_all,
        image_files=staged_imgs,
        video_files=staged_vids,
        reached_expected=reached,
    )


def drain_late_files(
    media_dir: str,
    baseline_names: Set[str],
    quarantine_dir: Path,
    wait_s: float = 1.4,
) -> int:
    """Chờ ngắn sau khi quay về danh sách; nếu có ảnh tải trễ rơi ra thì gom riêng để không lẫn sang căn sau."""
    if wait_s > 0:
        time.sleep(wait_s)
    root = Path(media_dir)
    moved_count = 0
    for entry in os.scandir(root):
        if not entry.is_file() or _is_ignored(entry.name):
            continue
        if entry.name in baseline_names:
            continue
        if classify_file(entry.name) == "other":
            continue
        if _move_file_safe(Path(entry.path), quarantine_dir):
            moved_count += 1
    return moved_count


@dataclass
class OptimizedImage:
    source_path: Path
    data: bytes
    content_type: str
    ext: str
    width: int
    height: int


def _optimize_one_image(
    p: Path,
    max_width: int,
    jpeg_quality: int,
    image_format: str,
    webp_quality: int,
) -> Optional[OptimizedImage]:
    try:
        with Image.open(p) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                rgba = img.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[3])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")

            w, h = img.size
            if w > max_width or h > max_width:
                img.thumbnail((max_width, max_width), Image.Resampling.LANCZOS)
                w, h = img.size

            buf = io.BytesIO()
            use_webp = str(image_format or "webp").lower() == "webp"
            out_ct = "image/webp"
            out_ext = "webp"
            if use_webp:
                try:
                    img.save(
                        buf,
                        format="WEBP",
                        quality=webp_quality,
                        method=4,
                    )
                except Exception:
                    use_webp = False
                    buf = io.BytesIO()
            if not use_webp:
                out_ct = "image/jpeg"
                out_ext = "jpg"
                img.save(
                    buf,
                    format="JPEG",
                    quality=jpeg_quality,
                    optimize=True,
                    progressive=True,
                )
            out_bytes = buf.getvalue()
            if not out_bytes or len(out_bytes) > 14_500_000:
                return None
            return OptimizedImage(
                source_path=p,
                data=out_bytes,
                content_type=out_ct,
                ext=out_ext,
                width=w,
                height=h,
            )
    except Exception:
        return None


def optimize_staged_images(
    image_files: List[Path],
    *,
    max_images: int = 20,
    max_width: int = 1600,
    jpeg_quality: int = 82,
    image_format: str = "webp",
    webp_quality: int = 78,
) -> Tuple[List[OptimizedImage], int, int]:
    """
    Khử trùng ảnh giống hệt byte (SHA-256), xoay đúng EXIF, resize <= max_width,
    nén WebP (giảm ~35-45% dung lượng, mặc định v2.3) hoặc JPEG chuẩn ApartmentForm.
    Trả về: (optimized_list, truncated_count, failed_count).
    """
    unique_paths: List[Path] = []
    seen_hashes: Set[str] = set()
    for p in image_files:
        try:
            raw = p.read_bytes()
            if not raw:
                continue
            digest = hashlib.sha256(raw).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            unique_paths.append(p)
        except OSError:
            pass

    truncated = max(0, len(unique_paths) - max_images)
    selected = unique_paths[:max_images]

    if len(selected) >= 2:
        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            raw_results = list(
                pool.map(
                    lambda p: _optimize_one_image(
                        p, max_width, jpeg_quality, image_format, webp_quality
                    ),
                    selected,
                )
            )
    else:
        raw_results = [
            _optimize_one_image(p, max_width, jpeg_quality, image_format, webp_quality)
            for p in selected
        ]

    results = [r for r in raw_results if r is not None]
    failed = len(raw_results) - len(results)
    return results, truncated, failed


def finalize_staged_media(
    staging_dir: Path,
    media_dir: str,
    batch_id: str,
    draft_id: str,
    mode: str = "move",
    *,
    subfolder: str = "_synced",
) -> str:
    """
    - move   : chuyển sang D:\\Nguon_Hang\\_synced\\<batch_id>\\<draft_id>\\
    - keep   : đưa ngược về D:\\Nguon_Hang\\
    - delete : xóa hẳn thư mục staging
    """
    if not staging_dir.exists():
        return ""
    root = Path(media_dir)
    if mode == "delete":
        shutil.rmtree(staging_dir, ignore_errors=True)
        return ""
    if mode == "keep":
        for f in staging_dir.iterdir():
            if f.is_file():
                _move_file_safe(f, root)
        shutil.rmtree(staging_dir, ignore_errors=True)
        return str(root)

    dest = root / subfolder / batch_id / draft_id
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    try:
        shutil.move(str(staging_dir), str(dest))
    except Exception:
        dest.mkdir(parents=True, exist_ok=True)
        for f in staging_dir.iterdir():
            if f.is_file():
                _move_file_safe(f, dest)
        shutil.rmtree(staging_dir, ignore_errors=True)
    return str(dest)


def get_local_cache_stats(media_dir: str) -> Dict[str, int]:
    root = Path(media_dir)
    synced_files = 0
    synced_bytes = 0
    for sub in ("_synced", "_skipped", "_staging", "_late"):
        p = root / sub
        if not p.is_dir():
            continue
        for dirpath, _, filenames in os.walk(p):
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    synced_bytes += fp.stat().st_size
                    synced_files += 1
                except OSError:
                    pass
    return {"files": synced_files, "bytes": synced_bytes}


def clean_local_cache(media_dir: str) -> Tuple[int, int]:
    stats = get_local_cache_stats(media_dir)
    root = Path(media_dir)
    for sub in ("_synced", "_skipped", "_staging", "_late"):
        p = root / sub
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    return stats["files"], stats["bytes"]
