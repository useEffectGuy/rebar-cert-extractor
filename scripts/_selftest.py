"""
基准自测：用本次任务已知的真实数据，验证厂商适配器的两个核心逻辑：
1) build_query_code 能否从(批号,件号)重组出正确查询码
2) get_pdf_url 能否拿到 PDF 直链
不依赖 OCR/解码，纯测规则与接口，快速可复现。
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vendor_yonggang as yg
# 本次任务的真实样本：(批号, 件号OCR显示, 期望正确查询码)
CASES = [
    ("B52611023003", "224", "B52611023003224"),
    ("B52611119001", "117", "B52611119001117"),
    ("X32611056007", "010", "X32611056007010"),   # 件号补零到3位
    ("X32610037006", "019", "X32610037006019"),
    ("B62611034008", "241", "B62611034008241"),
]
print("== 测试1：查询码重组规则 ==")
rule_ok = 0
for batch, bundle, expect in CASES:
    got = yg.build_query_code(batch, bundle)
    flag = "✅" if got == expect else "❌"
    rule_ok += (got == expect)
    print(f"  {flag} ({batch},{bundle}) -> {got}  期望 {expect}")
print(f"  规则通过率 {rule_ok}/{len(CASES)}")
print("\n== 测试2：接口取PDF直链（抽样前2个）==")
api_ok = 0
for batch, bundle, _ in CASES[:2]:
    qc = yg.build_query_code(batch, bundle)
    url = yg.get_pdf_url(qc)
    flag = "✅" if url and url.endswith(".pdf") else "❌"
    api_ok += bool(url)
    print(f"  {flag} {qc} -> {url}")
print(f"  接口成功率 {api_ok}/2")
print("\n结论:", "全部通过 🎉" if rule_ok == len(CASES) and api_ok == 2 else "存在失败项，需检查")