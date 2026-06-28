#!/usr/bin/env python3
"""S1 去印章脚本（通用）。

适用于任意位图（PDF 渲染页 / jpg / png / Word 内嵌图）。
方法：
  1. RGB 通道差分定位红章 mask。
  2. 轻度遮挡：cv2.inpaint(TELEA)（默认，快、无 GPU）。
  3. 重度遮挡（seal_ratio ≥ 阈值）：同时尝试 TELEA / NS / LaMa（若已安装），
     用 mask 区残留红章、背景一致性、边界梯度三项打分，择优保留。

CLI:
  python s1_seal_removal.py 输入.png -o 输出.png
  python s1_seal_removal.py 输入.png -o 输出.png --mode mask
  python s1_seal_removal.py 输入.png -o 输出.png --compare  # 输出 TELEA/NS/LaMa 对比图
"""

from __future__ import annotations

import argparse
import sys
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

# 重度遮挡阈值：印章像素占全图像素比 [基于本环境样本 62 约 0.65%，保守取 0.3%]
HEAVY_SEAL_RATIO = 0.003


def detect_red_seal_mask(
    bgr: np.ndarray,
    *,
    diff_thresh: int = 50,
    min_red: int = 80,
    dilate: int = 3,
) -> np.ndarray:
    """返回红章二值 mask（255=印章像素）。"""
    b, g, r = cv2.split(bgr.astype(np.int16))
    red_dominant = (
        (r - g > diff_thresh) & (r - b > diff_thresh) & (r > min_red)
    ).astype(np.uint8) * 255
    if dilate > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate, dilate))
        red_dominant = cv2.dilate(red_dominant, kernel, iterations=1)
        red_dominant = cv2.morphologyEx(red_dominant, cv2.MORPH_CLOSE, kernel)
    return red_dominant


def _red_dominance(bgr: np.ndarray) -> np.ndarray:
    b, g, r = cv2.split(bgr.astype(np.float32))
    return np.maximum(0.0, r - np.maximum(g, b))


def _ring_mask(mask: np.ndarray, *, k: int = 5) -> np.ndarray:
    """mask 外一圈环带，用于估计局部背景。"""
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    dil = cv2.dilate(mask, kernel, iterations=2)
    return cv2.bitwise_and(dil, cv2.bitwise_not(mask))


def _align_size(img: np.ndarray, ref: np.ndarray) -> np.ndarray:
    if img is None:
        return ref.copy()
    rh, rw = ref.shape[:2]
    if img.shape[:2] == (rh, rw):
        return img
    return cv2.resize(img, (rw, rh), interpolation=cv2.INTER_LINEAR)


def _align_mask(mask: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """mask 与 ref 同高宽（LaMa 等可能改变输出尺寸）。"""
    rh, rw = ref.shape[:2]
    if mask.shape[:2] == (rh, rw):
        return mask
    out = cv2.resize(mask, (rw, rh), interpolation=cv2.INTER_NEAREST)
    return ((out > 127).astype(np.uint8)) * 255


def score_repair(original: np.ndarray, repaired: np.ndarray, mask: np.ndarray) -> float:
    """修复质量打分（越高越好）。纯图像启发式，不依赖 OCR。"""
    original = np.ascontiguousarray(original)
    mask = _align_mask(mask, original)
    repaired = _align_size(repaired, original)
    m = mask > 0
    if not m.any():
        return 1.0

    # 1) mask 内残留红章（越低越好）
    orig_red = float(_red_dominance(original)[m].mean())
    new_red = float(_red_dominance(repaired)[m].mean())
    red_score = 1.0 - min(1.0, new_red / max(orig_red, 1.0))

    # 2) 与环带背景灰度直方图一致性
    gray_o = cv2.cvtColor(original, cv2.COLOR_BGR2GRAY)
    gray_r = cv2.cvtColor(repaired, cv2.COLOR_BGR2GRAY)
    ring = _ring_mask(mask) > 0
    if ring.any():
        bg_mean = float(gray_o[ring].mean())
        bg_std = max(float(gray_o[ring].std()), 1.0)
        in_mean = float(gray_r[m].mean())
        bg_score = max(0.0, 1.0 - abs(in_mean - bg_mean) / (3.0 * bg_std))
    else:
        bg_score = 0.5

    # 3) mask 边界梯度连续性（修复后边界不应出现硬边）
    gx = cv2.Sobel(gray_r, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_r, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.sqrt(gx * gx + gy * gy)
    edge = cv2.Canny(mask, 50, 150) > 0
    if edge.any():
        edge_grad = float(grad[edge].mean())
        # 经验：过高=硬边伪影，过低=糊；取适中区间 [行业共识/估算]
        edge_score = max(0.0, 1.0 - abs(edge_grad - 25.0) / 25.0)
    else:
        edge_score = 0.5

    return round(0.5 * red_score + 0.3 * bg_score + 0.2 * edge_score, 4)


def remove_seal_inpaint(
    bgr: np.ndarray,
    mask: np.ndarray,
    *,
    inpaint_radius: int = 3,
    method: int = cv2.INPAINT_TELEA,
) -> np.ndarray:
    mask = _align_mask(mask, bgr)
    if (mask > 0).sum() == 0:
        return bgr.copy()
    return cv2.inpaint(bgr, mask, inpaint_radius, method)


@lru_cache(maxsize=1)
def _lama_model():
    """懒加载 LaMa；未安装 simple-lama-inpainting 时返回 None。"""
    try:
        from simple_lama_inpainting import SimpleLama  # type: ignore
        return SimpleLama()
    except Exception:
        return None


def remove_seal_lama(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray | None:
    """LaMa 深度修复；依赖 simple-lama-inpainting + torch，未安装则返回 None。"""
    mask = _align_mask(mask, bgr)
    if (mask > 0).sum() == 0:
        return bgr.copy()
    lama = _lama_model()
    if lama is None:
        return None
    try:
        from PIL import Image
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb)
        pil_mask = Image.fromarray(mask)
        out = lama(pil_img, pil_mask)
        arr = np.array(out)
        if arr.ndim == 3 and arr.shape[2] >= 3:
            bgr_out = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2BGR)
            return _align_size(bgr_out, bgr)
    except Exception:
        return None
    return None


def remove_seal(
    bgr: np.ndarray,
    *,
    diff_thresh: int = 50,
    min_red: int = 80,
    inpaint_radius: int = 3,
    heavy_ratio: float = HEAVY_SEAL_RATIO,
    prefer: str = "auto",
) -> tuple[np.ndarray, float, dict]:
    """去红章。返回 (修复后图, 印章占比, 元信息)。"""
    mask = detect_red_seal_mask(bgr, diff_thresh=diff_thresh, min_red=min_red)
    ratio = float((mask > 0).sum()) / float(mask.size) if mask.size else 0.0
    meta: dict = {"seal_ratio": round(ratio, 6), "method": "none", "candidates": {}}

    if ratio == 0.0:
        return bgr.copy(), 0.0, meta

    heavy = ratio >= heavy_ratio
    meta["heavy_seal"] = heavy

    candidates: dict[str, np.ndarray] = {
        "telea": remove_seal_inpaint(bgr, mask, inpaint_radius=inpaint_radius, method=cv2.INPAINT_TELEA),
        "ns": remove_seal_inpaint(bgr, mask, inpaint_radius=inpaint_radius, method=cv2.INPAINT_NS),
    }
    if heavy or prefer == "lama":
        lama_out = remove_seal_lama(bgr, mask)
        if lama_out is not None:
            candidates["lama"] = lama_out
        else:
            meta["lama_unavailable"] = True

    if prefer in candidates:
        chosen = prefer
    elif prefer == "auto":
        scores: dict[str, float] = {}
        for k, img in candidates.items():
            try:
                scores[k] = score_repair(bgr, img, mask)
            except Exception:
                scores[k] = 0.0
        meta["candidates"] = {k: round(v, 4) for k, v in scores.items()}
        chosen = max(scores, key=scores.get) if scores else "telea"
    else:
        chosen = "telea"

    meta["method"] = chosen
    meta["needs_human_check"] = ratio > 0
    return candidates[chosen], ratio, meta


def compare_methods(
    bgr: np.ndarray,
    *,
    diff_thresh: int = 50,
    min_red: int = 80,
    inpaint_radius: int = 3,
) -> dict:
    """生成各方法结果与打分，供评估脚本使用。"""
    mask = detect_red_seal_mask(bgr, diff_thresh=diff_thresh, min_red=min_red)
    ratio = float((mask > 0).sum()) / float(mask.size) if mask.size else 0.0
    out: dict = {"seal_ratio": ratio, "mask": mask, "results": {}, "scores": {}}
    for name, method in (("telea", cv2.INPAINT_TELEA), ("ns", cv2.INPAINT_NS)):
        img = remove_seal_inpaint(bgr, mask, inpaint_radius=inpaint_radius, method=method)
        out["results"][name] = img
        out["scores"][name] = score_repair(bgr, img, mask)
    lama = remove_seal_lama(bgr, mask)
    if lama is not None:
        out["results"]["lama"] = lama
        out["scores"]["lama"] = score_repair(bgr, lama, mask)
    else:
        out["lama_unavailable"] = True
    out["best"] = max(out["scores"], key=out["scores"].get) if out["scores"] else None
    return out


def process_image_file(
    src: Path,
    dst: Path,
    *,
    mode: str = "remove",
    diff_thresh: int = 50,
    min_red: int = 80,
    heavy_ratio: float = HEAVY_SEAL_RATIO,
    prefer: str = "auto",
) -> dict:
    bgr = cv2.imdecode(np.fromfile(str(src), dtype=np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError(f"无法读取图片: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if mode == "mask":
        out = detect_red_seal_mask(bgr, diff_thresh=diff_thresh, min_red=min_red)
        ratio = float((out > 0).sum()) / float(out.size)
        meta = {"method": "mask"}
    else:
        out, ratio, meta = remove_seal(
            bgr, diff_thresh=diff_thresh, min_red=min_red, heavy_ratio=heavy_ratio, prefer=prefer,
        )
    ext = dst.suffix or ".png"
    ok, buf = cv2.imencode(ext, out)
    if not ok:
        raise RuntimeError("图片编码失败")
    buf.tofile(str(dst))
    return {
        "src": str(src),
        "dst": str(dst),
        "seal_ratio": round(ratio, 6),
        "seal_detected": ratio > 0,
        "needs_human_check": ratio > 0,
        **meta,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="S1 去印章（通用，作用于任意位图）")
    ap.add_argument("input", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--mode", choices=["remove", "mask", "compare"], default="remove")
    ap.add_argument("--diff-thresh", type=int, default=50)
    ap.add_argument("--min-red", type=int, default=80)
    ap.add_argument("--heavy-ratio", type=float, default=HEAVY_SEAL_RATIO)
    ap.add_argument("--prefer", choices=["auto", "telea", "ns", "lama"], default="auto")
    args = ap.parse_args()

    if args.mode == "compare":
        bgr = cv2.imdecode(np.fromfile(str(args.input), dtype=np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            raise ValueError(f"无法读取: {args.input}")
        cmp = compare_methods(bgr, diff_thresh=args.diff_thresh, min_red=args.min_red)
        args.output.mkdir(parents=True, exist_ok=True)
        for name, img in cmp["results"].items():
            p = args.output / f"{args.input.stem}_{name}.png"
            cv2.imencode(".png", img)[1].tofile(str(p))
        cv2.imencode(".png", cmp["mask"])[1].tofile(str(args.output / f"{args.input.stem}_mask.png"))
        print({"seal_ratio": cmp["seal_ratio"], "scores": cmp["scores"], "best": cmp["best"],
               "lama_unavailable": cmp.get("lama_unavailable")})
        return 0

    info = process_image_file(
        args.input, args.output, mode=args.mode,
        diff_thresh=args.diff_thresh, min_red=args.min_red,
        heavy_ratio=args.heavy_ratio, prefer=args.prefer,
    )
    print(info)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as err:  # noqa: BLE001
        print(f"错误: {err}", file=sys.stderr)
        raise SystemExit(1)
