"""
吊牌字段结构化校验与自动纠错（P1-6）
- 批号：^[A-Z]\\d{11}$
- 件号：纯数字，补足3位
- 规格：\\d+mmX\\d+m
- 批号首字母 B/X 反推产品类型，与牌号交叉校验
"""
from __future__ import annotations
import re
BATCH_RE = re.compile(r"^[A-Z]\d{11}$")
SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*mm\s*[xX×*]\s*(\d+(?:\.\d+)?)\s*m$", re.I)
# 批号首字母 → 产品类型（永钢规则，其它厂可扩展）
PREFIX_PRODUCT = {
    "B": "带肋钢筋",
    "X": "光圆钢筋",
}
# 牌号 → 产品类型
GRADE_PRODUCT = {
    "HRB": "带肋钢筋",
    "HPB": "光圆钢筋",
    "HRBF": "带肋钢筋",
    "CRB": "带肋钢筋",
}
# 常见 OCR 误识别字符纠正（仅用于批号段）
_OCR_FIX = {
    "O": "0", "o": "0", "D": "0", "Q": "0",
    "I": "1", "l": "1", "|": "1", "i": "1",
    "Z": "2", "z": "2",
    "S": "5", "s": "5",
    "G": "6", "b": "6",
    "T": "7",
    "B": "8",
    "g": "9", "q": "9",
}
def normalize_batch(raw):
    """清洗批号：去空格/连字符、统一大写、纠正易混字符。返回 (batch, fixed_flag)。"""
    if not raw:
        return None, False
    s = re.sub(r"[\s\-_]", "", str(raw)).upper()
    if not s:
        return None, False
    if BATCH_RE.match(s):
        return s, False
    # 尝试纠正：首字符保留字母，其余按数字纠正
    if len(s) >= 2:
        head, tail = s[0], s[1:]
        if head.isdigit():
            # 首字母被识别成数字，常见 8→B, 0→O 等
            head = {"8": "B", "0": "O", "6": "G"}.get(head, head)
        fixed_tail = "".join(_OCR_FIX.get(c, c) for c in tail)
        cand = head + fixed_tail
        if BATCH_RE.match(cand):
            return cand, True
    return s, False
def normalize_bundle(raw):
    """件号仅接受 1~3 位纯数字并补足三位，不猜测混合字符串或超长数字。"""
    if raw is None:
        return None, False
    digits = str(raw).strip()
    if not re.fullmatch(r"\d{1,3}", digits):
        return None, False
    return digits.zfill(3), True
def normalize_size(raw):
    """规格规范化：统一为 20mmX9m 形式。返回 (size, ok)。"""
    if not raw:
        return None, False
    s = str(raw).replace(" ", "").replace("×", "X").replace("*", "X")
    m = SIZE_RE.match(s)
    if not m:
        return s, False
    d, ln = m.group(1), m.group(2)
    return f"{d}mmX{ln}m", True
def product_type_from_batch(batch):
    if not batch:
        return None
    return PREFIX_PRODUCT.get(str(batch)[0].upper())
def product_type_from_grade(grade):
    if not grade:
        return None
    g = str(grade).upper()
    for k, v in GRADE_PRODUCT.items():
        if g.startswith(k):
            return v
    return None
def validate_tag(tag: dict) -> dict:
    """校验并规范化单张吊牌。返回 {fields..., issues: [..], fixed: bool}"""
    out = dict(tag or {})
    issues = []
    fixed = False
    batch, b_fixed = normalize_batch(out.get("batch_no"))
    if batch:
        out["batch_no"] = batch
        fixed |= b_fixed
        if b_fixed:
            issues.append(f"批号已纠正为 {batch}")
        if not BATCH_RE.match(batch):
            issues.append(f"批号格式异常: {batch}")
    else:
        issues.append("缺少批号")
    raw_bundle = out.get("bundle_no")
    bundle, b_ok = normalize_bundle(raw_bundle)
    if bundle:
        out["bundle_no"] = bundle
    elif raw_bundle is not None and str(raw_bundle).strip():
        out["bundle_no"] = None
        issues.append("件号格式异常: 仅接受1~3位纯数字")
    else:
        issues.append("缺少件号")
    size, s_ok = normalize_size(out.get("size"))
    if size:
        out["size"] = size
        if not s_ok:
            issues.append(f"规格格式异常: {size}")
    # 交叉校验：批号前缀 vs 牌号
    tp_batch = product_type_from_batch(batch)
    tp_grade = product_type_from_grade(out.get("grade"))
    if tp_batch and tp_grade and tp_batch != tp_grade:
        issues.append(f"批号前缀({tp_batch})与牌号({out.get('grade')}→{tp_grade})矛盾")
    if out.get("requires_review"):
        issues.append(out.get("review_note") or "识别结果需要人工复核")
    out["issues"] = issues
    out["fixed"] = fixed
    invalid_prefixes = ("缺少", "批号格式", "件号格式", "件号非数字")
    out["valid"] = not out.get("requires_review") and not any(
        issue.startswith(invalid_prefixes) for issue in issues)
    return out