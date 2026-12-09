"""
钢筋吊牌二维码解码模块。
支持中文路径、多尺度整图解码、轮廓候选块解码，以及保守的 OCR/二维码互验。
"""
from __future__ import annotations
import json
import logging
import time
import cv2
import numpy as np
from tag_validator import validate_tag

log = logging.getLogger("rebar.qr")


def load_image(path):
    """安全读取图片，兼容中文和特殊字符路径。"""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(f"无法读取图片: {path}")
    return img


def _find_qr_candidates(img):
    """通过二值化和形态学闭运算定位疑似二维码的方形密集块。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    closed = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, kernel)
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cands = []
    for contour in cnts:
        x, y, w, h = cv2.boundingRect(contour)
        if w < 40 or h < 40:
            continue
        aspect = w / h
        if 0.7 < aspect < 1.4 and w < 400 and h < 400:
            fill = cv2.contourArea(contour) / (w * h)
            if fill > 0.3:
                cands.append((x, y, w, h))
    cands.sort(key=lambda item: (item[1], item[0]))
    return cands


def _try_decode_single(detector, crop):
    """对单个裁剪块做多尺度和多预处理解码，返回首个成功结果。"""
    for scale in [4, 6, 8, 10, 12]:
        big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        variants = [
            gray,
            cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 15),
            cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 35, 10),
        ]
        for variant in variants:
            text, _, _ = detector.detectAndDecode(variant)
            if text:
                return text
    return None


def decode_all(path):
    """返回所有可识别二维码，每项包含 text、center 和 position。"""
    started = time.time()
    img = load_image(path)
    detector = cv2.QRCodeDetector()
    results = {}
    height, width = img.shape[:2]

    for scale in [1, 2, 3]:
        big = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        try:
            ok, decoded, points, _ = detector.detectAndDecodeMulti(gray)
        except Exception:
            ok = False
        if ok:
            for text, point in zip(decoded, points):
                if text:
                    cx = point[:, 0].mean() / scale
                    cy = point[:, 1].mean() / scale
                    results.setdefault(text, (cx, cy))

    for x, y, w, h in _find_qr_candidates(img):
        crop = img[max(0, y - 15):y + h + 15, max(0, x - 15):x + w + 15]
        if crop.size == 0:
            continue
        text = _try_decode_single(detector, crop)
        if text and text not in results:
            results[text] = (x + w / 2, y + h / 2)

    output = []
    for text, (cx, cy) in results.items():
        position = "left" if cx < width / 3 else ("right" if cx > width * 2 / 3 else "center")
        output.append({"text": text, "center": (cx, cy), "position": position})
    log.info("二维码解码耗时 %.2fs，解出 %d 个", time.time() - started, len(output))
    return output


def _norm_batch(value):
    return str(value or "").strip().upper()


def _norm_bundle(value):
    text = str(value or "").strip()
    return text.zfill(3) if text.isdigit() and 1 <= len(text) <= 3 else ""


def _pair_indices(tags, qr_batches):
    """按批号+件号、再按批号唯一匹配；只剩一对时允许按排除法配对。"""
    unmatched_tags = set(range(len(tags)))
    unmatched_qr = set(range(len(qr_batches)))
    pairs = []

    for with_bundle in (True, False):
        tag_keys = {}
        qr_keys = {}
        for index in unmatched_tags:
            batch = _norm_batch(tags[index].get("batch_no"))
            bundle = _norm_bundle(tags[index].get("bundle_no"))
            key = (batch, bundle) if with_bundle else batch
            if batch and (not with_bundle or bundle):
                tag_keys.setdefault(key, []).append(index)
        for index in unmatched_qr:
            batch = _norm_batch(qr_batches[index][0])
            bundle = _norm_bundle(qr_batches[index][1])
            key = (batch, bundle) if with_bundle else batch
            if batch and (not with_bundle or bundle):
                qr_keys.setdefault(key, []).append(index)
        for key in sorted(set(tag_keys) & set(qr_keys), key=str):
            tag_indexes = tag_keys[key]
            qr_indexes = qr_keys[key]
            if len(tag_indexes) == len(qr_indexes) == 1:
                tag_index, qr_index = tag_indexes[0], qr_indexes[0]
                pairs.append((tag_index, qr_index))
                unmatched_tags.remove(tag_index)
                unmatched_qr.remove(qr_index)

    if len(unmatched_tags) == len(unmatched_qr) == 1:
        pairs.append((unmatched_tags.pop(), unmatched_qr.pop()))
    return pairs, sorted(unmatched_tags)


def _apply_pair(tags, tag_index, qr_item, warnings):
    batch, bundle, raw_item = qr_item
    tag = dict(tags[tag_index])
    old_batch = _norm_batch(tag.get("batch_no"))
    if old_batch and old_batch != batch:
        warnings.append(f"批号冲突: OCR={old_batch} 二维码={batch}，采用二维码")
    tag["batch_no"] = batch
    if bundle:
        old_bundle = _norm_bundle(tag.get("bundle_no"))
        if old_bundle and old_bundle != _norm_bundle(bundle):
            warnings.append(f"件号冲突: OCR={tag.get('bundle_no')} 二维码={bundle}，采用二维码")
        tag["bundle_no"] = bundle
    tag["qr_text"] = raw_item["text"]
    tags[tag_index] = validate_tag(tag)


def cross_check(qr_items, tags, vendor=None):
    """
    保守执行二维码与 OCR 互验。
    多吊牌只接受唯一身份匹配或排除法配对；无法可靠配对时禁止自动下载。
    """
    warnings = []
    tags = [dict(tag) for tag in (tags or [])]
    if not qr_items:
        return tags, warnings

    qr_batches = []
    for item in qr_items:
        kind = vendor.detect_code_kind(item["text"]) if vendor else "unknown"
        if kind == "ship":
            warnings.append(f"忽略发货码: {item['text'][:20]}")
            continue
        batch, bundle = vendor.parse_qr_text(item["text"]) if vendor else (None, None)
        if batch:
            qr_batches.append((batch, bundle, item))
    if not qr_batches:
        return tags, warnings

    if not tags:
        for batch, bundle, item in qr_batches:
            tags.append(validate_tag({
                "batch_no": batch,
                "bundle_no": bundle,
                "qr_text": item["text"],
                "source": "qr",
            }))
        warnings.append("OCR未识别，改用二维码结果")
        return tags, warnings

    if len(tags) != len(qr_batches):
        warnings.append(f"二维码{len(qr_batches)}个与吊牌{len(tags)}张数量不一致，仅记录不覆盖")
        return tags, warnings

    pairs, unmatched = _pair_indices(tags, qr_batches)
    for tag_index, qr_index in pairs:
        _apply_pair(tags, tag_index, qr_batches[qr_index], warnings)

    for tag_index in unmatched:
        tag = tags[tag_index]
        tag["requires_review"] = True
        tag["review_note"] = "多吊牌与二维码无法可靠一一对应，禁止自动下载"
        tag["valid"] = False
        issues = tag.setdefault("issues", [])
        if tag["review_note"] not in issues:
            issues.append(tag["review_note"])
    if unmatched:
        warnings.append(f"{len(unmatched)}张吊牌无法与二维码可靠配对，需人工复核")
    return tags, warnings


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    image_path = sys.argv[1] if len(sys.argv) > 1 else ""
    print(json.dumps(decode_all(image_path), ensure_ascii=False, indent=2))
