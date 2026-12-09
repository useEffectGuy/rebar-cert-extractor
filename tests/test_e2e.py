"""离线回归与显式 live 验证。默认不访问大模型、钢厂接口或外部 PDF。"""
from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
FIX = os.path.join(HERE, "fixtures")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import base_vendor as bv
import decode_qr
import extract
import ocr_tag
import tag_validator as tv
import vendor_registry as registry
import vendor_yonggang as yg


def _load_expected():
    path = os.path.join(FIX, "expected.json")
    if not os.path.exists(path):
        import make_fixtures
        return make_fixtures.build()
    with open(path, encoding="utf-8") as file:
        return json.load(file)


EXPECTED = _load_expected()
VALID_CODE = "B52611023003224"


class FakeVendor(yg.YonggangVendor):
    """保留永钢码制，模拟接口与 PDF 下载。"""

    def __init__(self):
        self.calls = 0
        self.downloads = 0

    def get_pdf_url(self, query_code, session=None):
        self.calls += 1
        return bv.QueryResult(bv.STATUS_OK, url=f"https://example.test/{query_code}.pdf")

    def download_pdf(self, pdf_url, save_path, session=None, headers=None):
        self.downloads += 1
        content = b"%PDF-1.7\n" + b"offline-test" * 20
        with open(save_path, "wb") as file:
            file.write(content)
        return len(content)


def test_skill_frontmatter_valid():
    with open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8") as file:
        text = file.read()
    lines = text.splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields = dict(line.split(": ", 1) for line in lines[1:end])
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", fields["name"])
    assert fields["description"].strip()
    assert text[end + 1:].strip()


@pytest.mark.parametrize("batch,bundle,expect", [
    ("B52611023003", "224", "B52611023003224"),
    ("B52611119001", "117", "B52611119001117"),
    ("X32611056007", "010", "X32611056007010"),
    ("X32611056007", "10", "X32611056007010"),
    ("X32610037006", "019", "X32610037006019"),
    ("B62611034008", "241", "B62611034008241"),
    ("b52611023003", "224", "B52611023003224"),
    ("B52611023003224", None, "B52611023003224"),
])
def test_build_query_code(batch, bundle, expect):
    assert yg.build_query_code(batch, bundle) == expect


@pytest.mark.parametrize("batch,bundle", [
    (None, "224"),
    ("B52611023003", None),
    ("bad", "224"),
    ("B52611023003", ""),
    ("B52611023003", "12A"),
    ("B52611023003", "1234"),
    ("B52611023003ABC", None),
    ("B52611023003224X", None),
])
def test_build_query_code_rejects_invalid(batch, bundle):
    assert yg.build_query_code(batch, bundle) is None


def test_normalize_batch_ocr_fix():
    batch, fixed = tv.normalize_batch("B52611O23OO3")
    assert batch == "B52611023003" and fixed is True


def test_normalize_batch_valid_untouched():
    batch, fixed = tv.normalize_batch("B52611023003")
    assert batch == "B52611023003" and fixed is False


@pytest.mark.parametrize("raw,expect", [
    ("10", "010"), ("224", "224"), (10, "010"),
    ("", None), ("abc", None), ("第10件", None), ("1234", None),
])
def test_normalize_bundle(raw, expect):
    assert tv.normalize_bundle(raw)[0] == expect


def test_normalize_size():
    assert tv.normalize_size("20mm×9m")[0] == "20mmX9m"
    assert tv.normalize_size("20 mm X 9 m")[0] == "20mmX9m"
    assert tv.normalize_size("12mm*9m")[0] == "12mmX9m"


def test_validate_tag_ok():
    result = tv.validate_tag({
        "batch_no": "B52611023003", "bundle_no": "224",
        "grade": "HRB400E", "size": "20mmX9m",
    })
    assert result["valid"] is True
    assert result["bundle_no"] == "224"


def test_validate_tag_rejects_invalid_bundle():
    result = tv.validate_tag({"batch_no": "B52611023003", "bundle_no": "第10件"})
    assert result["valid"] is False
    assert any("件号格式异常" in issue for issue in result["issues"])


def test_cross_check_prefix_vs_grade():
    result = tv.validate_tag({
        "batch_no": "X32611056007", "bundle_no": "010",
        "grade": "HRB400E", "size": "12mmX9m",
    })
    assert any("矛盾" in issue for issue in result["issues"])


def test_safe_name_illegal_chars():
    name = extract._safe_name({
        "grade": "HRB400/400E", "size": "20mmX9m",
        "batch_no": "B52611023003", "bundle_no": "224",
    }, VALID_CODE)
    for char in '\\/:*?"<>|':
        assert char not in name
    assert VALID_CODE in name


def test_safe_name_truncate():
    name = extract._safe_name({
        "grade": "H" * 300, "size": "20mmX9m",
        "batch_no": "B52611023003", "bundle_no": "224",
    }, VALID_CODE)
    assert len(name) <= 120
    assert name.endswith(VALID_CODE)


@pytest.mark.parametrize("rel,meta", list(EXPECTED.items()))
def test_qr_decode_synthetic(rel, meta):
    path = os.path.join(FIX, rel)
    assert os.path.isfile(path), f"样本缺失: {rel}"
    items = decode_qr.decode_all(path)
    texts = [item["text"] for item in items]
    assert items, f"{rel} 未解出任何二维码"
    assert any(meta["query_code"] in text or meta["batch_no"] in text for text in texts), (
        f"{rel} 未解出期望码 {meta['query_code']}，实际 {texts}")


def test_cross_check_qr_overrides_single_ocr():
    tags = [{"batch_no": "B52611023004", "bundle_no": "224"}]
    qr = [{"text": VALID_CODE, "center": (10, 10), "position": "left"}]
    merged, warnings = decode_qr.cross_check(qr, tags, yg.VENDOR)
    assert merged[0]["batch_no"] == "B52611023003"
    assert any("冲突" in warning for warning in warnings)


def test_cross_check_out_of_order_multi_tags():
    tags = [
        {"batch_no": "B52611023003", "bundle_no": "224"},
        {"batch_no": "X32611056007", "bundle_no": "010"},
    ]
    qr = [
        {"text": "X32611056007010", "center": (10, 10)},
        {"text": VALID_CODE, "center": (20, 20)},
    ]
    merged, _ = decode_qr.cross_check(qr, tags, yg.VENDOR)
    assert merged[0]["qr_text"] == VALID_CODE
    assert merged[1]["qr_text"] == "X32611056007010"
    assert not any(tag.get("requires_review") for tag in merged)


def test_cross_check_ambiguous_multi_tags_fail_closed():
    tags = [
        {"batch_no": "B52611023003", "bundle_no": "224"},
        {"batch_no": "B52611119001", "bundle_no": "117"},
    ]
    original = [tag["batch_no"] for tag in tags]
    qr = [
        {"text": "X32611056007010", "center": (10, 10)},
        {"text": "B62611034008241", "center": (20, 20)},
    ]
    merged, warnings = decode_qr.cross_check(qr, tags, yg.VENDOR)
    assert [tag["batch_no"] for tag in merged] == original
    assert all(tag["requires_review"] and not tag["valid"] for tag in merged)
    assert any("人工复核" in warning for warning in warnings)


def test_cross_check_ignore_ship_code():
    tags = [{"batch_no": "B52611023003", "bundle_no": "224"}]
    qr = [{"text": "FH2024123456", "center": (900, 500), "position": "right"}]
    merged, warnings = decode_qr.cross_check(qr, tags, yg.VENDOR)
    assert merged[0]["batch_no"] == "B52611023003"
    assert any("发货码" in warning for warning in warnings)


def test_retry_merge_uses_identity_not_order():
    first = [
        {"batch_no": "B52611023003", "bundle_no": "224"},
        {"batch_no": "X32611056007", "bundle_no": "010"},
    ]
    second = [
        {"batch_no": "X32611056007", "bundle_no": "11"},
        {"batch_no": "B52611023003", "bundle_no": "225"},
    ]
    merged = ocr_tag._merge_retry_tags(first, second)
    assert merged[0]["bundle_no"] == "225"
    assert merged[1]["bundle_no"] == "11"
    assert not any(tag.get("requires_review") for tag in merged)


def test_retry_merge_ambiguous_marks_review():
    first = [
        {"batch_no": "B52611023003", "bundle_no": "224"},
        {"batch_no": "X32611056007", "bundle_no": "010"},
    ]
    second = [
        {"batch_no": "B62611034008", "bundle_no": "241"},
        {"batch_no": "X32610037006", "bundle_no": "019"},
    ]
    merged = ocr_tag._merge_retry_tags(first, second)
    assert all(tag["requires_review"] for tag in merged)


def test_pdf_validate_reject_html():
    html = b"<html><body>404 Not Found</body></html>" * 10
    assert bv.is_valid_pdf(html, "text/html") is False


def test_pdf_validate_accept_header():
    pdf = b"%PDF-1.7\n" + b"0" * 200
    assert bv.is_valid_pdf(pdf, "application/pdf") is True


def test_download_pdf_rejects_html(tmp_path):
    class FakeResponse:
        headers = {"content-type": "text/html"}
        content = b"<html>error</html>" * 20

        def raise_for_status(self):
            pass

    class FakeSession:
        def get(self, *args, **kwargs):
            return FakeResponse()

    with pytest.raises(ValueError):
        yg.YonggangVendor().download_pdf(
            "https://example.test/error", str(tmp_path / "a.pdf"), session=FakeSession())


def test_unique_path_reservation_is_thread_safe(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as executor:
        paths = list(executor.map(lambda _: extract._unique_path(str(tmp_path), "same"), range(20)))
    assert len(set(paths)) == 20
    assert all(os.path.exists(path) for path in paths)


def test_resume_store_concurrent_atomic_writes(tmp_path):
    store = extract.ResumeStore(str(tmp_path), enabled=True)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(
            lambda index: store.mark(f"CODE{index}", {"本地文件": f"{index}.pdf"}), range(30)))
    loaded = extract.ResumeStore(str(tmp_path), enabled=True)
    assert len(loaded.data) == 30
    with open(store.path, encoding="utf-8") as file:
        assert len(json.load(file)) == 30


def test_same_code_downloads_once_under_concurrency(tmp_path):
    vendor = FakeVendor()
    store = extract.ResumeStore(str(tmp_path), enabled=False)
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(
            lambda _: extract._fetch_and_save(vendor, VALID_CODE, "same", str(tmp_path), None, store),
            range(6)))
    assert vendor.calls == 1
    assert vendor.downloads == 1
    assert all(record["状态"].startswith("成功") for record in results)
    assert len(list(tmp_path.glob("*.pdf"))) == 1


def test_process_codes_normalizes_dedups_and_keeps_failures(tmp_path):
    vendor = FakeVendor()
    results = extract.process_codes(
        [VALID_CODE, VALID_CODE.lower(), "invalid"], vendor, str(tmp_path), workers=3)
    assert vendor.calls == 1
    assert len(results) == 2
    assert any(record["状态"] == "查询码格式异常" for record in results)


def test_offline_full_pipeline_with_mocks(tmp_path, monkeypatch):
    vendor = FakeVendor()
    tag = {
        "manufacturer": "江苏永钢集团有限公司",
        "batch_no": "B52611023003", "bundle_no": "224",
        "grade": "HRB400E", "size": "20mmX9m", "issues": [], "valid": True,
    }
    monkeypatch.setattr(extract, "_analyze_image", lambda *args, **kwargs: ([tag], vendor, []))
    resume = extract.ResumeStore(str(tmp_path), enabled=True)
    results = extract.process_image("fake.jpg", str(tmp_path), resume=resume)
    assert results[0]["状态"] == "成功"
    assert os.path.isfile(results[0]["本地文件"])
    extract.write_summary(results, str(tmp_path))
    with open(os.path.join(tmp_path, "_汇总.json"), encoding="utf-8") as file:
        assert json.load(file)[0]["查询码"] == VALID_CODE


def test_invalid_tag_enters_failure_results(tmp_path, monkeypatch):
    tag = {"batch_no": "B52611023003", "bundle_no": None, "issues": ["缺少件号"]}
    monkeypatch.setattr(extract, "_analyze_image", lambda *args, **kwargs: ([tag], yg.VENDOR, []))
    results = extract.process_image("fake.jpg", str(tmp_path))
    assert results[0]["状态"] == "字段校验失败"
    assert "缺少件号" in results[0]["失败原因"]


def test_unknown_vendor_does_not_default_to_yonggang(monkeypatch):
    monkeypatch.setattr(extract.ocr_tag, "read_tags", lambda _: [{
        "manufacturer": "未知钢厂", "batch_no": "B52611023003", "bundle_no": "224",
    }])

    def qr_must_not_run(_):
        raise AssertionError("厂商未知时不应执行厂商专属二维码解析")

    monkeypatch.setattr(extract.decode_qr, "decode_all", qr_must_not_run)
    tags, vendor, warnings = extract._analyze_image("fake.jpg")
    assert tags and vendor is None
    assert any("--vendor" in warning for warning in warnings)


def test_find_vendor_explicit():
    assert registry.find_vendor("yonggang", extract.VENDORS) is not None
    assert registry.find_vendor("江苏永钢集团", extract.VENDORS) is not None
    assert registry.find_vendor("unknown", extract.VENDORS) is None


def test_main_manual_codes_execute_once_with_folder_input(tmp_path, monkeypatch):
    input_dir = tmp_path / "images"
    input_dir.mkdir()
    (input_dir / "a.jpg").write_bytes(b"a")
    (input_dir / "b.jpg").write_bytes(b"b")
    calls = []

    def fake_process_codes(codes, vendor, outdir, **kwargs):
        calls.append(list(codes))
        return [{"查询码": codes[0], "状态": "成功"}]

    monkeypatch.setattr(extract, "process_codes", fake_process_codes)
    monkeypatch.setattr(extract, "write_summary", lambda *args, **kwargs: None)
    result = extract.main([
        str(input_dir), "--codes", f"{VALID_CODE},{VALID_CODE}",
        "--vendor", "yonggang", "--outdir", str(tmp_path / "out"),
    ])
    assert result == 0
    assert calls == [[VALID_CODE, VALID_CODE]]


def test_main_manual_codes_require_vendor(tmp_path):
    result = extract.main(["--codes", VALID_CODE, "--outdir", str(tmp_path)])
    assert result == 2


def test_probe_redacts_common_credentials():
    import probe_api

    raw = '{"token": "abc", "password": "def"} https://x.test/?api_key=xyz&ok=1'
    redacted = probe_api._redact_text(raw)
    assert "abc" not in redacted
    assert "def" not in redacted
    assert "xyz" not in redacted
    assert "ok=1" in redacted


def test_csv_fallback_writes_failure_list(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def without_openpyxl(name, *args, **kwargs):
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("forced offline fallback")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_openpyxl)
    extract.write_summary([{"查询码": "bad", "状态": "字段校验失败", "失败原因": "缺少件号"}], str(tmp_path))
    assert (tmp_path / "质保书汇总.csv").is_file()
    assert (tmp_path / "质保书失败清单.csv").is_file()


@pytest.mark.live
def test_real_images_ocr_api_and_pdf(tmp_path):
    """仅显式 `pytest -m live` 运行；真实覆盖 OCR、官方接口和 PDF 下载。"""
    real_dir = os.path.join(FIX, "real")
    expected_path = os.path.join(FIX, "expected_real.json")
    if not os.path.isdir(real_dir) or not os.path.exists(expected_path):
        pytest.skip("未提供真实吊牌照片及期望值")
    with open(expected_path, encoding="utf-8") as file:
        expected = json.load(file)
    if not expected:
        pytest.skip("expected_real.json 为空，未声称真实链路已验证")
    ok, _, tip = ocr_tag.check_env(strict=False)
    if not ok:
        pytest.skip(tip)

    for index, (relative, meta) in enumerate(expected.items()):
        path = os.path.join(real_dir, relative)
        assert os.path.isfile(path), f"真实样本缺失: {relative}"
        tags = ocr_tag.read_tags(path)
        codes = [yg.build_query_code(tag.get("batch_no"), tag.get("bundle_no")) for tag in tags]
        expected_code = meta["query_code"]
        assert expected_code in codes, f"{relative} 期望 {expected_code}，实际 {codes}"
        result = yg.VENDOR.get_pdf_url(expected_code)
        assert result.ok, f"官方接口未返回 PDF: {result.message}"
        output = tmp_path / f"real_{index}.pdf"
        size = yg.VENDOR.download_pdf(result.url, str(output))
        assert size > 100
        assert bv.is_valid_pdf(output.read_bytes())
