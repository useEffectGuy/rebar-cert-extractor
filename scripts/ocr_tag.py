"""
钢筋吊牌 OCR 读图模块（增强版）
用多模态大模型识别吊牌上的：厂家、产品名称、执行标准、牌号、规格、轧制批号、件号。
改进点：
  P3-13 环境变量友好检查（缺配置给出明确提示，而不是裸崩）
  P0-3  调用失败自动重试（指数退避）
  P1-6  结果结构化校验 + 二次识别纠错（提高分辨率/裁剪局部重识别）
  P3-14 记录耗时与原始返回，便于排查
依赖：openai（兼容 AiPy 内置 LLM API）
"""
from __future__ import annotations
import base64
import json
import logging
import os
import re
import tempfile
import time

try:
    from tag_validator import validate_tag
except Exception:  # 允许单独运行
    def validate_tag(t):
        return dict(t or {}, issues=[], fixed=False, valid=True)
log = logging.getLogger("rebar.ocr")
_PROMPT = """请仔细识别这张钢筋吊牌图片，逐张输出每个吊牌的结构化信息。
对每张吊牌提取以下字段（缺失填 null）：
- manufacturer 厂家名称
- product_name 产品名称(如 热轧带肋钢筋/热轧光圆钢筋)
- standard 执行标准(如 GB 1499.2-2024)
- grade 牌号(如 HRB400/HPB300)
- size 规格(如 20mmX9m)
- batch_no 轧制批号(完整字母数字串)
- bundle_no 件号(纯数字,保留前导零)
- weight 重量
- producing_date 生产日期
- query_code 吊牌上印刷的"查询码"文字（若有，原样输出；没有填 null）
严格以 JSON 数组返回，不要多余文字。格式：
[{"manufacturer":"...","product_name":"...","standard":"...","grade":"...","size":"...","batch_no":"...","bundle_no":"...","weight":"...","producing_date":"...","query_code":null}]"""
_RETRY_PROMPT = """上一次识别可能不准。请只聚焦图片中的【轧制批号】和【件号】两个字段，
逐字符仔细辨认（注意区分 0/O、1/I、8/B、5/S、2/Z），重新输出完整 JSON 数组，字段同上。"""
class OcrConfigError(RuntimeError):
    """LLM 环境变量缺失（P3-13）"""
def check_env(strict=True):
    """检查 LLM 相关环境变量，返回 (ok, 缺失项列表, 提示语)。"""
    provider = os.getenv("MODEL_PROVIDER", "openai").upper()
    need = [f"{provider}_API_KEY", f"{provider}_BASE_URL", f"{provider}_MODEL"]
    missing = [k for k in need if not os.getenv(k)]
    if missing:
        tip = ("缺少大模型配置环境变量: " + ", ".join(missing) +
               "\n  请在 AiPy 环境中运行（会自动注入），或手动设置后重试。")
        if strict:
            raise OcrConfigError(tip)
        return False, missing, tip
    return True, [], ""
def _client():
    from openai import OpenAI

    provider = os.getenv("MODEL_PROVIDER", "openai").upper()
    return OpenAI(api_key=os.getenv(f"{provider}_API_KEY"),
                  base_url=os.getenv(f"{provider}_BASE_URL")), os.getenv(f"{provider}_MODEL")
def _img_to_b64(image_path):
    with open(image_path, "rb") as f:
        return base64.b64encode(f.read()).decode()
def _guess_mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".bmp": "image/bmp", ".webp": "image/webp"}.get(ext, "image/png")
def _extract_json(txt):
    if not txt:
        return []
    m = re.search(r"\[.*\]", txt, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, list) else []
    except Exception:
        return []
def _call_once(client, model, b64, mime, prompt, retries=3):
    """单次 OCR 调用，带指数退避重试。返回 (raw_text, elapsed)。"""
    last_err = None
    for attempt in range(1, retries + 1):
        t0 = time.time()
        try:
            resp = client.chat.completions.create(model=model, messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{b64}"}}
                ]
            }], timeout=120)
            txt = (resp.choices[0].message.content or "").strip()
            return txt, time.time() - t0
        except Exception as e:
            last_err = e
            wait = min(2 ** (attempt - 1), 8)
            log.warning("OCR 第%d次失败(%s)，%ds后重试", attempt, e, wait)
            if attempt < retries:
                time.sleep(wait)
    raise RuntimeError(f"OCR 调用失败（已重试{retries}次）: {last_err}")
def _need_retry(tags):
    """判断是否需要二次识别：批号/件号缺失或不合法。"""
    if not tags:
        return True
    for t in tags:
        b = str(t.get("batch_no") or "")
        if not re.match(r"^[A-Z]\d{11}$", b.strip().upper()):
            return True
        if not re.fullmatch(r"\d{1,3}", str(t.get("bundle_no") or "").strip()):
            return True
    return False
def _upscale_image(path, factor=2):
    """放大图片提高识别率（P1-6 二次识别用）。失败则返回原路径。"""
    try:
        import cv2
        import numpy as np
        data = np.fromfile(path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            return path
        big = cv2.resize(img, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        ext = os.path.splitext(path)[1] or ".png"
        with tempfile.NamedTemporaryFile(prefix="_ocr_up_", suffix=ext, delete=False) as tmp:
            out = tmp.name
        ok, buf = cv2.imencode(ext, big)
        if not ok:
            os.remove(out)
            return path
        buf.tofile(out)
        return out
    except Exception as e:
        log.warning("放大图片失败: %s", e)
        return path
def _identity_key(tag):
    """生成二次识别配对键；只使用唯一性较强的原始字段。"""
    query = str(tag.get("query_code") or "").strip().upper()
    batch = str(tag.get("batch_no") or "").strip().upper()
    if query:
        return "query", query
    if batch:
        # 二次识别可能修正件号，因此优先用批号配对；重复批号会因不唯一而转入复核。
        return "batch", batch
    return None


def _merge_retry_tags(tags, tags2):
    """多吊牌按唯一身份匹配合并，无法配对的结果禁止自动下载。"""
    if not tags:
        return tags2
    if len(tags2) != len(tags):
        return tags2 if len(tags2) > len(tags) else tags

    pairs = {}
    if len(tags) == 1:
        pairs[0] = 0
    else:
        first_keys = [_identity_key(tag) for tag in tags]
        second_keys = [_identity_key(tag) for tag in tags2]
        used = set()
        for index, key in enumerate(first_keys):
            if not key or first_keys.count(key) != 1 or second_keys.count(key) != 1:
                continue
            second_index = second_keys.index(key)
            if second_index not in used:
                pairs[index] = second_index
                used.add(second_index)

    for index, tag in enumerate(tags):
        if index in pairs:
            retry_tag = tags2[pairs[index]]
            for key in ("batch_no", "bundle_no"):
                if retry_tag.get(key):
                    tag[key] = retry_tag[key]
            tag.pop("requires_review", None)
            tag.pop("review_note", None)
        else:
            tag["requires_review"] = True
            tag["review_note"] = "多吊牌二次识别无法可靠配对，禁止自动下载"
    if len(pairs) < len(tags):
        log.warning("多吊牌二次识别仅可靠配对 %d/%d 张，其余需人工复核", len(pairs), len(tags))
    return tags


def read_tags(image_path, retry_on_invalid=True, validate=True):
    """返回 list[dict]，每个 dict 是一张吊牌的结构化字段（已校验规范化）。
    参数：
        retry_on_invalid: 批号/件号不合法时是否触发二次识别
        validate: 是否做结构化校验与纠错
    """
    check_env(strict=True)
    client, model = _client()
    mime = _guess_mime(image_path)
    b64 = _img_to_b64(image_path)
    t_all = time.time()
    txt, el = _call_once(client, model, b64, mime, _PROMPT)
    log.info("OCR 首次完成 %.1fs，原始返回 %d 字符", el, len(txt))
    tags = _extract_json(txt)
    if retry_on_invalid and _need_retry(tags):
        log.info("批号/件号疑似不合法，触发二次识别（放大2倍）")
        up = _upscale_image(image_path, 2)
        try:
            b64b = _img_to_b64(up)
            txt2, el2 = _call_once(client, model, b64b, _guess_mime(up), _RETRY_PROMPT)
            tags2 = _extract_json(txt2)
            log.info("OCR 二次完成 %.1fs", el2)
            if tags2:
                tags = _merge_retry_tags(tags, tags2)
        except Exception as e:
            log.warning("二次识别失败，沿用首次结果: %s", e)
        finally:
            if up != image_path and os.path.exists(up):
                try:
                    os.remove(up)
                except OSError:
                    pass
    if validate:
        tags = [validate_tag(t) for t in tags]
    log.info("OCR 全流程 %.1fs，识别 %d 张吊牌", time.time() - t_all, len(tags))
    return tags
if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(read_tags(sys.argv[1]), ensure_ascii=False, indent=2))