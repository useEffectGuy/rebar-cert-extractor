"""
钢厂适配器抽象基类（P2-9）
新增钢厂只需继承 BaseVendor 并实现三个方法，然后在 vendor_registry 中注册即可，
不必再"复制文件改三处"（易漏改）。
子类必须提供：
    VENDOR_NAME   : 厂商中文名
    match(tags)   : 依据 OCR 字段判断是否本厂
    build_query_code(batch_no, bundle_no, **kw) : 由批号+件号重组查询码
    get_pdf_url(query_code, session) : 调接口拿 PDF 直链
可选覆盖：
    detect_code_kind(text) : 区分"查询码/发货码"（P2-10）
    parse_qr_text(text)    : 从扫码原始串中提取有效信息（P1-7）
"""
from __future__ import annotations
import re
import requests
from requests.adapters import HTTPAdapter
try:  # urllib3 2.x 与 1.x 的 Retry 位置不同，做兼容
    from urllib3.util.retry import Retry
except Exception:  # pragma: no cover
    from requests.packages.urllib3.util.retry import Retry
# ----------------------------------------------------------------------------
# 统一的 HTTP 会话（P0-3 重试退避）
# ----------------------------------------------------------------------------
DEFAULT_RETRY_STATUS = (429, 500, 502, 503, 504)
def make_session(total=3, backoff=1.0, status_forcelist=DEFAULT_RETRY_STATUS,
                 pool_maxsize=16, headers=None) -> requests.Session:
    """构造带自动重试的 Session。
    网络抖动（连接错误/超时/5xx/429）会自动重试，避免被误判成"无质保书"。
    """
    s = requests.Session()
    retry = Retry(
        total=total,
        connect=total,
        read=total,
        backoff_factor=backoff,
        status_forcelist=status_forcelist,
        allowed_methods=frozenset(["GET", "POST", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool_maxsize,
                          pool_maxsize=pool_maxsize)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    if headers:
        s.headers.update(headers)
    return s
# ----------------------------------------------------------------------------
# 查询结果状态：区分"接口异常"与"确实无数据"（P0-3）
# ----------------------------------------------------------------------------
STATUS_OK = "ok"            # 拿到 PDF 直链
STATUS_NOT_FOUND = "not_found"  # 接口正常，但该查询码无质保书
STATUS_ERROR = "error"      # 网络/接口异常，可重试
class QueryResult:
    """接口查询结果对象，替代裸 None，避免"异常"与"无数据"混淆。"""
    __slots__ = ("status", "url", "message", "raw")
    def __init__(self, status, url=None, message="", raw=None):
        self.status = status
        self.url = url
        self.message = message
        self.raw = raw
    @property
    def ok(self):
        return self.status == STATUS_OK and bool(self.url)
    @property
    def retryable(self):
        return self.status == STATUS_ERROR
    def __bool__(self):
        return self.ok
    def __repr__(self):
        return f"<QueryResult {self.status} url={self.url!r} msg={self.message!r}>"
# ----------------------------------------------------------------------------
# 基类
# ----------------------------------------------------------------------------
class BaseVendor:
    VENDOR_NAME = "未命名钢厂"
    # 查询码/批号通用正则，子类可覆盖
    BATCH_RE = re.compile(r"^[A-Z]\d{11}$")
    SIZE_RE = re.compile(r"^\d+(\.\d+)?\s*mm\s*[xX×]\s*\d+(\.\d+)?\s*m$", re.I)
    # ---- 必须实现 ----
    def match(self, tags) -> bool:
        raise NotImplementedError
    def build_query_code(self, batch_no, bundle_no=None, **kwargs):
        raise NotImplementedError
    def get_pdf_url(self, query_code, session=None) -> QueryResult:
        raise NotImplementedError
    # ---- 可选覆盖 ----
    def detect_code_kind(self, text: str) -> str:
        """判断扫码串是"查询码"还是"发货码"。默认都当查询码。"""
        return "query"
    def parse_qr_text(self, text: str):
        """从扫码原始串解析出 (batch_no, bundle_no)；解析不出返回 (None, None)。"""
        return None, None
    def validate_batch(self, batch_no) -> bool:
        return bool(batch_no) and bool(self.BATCH_RE.match(str(batch_no).strip().upper()))
    def validate_size(self, size) -> bool:
        if not size:
            return False
        s = str(size).replace(" ", "")
        return bool(self.SIZE_RE.match(s))
    # ---- 通用下载（P0-4 PDF 有效性校验）----
    def download_pdf(self, pdf_url, save_path, session=None, headers=None) -> int:
        """下载并校验 PDF。返回字节数；非 PDF 抛 ValueError。"""
        s = session or make_session()
        r = s.get(pdf_url, headers=headers or {}, timeout=90)
        r.raise_for_status()
        content = r.content
        ctype = (r.headers.get("content-type") or "").lower()
        if not is_valid_pdf(content, ctype):
            raise ValueError(
                f"下载内容不是有效PDF (content-type={ctype or '空'}, "
                f"头部={content[:8]!r}, {len(content)}B)"
            )
        import os
        os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
        with open(save_path, "wb") as f:
            f.write(content)
        return len(content)
def is_valid_pdf(content: bytes, content_type: str = "") -> bool:
    """PDF 有效性判断：文件头 %PDF- 为硬标准，content-type 作辅助。"""
    if not content or len(content) < 100:
        return False
    if content[:5] == b"%PDF-":
        return True
    # 极少数服务端返回带 BOM/空白前缀
    if content[:1024].find(b"%PDF-") != -1:
        return True
    return False