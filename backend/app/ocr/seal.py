# -*- coding: utf-8 -*-
"""电子签章（SPEC 阶段四：自动生成 + 验签留痕）

- 自动生成圆形公章 PNG（单位名 + 签章编号 + 五角星）
- 盖章时计算文件 SHA256，生成验证记录（验签留痕：who/when/file_hash/seal_id）
- 正式合规（CA 证书级）需接入持牌电子签章服务商，本模块为本地自动生成方案，
  验签字段与服务商对接接口预留（seal_providers 扩展点）
"""

from __future__ import annotations

import hashlib
import math
import tempfile
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SEAL_SIZE = 400  # 像素
SEAL_COLOR = (200, 30, 30, 255)  # 印泥红


def _find_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _seal_id(org_name: str, seal_no: str) -> str:
    """确定性印章 ID（跨进程稳定；禁止使用内置 hash()）"""
    digest = hashlib.sha256(f"{org_name}|{seal_no}".encode()).hexdigest()[:10]
    return f"seal_{digest}"


def generate_seal(org_name: str, seal_no: str = "", out_path: str | None = None) -> str:
    """生成圆形电子公章 PNG，返回文件路径

    :param org_name: 单位名称（弧形排列，如「紫荆莲律师事务所」）
    :param seal_no: 等章编号（如 1101010088888）
    """
    img = Image.new("RGBA", (SEAL_SIZE, SEAL_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = cy = SEAL_SIZE // 2
    r = SEAL_SIZE // 2 - 10

    # 外圈（线宽 6）
    draw.ellipse([10, 10, SEAL_SIZE - 10, SEAL_SIZE - 10], outline=SEAL_COLOR, width=6)

    # 五角星（中心）
    star_r = 45
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = star_r if i % 2 == 0 else star_r * 0.4
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    draw.polygon(pts, fill=SEAL_COLOR)

    # 单位名称（弧形排列）
    font = _find_font(34)
    name = org_name
    if len(name) > 12:
        name = name[:12]
    arc_r = r - 38
    total = len(name)
    for i, ch in enumerate(name):
        # 从 -100° 到 +100° 均匀分布（中文习惯：围绕上半圆）
        ang = math.radians(-90 + (i - (total - 1) / 2) * (200 / max(total - 1, 1)))
        x = cx + arc_r * math.cos(ang)
        y = cy + arc_r * math.sin(ang)
        # 字符旋转：切线方向
        ch_img = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
        ch_draw = ImageDraw.Draw(ch_img)
        ch_draw.text((30, 30), ch, font=font, fill=SEAL_COLOR, anchor="mm")
        ch_img = ch_img.rotate(math.degrees(ang) + 90, center=(30, 30), resample=Image.BICUBIC)
        img.alpha_composite(ch_img, (int(x - 30), int(y - 30)))

    # 签章编号（下方直线）
    if seal_no:
        no_font = _find_font(20)
        bbox = draw.textbbox((0, 0), seal_no, font=no_font)
        tw = bbox[2] - bbox[0]
        draw.text((cx - tw / 2, cy + star_r + 28), seal_no, font=no_font, fill=SEAL_COLOR)

    # 演示水印：本模块为本地 PIL 样章，非持牌 CA 电子签章（SPEC LAW-05）
    wm_font = _find_font(26)
    wm = Image.new("RGBA", (220, 60), (0, 0, 0, 0))
    ImageDraw.Draw(wm).text((110, 30), "演示样章", font=wm_font, fill=(200, 30, 30, 170), anchor="mm")
    wm = wm.rotate(28, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(wm, (cx - wm.width // 2, cy - wm.height // 2 + 40))

    out = out_path or str(Path(tempfile.gettempdir()) / f"{_seal_id(org_name, seal_no)}.png")
    img.save(out)
    return out


def stamp_seal(document_path: str, seal_png_path: str, out_path: str,
               position: tuple[int, int] = (-1, -1)) -> str:
    """把印章盖到文档图片上（右上角默认；PDF 场景先转图片或由前端叠加）"""
    doc = Image.open(document_path).convert("RGBA")
    seal = Image.open(seal_png_path).convert("RGBA")
    # 缩放到 1/3 页宽
    scale = max(doc.width // 3 / seal.width, 0.2)
    seal = seal.resize((int(seal.width * scale), int(seal.height * scale)), Image.LANCZOS)
    x = position[0] if position[0] >= 0 else doc.width - seal.width - 40
    y = position[1] if position[1] >= 0 else 40
    doc.alpha_composite(seal, (x, y))
    doc.convert("RGB").save(out_path, quality=92)
    return out_path


def make_verification_record(file_path: str, org_name: str, seal_no: str,
                             signer: str) -> dict:
    """验签留痕记录：文件哈希 + 签章信息 + 时间（谁/何时/哪个文件/哪枚章）"""
    h = hashlib.sha256(Path(file_path).read_bytes()).hexdigest()
    return {
        "seal_id": _seal_id(org_name, seal_no),
        "org_name": org_name,
        "seal_no": seal_no,
        "signer": signer,
        "signed_at": datetime.utcnow().isoformat(),
        "file_sha256": h,
        "algorithm": "SHA256",
        "legal_effect": False,
        "seal_type": "demo_watermark",
        "note": "演示样章（PIL 本地生成，非持牌 CA 电子签章），不具法律效力；正式签章须接入持牌电子签章服务商",
    }


if __name__ == "__main__":
    p = generate_seal("紫荆莲律师事务所", "1101010088888")
    print("seal generated:", p)
    rec = make_verification_record(p, "紫荆莲律师事务所", "1101010088888", "system")
    print("verification:", rec["file_sha256"][:16], "…")
