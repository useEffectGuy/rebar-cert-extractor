"""
江苏永钢集团 质保书适配器（继承 BaseVendor）
封装该厂的：识别特征、查询码构造规则、接口调用、PDF直链解析。
"""
from __future__ import annotations
import re
import requests
from base_vendor import (BaseVendor, QueryResult, make_session,
                         STATUS_OK, STATUS_NOT_FOUND, STATUS_ERROR)
VENDOR_NAME = "江苏永钢集团"
API = "https://esale.yong-gang.com/prod-api/mps/qrCode/view"
PAGE = "https://esale.yong-gang.com/signage?code={code}"
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://esale.yong-gang.com/",
}
# 批号：1位字母(产品类型) + 11位数字
BATCH_RE = re.compile(r"^[A-Z]\d{11}$")
# 扫码原始串中提取批号（可能前后带重量等数字尾巴）
_BATCH_IN_TEXT = re.compile(r"([A-Z]\d{11})")
# 发货码特征：永钢发货码通常以 FH / F 开头，或长度与查询码不同
_SHIP_PREFIXES = ("FH", "FHW", "SHIP")
class YonggangVendor(BaseVendor):
    VENDOR_NAME = VENDOR_NAME
    BATCH_RE = BATCH_RE
    API = API
    HEADERS = _HEADERS
    # ---------------- 识别 ----------------
    def match(self, tags) -> bool:
        for t in tags or []:
            mfr = str(t.get("manufacturer") or "") + str(t.get("brand") or "")
            up = mfr.upper()
            if "永钢" in mfr or "YONGGANG" in up or "联峰" in mfr:
                return True
        return False
    # ---------------- 查询码构造 ----------------
    def build_query_code(self, batch_no, bundle_no=None, **kwargs):
        """
        ⭐核心规则：正确查询码 = 轧制批号(原样) + 件号补足3位。
        扫码得到的原始串常带重量数字尾巴，不可直接用；以 OCR 的批号+件号重组最稳。
        """
        if not batch_no:
            return None
        batch = str(batch_no).strip().upper().replace(" ", "")
        # 完整查询码必须是 12 位批号 + 3 位数字件号。
        if len(batch) == 15:
            return batch if re.fullmatch(r"[A-Z]\d{14}", batch) else None
        if not BATCH_RE.fullmatch(batch) or bundle_no is None:
            return None
        bundle_raw = str(bundle_no).strip()
        if not re.fullmatch(r"\d{1,3}", bundle_raw):
            return None
        return f"{batch}{bundle_raw.zfill(3)}"
    # ---------------- 多码识别（P2-10）----------------
    def detect_code_kind(self, text: str) -> str:
        """区分查询码与发货码，避免误用发货码查询。"""
        if not text:
            return "unknown"
        t = str(text).strip().upper()
        for p in _SHIP_PREFIXES:
            if t.startswith(p):
                return "ship"
        if _BATCH_IN_TEXT.match(t) or BATCH_RE.match(t[:12]):
            return "query"
        return "unknown"
    def parse_qr_text(self, text: str):
        """从扫码原始串中提取 (批号, 件号)。用于与 OCR 结果互验（P1-7）。"""
        if not text:
            return None, None
        t = str(text).strip().upper()
        m = _BATCH_IN_TEXT.search(t)
        if not m:
            return None, None
        batch = m.group(1)
        tail = t[m.end():]
        digits = re.sub(r"\D", "", tail)
        bundle = digits[:3] if len(digits) >= 3 else (digits or None)
        return batch, bundle
    # ---------------- 接口 ----------------
    def get_pdf_url(self, query_code, session=None) -> QueryResult:
        """调接口拿 PDF 直链。返回 QueryResult，区分 无数据 / 接口异常。"""
        s = session or make_session(headers=_HEADERS)
        try:
            r = s.get(API, params={"labelNo": query_code},
                      headers=_HEADERS, timeout=30)
        except requests.RequestException as e:
            return QueryResult(STATUS_ERROR, message=f"网络异常: {e}")
        if r.status_code != 200:
            return QueryResult(STATUS_ERROR,
                               message=f"HTTP {r.status_code}",
                               raw=r.text[:300])
        try:
            j = r.json()
        except ValueError:
            return QueryResult(STATUS_ERROR, message="响应非JSON",
                               raw=r.text[:300])
        data = j.get("data")
        if j.get("code") == 200 and data:
            return QueryResult(STATUS_OK, url=data, message=j.get("msg", ""), raw=j)
        msg = str(j.get("msg") or "")
        # 明确"未查找到相关质保书" → 确实无数据，不是异常
        if "未查找到" in msg or "不存在" in msg or (j.get("code") == 200 and not data):
            return QueryResult(STATUS_NOT_FOUND, message=msg or "无数据", raw=j)
        return QueryResult(STATUS_ERROR, message=msg or f"code={j.get('code')}", raw=j)
# ---------------- 模块级兼容接口（旧调用方式仍可用）----------------
_default = YonggangVendor()
def match(tags):
    return _default.match(tags)
def build_query_code(batch_no, bundle_no=None, **kw):
    return _default.build_query_code(batch_no, bundle_no, **kw)
def get_pdf_url(query_code, session=None):
    """兼容旧签名：返回 url 或 None（新代码请用 YonggangVendor().get_pdf_url 拿 QueryResult）"""
    res = _default.get_pdf_url(query_code, session)
    return res.url if res.ok else None
def download_pdf(pdf_url, save_path, session=None):
    return _default.download_pdf(pdf_url, save_path, session, headers=_HEADERS)
VENDOR = _default