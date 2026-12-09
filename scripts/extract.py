"""
钢筋质保书提取主入口。

图片模式：
    python scripts/extract.py <图片路径或文件夹> [--vendor yonggang]
手动查询码模式：
    python scripts/extract.py --codes <查询码,查询码> --vendor yonggang

流程：OCR/二维码互验 -> 厂商确认 -> 严格构造查询码 -> 查询并下载 PDF -> 汇总。
未知厂商、字段非法和多吊牌配对歧义均进入失败清单，不猜测、不自动下载。
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import decode_qr
import ocr_tag
from base_vendor import STATUS_ERROR, STATUS_NOT_FOUND, make_session
from vendor_registry import discover_vendors, find_vendor, pick_vendor, vendor_key

log = logging.getLogger("rebar.extract")
VENDORS = discover_vendors()
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _safe_name(tag, query_code=None, max_len=120):
    """生成安全文件名，过滤非法字符并保留查询码后缀。"""
    grade = tag.get("grade") or "未知牌号"
    size = (tag.get("size") or "").replace(" ", "").replace("×", "x").replace("X", "x")
    batch = tag.get("batch_no") or "无批号"
    bundle = str(tag.get("bundle_no") or "")
    parts = [str(grade), str(size), f"批号{batch}", f"件号{bundle}"]
    name = "-".join(part for part in parts if part)
    if query_code:
        name = f"{name}-{query_code}"
    name = _ILLEGAL.sub("_", name).strip(" .")
    if len(name) > max_len:
        name = name[-max_len:]
    return name or "未命名"


def _unique_path(outdir, base, ext=".pdf"):
    """用独占创建预留输出路径，避免并发任务选中同一文件名。"""
    os.makedirs(outdir, exist_ok=True)
    index = 1
    while True:
        suffix = "" if index == 1 else f"({index})"
        path = os.path.join(outdir, f"{base}{suffix}{ext}")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            index += 1
            continue
        os.close(fd)
        return path


class ResumeStore:
    """线程安全的本次运行去重与可选持久化续传。"""

    def __init__(self, outdir, enabled=True):
        self.outdir = outdir
        self.path = os.path.join(outdir, "_done.json")
        self.enabled = enabled
        self.data = {}
        self._lock = threading.RLock()
        self._code_locks = {}
        if enabled and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as file:
                    loaded = json.load(file)
                self.data = loaded if isinstance(loaded, dict) else {}
                log.info("断点续传：已加载 %d 条历史成功记录", len(self.data))
            except Exception as exc:
                log.warning("读取断点文件失败，本次重新处理: %s", exc)
                self.data = {}

    def code_lock(self, code):
        """同一查询码串行执行，防止并发重复查询和下载。"""
        with self._lock:
            return self._code_locks.setdefault(code, threading.Lock())

    def done(self, code):
        # 即使关闭历史续传，本次运行内仍然去重。
        with self._lock:
            return code in self.data

    def get(self, code):
        with self._lock:
            return dict(self.data.get(code) or {})

    def mark(self, code, info):
        with self._lock:
            self.data[code] = dict(info)
            if not self.enabled:
                return
            os.makedirs(self.outdir, exist_ok=True)
            temp_path = None
            try:
                fd, temp_path = tempfile.mkstemp(prefix="_done_", suffix=".json", dir=self.outdir)
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    json.dump(self.data, file, ensure_ascii=False, indent=2)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temp_path, self.path)
            except Exception as exc:
                log.warning("写断点文件失败: %s", exc)
            finally:
                if temp_path and os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass


def _tag_fields(tag):
    if not tag:
        return {}
    return {
        "厂家": tag.get("manufacturer") or "",
        "牌号": tag.get("grade") or "",
        "规格": tag.get("size") or "",
        "批号": tag.get("batch_no") or "",
        "件号": tag.get("bundle_no") or "",
        "生产日期": tag.get("producing_date") or "",
        "重量": tag.get("weight") or "",
        "校验提示": "; ".join(tag.get("issues") or []),
    }


def _failure(desc, status, reason, code="", tag=None):
    record = {
        "查询码": code,
        "规格描述": desc,
        "状态": status,
        "失败原因": reason,
        "本地文件": "",
        "PDF地址": "",
        "文件大小": 0,
    }
    record.update(_tag_fields(tag))
    return record


def _analyze_image(img_path, use_qr=True, vendor=None):
    """读取图片并返回 tags、已确认 vendor 和告警；未知厂商不再默认永钢。"""
    warnings = []
    try:
        tags = ocr_tag.read_tags(img_path)
    except ocr_tag.OcrConfigError:
        raise
    except Exception as exc:
        tags = []
        warnings.append(f"OCR失败: {exc}")
        log.warning("[%s] OCR 失败: %s", os.path.basename(img_path), exc)

    if vendor is None and tags:
        vendor = pick_vendor(tags, VENDORS)
    if vendor is None:
        warnings.append("未能确认钢厂；请核对厂家或使用 --vendor 显式指定")
        return tags, None, warnings

    if use_qr:
        try:
            qr_items = decode_qr.decode_all(img_path)
            if qr_items:
                tags, cross_warnings = decode_qr.cross_check(qr_items, tags, vendor)
                warnings.extend(cross_warnings)
        except Exception as exc:
            warnings.append(f"二维码解码失败: {exc}")
            log.warning("[%s] 二维码解码失败: %s", os.path.basename(img_path), exc)
    return tags, vendor, warnings


def _fetch_and_save(vendor, code, desc, outdir, session=None, resume=None):
    """查询、下载和校验单个查询码；同码任务通过 code_lock 串行。"""
    resume = resume or ResumeStore(outdir, enabled=False)
    with resume.code_lock(code):
        record = {
            "查询码": code,
            "规格描述": desc,
            "状态": "",
            "本地文件": "",
            "PDF地址": "",
            "文件大小": 0,
            "失败原因": "",
            "重试次数": 0,
        }
        if resume.done(code):
            previous = resume.get(code)
            if previous.get("本地文件") and os.path.exists(previous["本地文件"]):
                record.update(previous)
                record["状态"] = "成功(续传跳过)"
                log.info("%s 已处理且文件存在，跳过", code)
                return record

        session = session or make_session()
        started = time.time()
        try:
            result = vendor.get_pdf_url(code, session=session)
        except Exception as exc:
            record.update({"状态": "接口异常", "失败原因": str(exc), "耗时秒": 0})
            return record
        record["重试次数"] = 1
        if result.status == STATUS_ERROR:
            log.warning("%s 接口异常(%s)，业务层再重试一次", code, result.message)
            time.sleep(1)
            try:
                result = vendor.get_pdf_url(code, session=session)
            except Exception as exc:
                record.update({
                    "状态": "接口异常",
                    "失败原因": str(exc),
                    "耗时秒": round(time.time() - started, 2),
                })
                return record
            record["重试次数"] = 2

        if result.ok:
            record["PDF地址"] = result.url
            file_path = None
            try:
                file_path = _unique_path(outdir, desc, ".pdf")
                size = vendor.download_pdf(result.url, file_path, session=session)
                record.update({"本地文件": file_path, "文件大小": size, "状态": "成功"})
                resume.mark(code, {
                    "查询码": code,
                    "规格描述": desc,
                    "本地文件": file_path,
                    "文件大小": size,
                    "PDF地址": result.url,
                    "状态": "成功",
                })
                log.info("%s -> %s (%s B)", code, os.path.basename(file_path), f"{size:,}")
            except Exception as exc:
                if file_path and os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except OSError:
                        pass
                record.update({"状态": "下载失败", "失败原因": str(exc)})
                log.error("%s 下载失败: %s", code, exc)
        elif result.status == STATUS_NOT_FOUND:
            record.update({"状态": "无质保书", "失败原因": result.message})
            log.warning("%s 无对应质保书 (%s)", code, result.message)
        else:
            record.update({"状态": "接口异常", "失败原因": result.message})
            log.error("%s 接口异常: %s", code, result.message)
        record["耗时秒"] = round(time.time() - started, 2)
        return record


def process_image(img_path, outdir, use_qr=True, resume=None, session=None, vendor=None):
    """处理一张图片；单图内串行，避免与外层图片线程池形成嵌套并发。"""
    log.info("处理图片: %s", img_path)
    resume = resume or ResumeStore(outdir, enabled=False)
    tags, vendor, warnings = _analyze_image(img_path, use_qr=use_qr, vendor=vendor)
    for warning in warnings:
        log.warning("%s", warning)

    if not tags:
        reason = "；".join(warnings) or "未识别到有效吊牌"
        status = "厂商未知" if vendor is None else "识别失败"
        return [_failure(os.path.basename(img_path), status, reason)]
    if vendor is None:
        return [
            _failure(os.path.basename(img_path), "厂商未知", "未能确认钢厂，请使用 --vendor", tag=tag)
            for tag in tags
        ]

    results = []
    jobs = []
    for tag in tags:
        if tag.get("requires_review"):
            results.append(_failure(
                os.path.basename(img_path), "待人工复核",
                tag.get("review_note") or "识别结果需要人工复核", tag=tag))
            continue
        query_code = vendor.build_query_code(tag.get("batch_no"), tag.get("bundle_no"))
        if not query_code:
            reason = "；".join(tag.get("issues") or []) or "批号或件号缺失、格式非法"
            results.append(_failure(
                os.path.basename(img_path), "字段校验失败", reason, tag=tag))
            continue
        jobs.append({
            "code": query_code,
            "desc": _safe_name(tag, query_code),
            "raw_tag": tag,
        })

    if jobs:
        session = session or make_session()
        for job in jobs:
            record = _fetch_and_save(
                vendor, job["code"], job["desc"], outdir, session=session, resume=resume)
            record.update(_tag_fields(job["raw_tag"]))
            results.append(record)
    return results


def process_codes(codes, vendor, outdir, resume=None, session=None, workers=1):
    """手动查询码只执行一次，规范化后去重，非法码进入失败清单。"""
    resume = resume or ResumeStore(outdir, enabled=False)
    results = []
    jobs = []
    seen = set()
    for raw_code in dict.fromkeys(str(code).strip() for code in codes if str(code).strip()):
        code = vendor.build_query_code(raw_code)
        if not code:
            results.append(_failure(f"手动码{raw_code}", "查询码格式异常", "查询码不符合厂商规则", raw_code))
            continue
        if code in seen:
            continue
        seen.add(code)
        jobs.append({"code": code, "desc": f"手动码{code}"})

    if workers > 1 and len(jobs) > 1:
        # 每个任务创建独立 Session，不跨线程共享 requests.Session。
        with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as executor:
            futures = {
                executor.submit(
                    _fetch_and_save, vendor, job["code"], job["desc"], outdir, None, resume
                ): job for job in jobs
            }
            for future in as_completed(futures):
                job = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(_failure(job["desc"], "处理异常", str(exc), job["code"]))
    else:
        session = session or make_session()
        for job in jobs:
            results.append(_fetch_and_save(
                vendor, job["code"], job["desc"], outdir, session=session, resume=resume))
    return results


SUMMARY_COLS = [
    "查询码", "厂家", "牌号", "规格", "批号", "件号", "生产日期", "重量",
    "状态", "本地文件", "文件大小", "PDF地址", "失败原因", "校验提示", "耗时秒",
]
FAIL_COLS = ["查询码", "规格描述", "状态", "失败原因", "PDF地址"]


def _is_success(record):
    return str(record.get("状态", "")).startswith("成功")


def write_summary(results, outdir, template=None):
    """输出 JSON 和 Excel；未安装 openpyxl 时输出完整 CSV 与失败 CSV。"""
    os.makedirs(outdir, exist_ok=True)
    json_path = os.path.join(outdir, "_汇总.json")
    with open(json_path, "w", encoding="utf-8") as file:
        json.dump(results, file, ensure_ascii=False, indent=2)
    failures = [record for record in results if not _is_success(record)]

    try:
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        if template:
            workbook = openpyxl.load_workbook(template)
            sheet = workbook.active
            headers = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
            if not any(headers):
                headers = list(SUMMARY_COLS)
                for column, name in enumerate(headers, 1):
                    sheet.cell(row=1, column=column, value=name)
            else:
                for name in SUMMARY_COLS:
                    if name not in headers:
                        headers.append(name)
                        sheet.cell(row=1, column=len(headers), value=name)
        else:
            workbook = openpyxl.Workbook()
            sheet = workbook.active
            sheet.title = "质保书清单"
            sheet.append(SUMMARY_COLS)
            headers = list(SUMMARY_COLS)

        header_map = {name: index + 1 for index, name in enumerate(headers) if name}
        header_fill = PatternFill("solid", fgColor="1F4E79")
        header_font = Font(color="FFFFFF", bold=True, name="微软雅黑")
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        for record in results:
            row = [""] * len(headers)
            for name in SUMMARY_COLS:
                value = record.get(name, "")
                if name == "本地文件" and value:
                    value = os.path.basename(str(value))
                row[header_map[name] - 1] = value
            sheet.append(row)
            if record.get("本地文件"):
                cell = sheet.cell(row=sheet.max_row, column=header_map["本地文件"])
                cell.hyperlink = "file:///" + str(record["本地文件"]).replace("\\", "/")
                cell.font = Font(color="0563C1", underline="single")

        widths = {
            "查询码": 18, "厂家": 18, "牌号": 10, "规格": 12, "批号": 15,
            "件号": 8, "生产日期": 12, "重量": 10, "状态": 14, "本地文件": 30,
            "文件大小": 10, "PDF地址": 40, "失败原因": 24, "校验提示": 30, "耗时秒": 8,
        }
        for name, width in widths.items():
            sheet.column_dimensions[get_column_letter(header_map[name])].width = width
        sheet.freeze_panes = "A2"

        if failures:
            if "失败清单" in workbook.sheetnames:
                failure_sheet = workbook["失败清单"]
            else:
                failure_sheet = workbook.create_sheet("失败清单")
                failure_sheet.append(FAIL_COLS)
                for cell in failure_sheet[1]:
                    cell.fill = PatternFill("solid", fgColor="C00000")
                    cell.font = header_font
            for record in failures:
                failure_sheet.append([record.get(column, "") for column in FAIL_COLS])
            for column, width in zip("ABCDE", [18, 30, 14, 40, 40]):
                failure_sheet.column_dimensions[column].width = width

        output_path = os.path.join(outdir, "质保书汇总.xlsx")
        try:
            workbook.save(output_path)
        except PermissionError:
            output_path = os.path.join(outdir, "质保书汇总_v2.xlsx")
            workbook.save(output_path)
        log.info("已生成 %s", os.path.basename(output_path))
    except ImportError:
        csv_path = os.path.join(outdir, "质保书汇总.csv")
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=SUMMARY_COLS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(results)
        if failures:
            failure_path = os.path.join(outdir, "质保书失败清单.csv")
            with open(failure_path, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=FAIL_COLS, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(failures)
        log.info("未安装 openpyxl，已输出 CSV")
    log.info("JSON 汇总: %s", json_path)
    return json_path


def collect_images(input_path):
    if not input_path:
        return []
    if os.path.isdir(input_path):
        files = []
        for extension in IMAGE_EXTS:
            files.extend(glob.glob(os.path.join(input_path, f"*{extension}")))
            files.extend(glob.glob(os.path.join(input_path, f"*{extension.upper()}")))
        return sorted(set(files))
    if os.path.isfile(input_path) and input_path.lower().endswith(IMAGE_EXTS):
        return [input_path]
    return []


def _default_outdir(input_path):
    if input_path:
        absolute = os.path.abspath(input_path)
        base = absolute if os.path.isdir(absolute) else os.path.dirname(absolute)
    else:
        base = os.getcwd()
    return os.path.join(base, "质保书")


def main(argv=None):
    parser = argparse.ArgumentParser(description="钢筋吊牌 -> 质保书 PDF 批量提取")
    parser.add_argument("input", nargs="?", help="图片文件或目录；--codes 模式可省略")
    parser.add_argument("--outdir", default=None, help="输出目录，默认在输入同级创建质保书目录")
    parser.add_argument("--codes", default=None, help="已有查询码，逗号分隔，跳过 OCR/解码")
    parser.add_argument("--vendor", default=None, help="厂商短名，例如 yonggang；手动码模式必填")
    parser.add_argument("--workers", type=int, default=4, help="并发线程数，默认 4")
    parser.add_argument("--no-resume", action="store_true", help="忽略历史续传文件；本次运行仍去重")
    parser.add_argument("--no-qr", action="store_true", help="跳过二维码解码")
    parser.add_argument("--template", default=None, help="Excel 模板路径")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.workers < 1:
        print("错误: --workers 必须大于等于 1")
        return 2
    if args.template and not os.path.isfile(args.template):
        print(f"错误: Excel 模板不存在: {args.template}")
        return 2

    selected_vendor = find_vendor(args.vendor, VENDORS) if args.vendor else None
    if args.vendor and selected_vendor is None:
        available = ", ".join(vendor_key(vendor) for vendor in VENDORS) or "无"
        print(f"错误: 未知厂商 {args.vendor}；可用厂商: {available}")
        return 2

    manual_mode = args.codes is not None
    outdir = args.outdir or _default_outdir(args.input)
    os.makedirs(outdir, exist_ok=True)
    resume = ResumeStore(outdir, enabled=not args.no_resume)
    started = time.time()

    if manual_mode:
        codes = [code.strip() for code in args.codes.split(",") if code.strip()]
        if not codes:
            print("错误: --codes 未包含有效查询码")
            return 2
        if selected_vendor is None:
            print("错误: 手动查询码模式必须使用 --vendor 显式指定厂商")
            return 2
        log.info("手动码模式：共 %d 个输入码，输出目录: %s", len(codes), outdir)
        all_results = process_codes(
            codes, selected_vendor, outdir, resume=resume, workers=args.workers)
    else:
        if not args.input:
            print("错误: 图片模式需要提供图片路径或目录")
            return 2
        ok, _, tip = ocr_tag.check_env(strict=False)
        if not ok:
            print(tip)
            return 2
        images = collect_images(args.input)
        if not images:
            print(f"错误: 未找到支持的图片: {args.input}")
            return 2
        log.info("共 %d 张图片，输出目录: %s，并发 %d", len(images), outdir, args.workers)

        def task(image):
            try:
                return process_image(
                    image, outdir, use_qr=not args.no_qr,
                    resume=resume, vendor=selected_vendor)
            except ocr_tag.OcrConfigError as exc:
                return [_failure(os.path.basename(image), "配置错误", str(exc))]
            except Exception as exc:
                log.exception("处理 %s 异常", image)
                return [_failure(os.path.basename(image), "处理异常", str(exc))]

        all_results = []
        if args.workers > 1 and len(images) > 1:
            with ThreadPoolExecutor(max_workers=args.workers) as executor:
                futures = {executor.submit(task, image): image for image in images}
                for index, future in enumerate(as_completed(futures), 1):
                    all_results.extend(future.result())
                    log.info("进度 %d/%d", index, len(images))
        else:
            for image in images:
                all_results.extend(task(image))

    write_summary(all_results, outdir, template=args.template)
    success_count = sum(1 for record in all_results if _is_success(record))
    failure_count = len(all_results) - success_count
    elapsed = time.time() - started
    print(f"\n=== 完成：成功 {success_count}/{len(all_results)}，失败 {failure_count}，耗时 {elapsed:.1f}s ===")
    if failure_count:
        print("存在失败项，详见输出目录中的失败清单")
    return 0 if all_results and failure_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
