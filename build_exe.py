"""Tạo icon ứng dụng + đóng gói TPSourceSync.exe bằng PyInstaller."""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"


def generate_icon() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Nền bo góc xanh đen sang trọng + viền vàng kim (#cda533)
    pad = 24
    radius = 112
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(17, 24, 39, 255),
        outline=(205, 165, 51, 255),
        width=18,
    )

    # Biểu tượng mái nhà + thân tòa căn hộ màu vàng kim
    gold = (205, 165, 51, 255)
    gold_light = (242, 208, 107, 255)
    white = (248, 250, 252, 255)

    # Mái nhà
    roof = [(118, 255), (256, 128), (394, 255), (362, 255), (256, 160), (150, 255)]
    draw.polygon(roof, fill=gold_light)

    # Thân tòa nhà
    draw.rounded_rectangle([158, 238, 354, 386], radius=16, fill=gold)

    # Cửa sổ căn hộ (lưới 2x2)
    win_boxes = [
        (190, 266, 238, 304),
        (274, 266, 322, 304),
        (190, 322, 238, 360),
        (274, 322, 322, 360),
    ]
    for box in win_boxes:
        draw.rounded_rectangle(box, radius=7, fill=white)

    # Huy hiệu mũi tên sync góc dưới phải (xanh ngọc)
    cx, cy, r = 374, 374, 68
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(16, 185, 129, 255), outline=(17, 24, 39, 255), width=12)
    # 2 cung tròn sync trắng
    ar = 32
    draw.arc([cx - ar, cy - ar, cx + ar, cy + ar], start=200, end=340, fill=white, width=10)
    draw.arc([cx - ar, cy - ar, cx + ar, cy + ar], start=20, end=160, fill=white, width=10)
    # Đầu mũi tên nhỏ
    for angle_deg, sgn in ((340, 1), (160, -1)):
        rad = math.radians(angle_deg)
        tx = cx + ar * math.cos(rad)
        ty = cy + ar * math.sin(rad)
        draw.polygon(
            [(tx, ty), (tx - 14 * sgn, ty - 8 * sgn), (tx - 4 * sgn, ty + 14 * sgn)],
            fill=white,
        )

    png_out = ASSETS / "icon.png"
    ico_out = ASSETS / "icon.ico"
    img.resize((256, 256), Image.Resampling.LANCZOS).save(png_out, format="PNG")
    img.save(
        ico_out,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"[OK] Đã tạo icon: {png_out} & {ico_out}")


def _ensure_dist_unlocked(onefile: bool) -> None:
    targets = (
        [ROOT / "dist" / "TPSourceSync.exe"]
        if onefile
        else [
            ROOT / "dist" / "TPSourceSync" / "TPSourceSync.exe",
            ROOT / "dist" / "TPSourceSync" / "_internal" / "Crypto" / "Cipher" / "_raw_aes.pyd",
        ]
    )
    for t in targets:
        if t.is_file():
            try:
                with t.open("r+b"):
                    pass
            except PermissionError:
                print(
                    f"[LỖI] TPSourceSync.exe đang chạy hoặc đang khóa file ({t.name}) — "
                    "hãy đóng ứng dụng trước khi build lại!"
                )
                sys.exit(1)


def _sync_staged_dir(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for child in list(dst_dir.iterdir()):
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for child in list(src_dir.iterdir()):
        shutil.move(str(child), str(dst_dir / child.name))


def build_exe(onefile: bool = False) -> None:
    _ensure_dist_unlocked(onefile)
    generate_icon()
    stage_dist = ROOT / "build" / "_dist_stage"
    if not onefile and stage_dist.exists():
        shutil.rmtree(stage_dist, ignore_errors=True)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        "TPSourceSync",
        "--icon",
        str(ASSETS / "icon.ico"),
        "--add-data",
        f"{ASSETS};assets",
        "--hidden-import",
        "win32clipboard",
        "--hidden-import",
        "win32con",
        "--hidden-import",
        "Crypto.PublicKey.RSA",
        "--hidden-import",
        "Crypto.Signature.pkcs1_15",
        "--hidden-import",
        "Crypto.Hash.SHA256",
        "--exclude-module",
        "torch",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "sympy",
        "--exclude-module",
        "pygame",
        "--exclude-module",
        "playwright",
        "--exclude-module",
        "IPython",
        "--exclude-module",
        "jedi",
        "--exclude-module",
        "networkx",
    ]
    if onefile:
        cmd.append("--onefile")
    else:
        cmd.extend(["--onedir", "--distpath", str(stage_dist)])
    cmd.append(str(ROOT / "app.py"))

    print("[INFO] Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    if not onefile:
        _sync_staged_dir(stage_dist / "TPSourceSync", ROOT / "dist" / "TPSourceSync")
        shutil.rmtree(stage_dist, ignore_errors=True)
    target = ROOT / "dist" / ("TPSourceSync.exe" if onefile else "TPSourceSync/TPSourceSync.exe")
    print(f"[OK] Đóng gói thành công: {target}")


if __name__ == "__main__":
    use_onefile = "--onefile" in sys.argv
    build_exe(onefile=use_onefile)
