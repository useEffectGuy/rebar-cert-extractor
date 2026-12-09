"""
生成黄金样本吊牌图片（合成，可离线复现）。
用途：tests/test_e2e.py 的离线回归；真实工地照片请直接放入 fixtures/real/ 目录，
      并在 fixtures/expected_real.json 中登记期望查询码。
覆盖评审要求的难点：清晰正拍 / 模糊 / 反光(高光斑) / 斜拍(透视) / 多吊牌同框。
二维码使用 qrcode 库生成，避免 opencv-python 与 opencv-contrib-python 混装，
保证“图 -> 查询码”链路可被离线回归。
"""
from __future__ import annotations
import json
import os
import cv2
import numpy as np
import qrcode
HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
SYN = os.path.join(FIX, "synthetic")
REAL = os.path.join(FIX, "real")
# (文件名, 批号, 件号, 期望查询码, 牌号, 规格, 变形类型)
SAMPLES = [
    ("tag_clear_B52611023003_224.png", "B52611023003", "224", "B52611023003224",
     "HRB400E", "20mmX9m", "clear"),
    ("tag_blur_X32611056007_010.png", "X32611056007", "010", "X32611056007010",
     "HPB300", "12mmX9m", "blur"),
    ("tag_glare_B62611034008_241.png", "B62611034008", "241", "B62611034008241",
     "HRB400E", "25mmX9m", "glare"),
    ("tag_skew_X32610037006_019.png", "X32610037006", "019", "X32610037006019",
     "HPB300", "10mmX9m", "skew"),
    ("tag_multi_B52611119001_117.png", "B52611119001", "117", "B52611119001117",
     "HRB400E", "16mmX9m", "multi"),
]
def _make_qr(text, px=180):
    """用 qrcode 生成带静区的二维码图块。"""
    code = qrcode.QRCode(border=4, box_size=10)
    code.add_data(text)
    code.make(fit=True)
    image = code.make_image(fill_color="black", back_color="white").convert("RGB")
    array = np.array(image)
    return cv2.resize(array, (px, px), interpolation=cv2.INTER_NEAREST)
def _draw_tag(batch, bundle, grade, size, w=900, h=560):
    """绘制一张吊牌（白底黑字 + 左上角二维码）。"""
    img = np.full((h, w, 3), 245, np.uint8)
    cv2.rectangle(img, (10, 10), (w - 10, h - 10), (30, 30, 30), 3)
    code = f"{batch}{str(bundle).zfill(3)}"
    qr = _make_qr(code)
    if qr is not None:
        img[30:210, 30:210] = qr
    font = cv2.FONT_HERSHEY_SIMPLEX
    lines = [
        ("JIANGSU YONGGANG GROUP", 0.7),
        ("Lianfeng (R)", 0.6),
        (f"Grade: {grade}", 0.8),
        (f"Size: {size}", 0.8),
        (f"Batch No: {batch}", 0.8),
        (f"Bundle No: {bundle}", 0.8),
        (f"Query Code: {code}", 0.8),
        ("GB 1499.2-2024", 0.6),
    ]
    y = 70
    for txt, sc in lines:
        cv2.putText(img, txt, (230, y), font, sc, (20, 20, 20), 2, cv2.LINE_AA)
        y += 55
    return img
def _apply_blur(img):
    return cv2.GaussianBlur(img, (9, 9), 3)
def _apply_glare(img):
    out = img.copy()
    h, w = out.shape[:2]
    overlay = out.copy()
    cv2.circle(overlay, (int(w * 0.62), int(h * 0.35)), 150, (255, 255, 255), -1)
    return cv2.addWeighted(overlay, 0.55, out, 0.45, 0)
def _apply_skew(img):
    h, w = img.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[w * 0.10, h * 0.06], [w * 0.94, h * 0.02],
                      [w * 0.98, h * 0.95], [w * 0.04, h * 0.90]])
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(img, M, (w, h), borderValue=(255, 255, 255))
def _apply_multi(img):
    h, w = img.shape[:2]
    canvas = np.full((h * 2 + 30, w, 3), 255, np.uint8)
    canvas[:h] = img
    canvas[h + 30:] = img
    return canvas
TRANSFORM = {"clear": lambda x: x, "blur": _apply_blur,
             "glare": _apply_glare, "skew": _apply_skew, "multi": _apply_multi}
def build():
    os.makedirs(SYN, exist_ok=True)
    os.makedirs(REAL, exist_ok=True)
    expected = {}
    for fname, batch, bundle, code, grade, size, kind in SAMPLES:
        img = _draw_tag(batch, bundle, grade, size)
        img = TRANSFORM[kind](img)
        path = os.path.join(SYN, fname)
        ext = os.path.splitext(path)[1]
        ok, buf = cv2.imencode(ext, img)
        if not ok:
            raise RuntimeError(f"编码失败 {path}")
        buf.tofile(path)
        expected[f"synthetic/{fname}"] = {
            "batch_no": batch, "bundle_no": str(bundle).zfill(3),
            "query_code": code, "grade": grade, "size": size, "kind": kind,
        }
    real_expected_path = os.path.join(FIX, "expected_real.json")
    if not os.path.exists(real_expected_path):
        with open(real_expected_path, "w", encoding="utf-8") as f:
            json.dump({}, f, ensure_ascii=False, indent=2)
    with open(os.path.join(FIX, "expected.json"), "w", encoding="utf-8") as f:
        json.dump(expected, f, ensure_ascii=False, indent=2)
    print(f"已生成 {len(SAMPLES)} 张合成样本 -> {SYN}")
    return expected
if __name__ == "__main__":
    build()