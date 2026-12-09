"""
接口逆向辅助（增强版 P2-11）
当新增钢厂、不知道质保书查询接口的真实参数名时使用。
经验：直接猜参数名(code/materialNo/batchNo...)往往全失败，
      用 Playwright 打开厂商查询页、监听 network 才能抓到真实请求。
本次增强：同时记录【请求头、请求体、POST参数、响应头、响应体】，而不只是响应体。
无 playwright 浏览器内核时，回退到系统 Edge/Chrome。
用法：
    python probe_api.py "<含查询码的页面URL>" [关键字过滤,默认 prod-api] [--out 结果json]
输出：捕获到的请求/响应完整信息，人工从中识别接口与参数名。
"""
from __future__ import annotations
import json
import os
import re
import sys
# 常见敏感头与正文凭据脱敏；输出仍可能含业务数据，分享前必须人工检查。
_SKIP_HEADERS = {
    "cookie", "authorization", "set-cookie", "proxy-authorization", "x-api-key",
}
_SENSITIVE_NAMES = r"(?:access_?token|refresh_?token|token|password|passwd|secret|api_?key|signature|x-amz-signature)"
def find_browser():
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expanduser(r"~\AppData\Local\Google\Chrome\Application\chrome.exe"),
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return None
def _clean_headers(h: dict) -> dict:
    return {k: v for k, v in (h or {}).items() if k.lower() not in _SKIP_HEADERS}


def _redact_text(value):
    """脱敏常见 JSON、表单和 URL 凭据；不承诺识别所有业务敏感信息。"""
    if value is None:
        return None
    text = str(value)
    json_pattern = re.compile(r'("?' + _SENSITIVE_NAMES + r'"?\s*[:=]\s*")[^"]*(")', re.I)
    text = json_pattern.sub(r"\1***\2", text)
    query_pattern = re.compile(r"((?:^|[?&])" + _SENSITIVE_NAMES + r"=)[^&\s]+", re.I)
    return query_pattern.sub(r"\1***", text)


def probe(page_url, keyword="prod-api", out_json=None, wait_ms=10000):
    from playwright.sync_api import sync_playwright

    captured = []
    exe = find_browser()
    with sync_playwright() as p:
        launch_kw = {"headless": True}
        if exe:
            launch_kw["executable_path"] = exe  # 复用系统浏览器，免下载内核
        b = p.chromium.launch(**launch_kw)
        ctx = b.new_context()
        pg = ctx.new_page()
        def on_request(req):
            if keyword in req.url:
                captured.append({
                    "type": "request",
                    "method": req.method,
                    "url": _redact_text(req.url),
                    "headers": _clean_headers(req.headers),
                    "post_data": _redact_text(req.post_data),
                })
        def on_response(r):
            if keyword in r.url:
                try:
                    body = r.text()[:2000]
                except Exception:
                    body = "<binary>"
                captured.append({
                    "type": "response",
                    "status": r.status,
                    "url": _redact_text(r.url),
                    "headers": _clean_headers(r.headers),
                    "body": _redact_text(body),
                })
        pg.on("request", on_request)
        pg.on("response", on_response)
        try:
            pg.goto(page_url, timeout=60000, wait_until="load")
        except Exception as e:
            print("goto warn:", e)
        pg.wait_for_timeout(wait_ms)
        b.close()
    # 打印
    for item in captured:
        if item["type"] == "request":
            print(f"\n>>> REQUEST [{item['method']}] {item['url']}")
            print(f"    headers: {json.dumps(item['headers'], ensure_ascii=False)[:400]}")
            if item.get("post_data"):
                print(f"    post_data: {str(item['post_data'])[:400]}")
        else:
            print(f"\n<<< RESPONSE [{item['status']}] {item['url']}")
            print(f"    {str(item.get('body', '')).replace(chr(10), ' ')[:400]}")
    if out_json:
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(captured, f, ensure_ascii=False, indent=2)
        print(f"\n已保存完整抓包: {out_json}")
    return captured
if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    url = args[0]
    kw = args[1] if len(args) > 1 else "prod-api"
    out = None
    if "--out" in sys.argv:
        out = sys.argv[sys.argv.index("--out") + 1]
    probe(url, kw, out_json=out)