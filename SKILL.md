---
name: rebar-cert-extractor
description: 从钢筋吊牌照片或查询码下载并归档钢厂质保书 PDF。用户提供吊牌照片、查询码，或提到质保书、合格证、扫码溯源、进场资料时使用；不用于伪造或编辑质保书。
---

# 钢筋质保书提取

输入钢筋吊牌照片或已有查询码，识别厂商与字段，调用钢厂官方接口，下载产品质量证明书 PDF，并输出汇总与失败清单。当前仅支持江苏永钢，厂商短名为 `yonggang`。

## 安全规则

- 批号必须是 1 位字母加 11 位数字；件号必须是 1~3 位纯数字。缺件号时禁止补成 `000`。
- 未识别出厂商时必须停止该条，或由用户通过 `--vendor` 明确指定，不得默认按永钢查询。
- 多吊牌与二维码只有在身份唯一匹配或排除法可确定时才合并；无法可靠配对时标记“待人工复核”。
- 查询接口异常与确无数据分开记录；下载后必须校验 PDF 文件头。
- 同一查询码在本次运行内只处理一次。`--no-resume` 仅忽略历史记录，不关闭本次去重。
- OCR 会把整张图片发送到 `MODEL_PROVIDER` 对应的大模型服务。处理敏感照片前应取得用户同意，并确认服务商的数据策略。

## 安装依赖

```bash
python -m pip install -r requirements.txt
```

开发、Excel 导出、接口逆向和样本生成使用完整依赖：

```bash
python -m pip install -r requirements-dev.txt
```

核心依赖缺少 `openpyxl` 时自动输出 CSV 与失败 CSV，不阻断 PDF 下载。

## 运行

```bash
# 自动识别已支持的厂家
python scripts/extract.py "<图片路径或文件夹>" --outdir 输出目录 --workers 4

# OCR 厂家不明或需要强制指定永钢时
python scripts/extract.py "<图片路径或文件夹>" --vendor yonggang

# 已有查询码，无需占位图片路径；必须显式指定厂商
python scripts/extract.py --codes B52611023003224,X32611056007010 --vendor yonggang

# 常用开关
# --no-resume  忽略历史成功记录，本次运行仍去重
# --no-qr      跳过二维码解码
# --template   使用 Excel 模板，缺少的汇总列会自动补齐
# --verbose    输出调试日志
```

OCR 图片模式需要以下环境变量，`MODEL_PROVIDER` 默认为 `openai`：

- `OPENAI_API_KEY`
- `OPENAI_BASE_URL`
- `OPENAI_MODEL`

使用其他 OpenAI 兼容服务时，将 `MODEL_PROVIDER` 设为服务名，并配置对应的 `<服务名>_API_KEY`、`<服务名>_BASE_URL`、`<服务名>_MODEL`。

## 输出

- 按牌号、规格、批号、件号和查询码命名的 PDF。
- `_汇总.json`：完整结构化结果。
- `质保书汇总.xlsx`，或未安装 openpyxl 时的 `质保书汇总.csv`。
- Excel 的“失败清单”工作表，或 `质保书失败清单.csv`。
- `_done.json`：原子写入的续传记录。

存在任何失败项时，命令退出码为 1；参数或配置错误为 2；全部成功为 0。

## 拍摄要求

- 单张吊牌尽量占画面三分之一以上，四角完整入镜。
- 避免闪光灯直射和强反光，尽量正拍，斜拍角度建议小于 30 度。
- 二维码区域保持清晰；模糊时优先补拍。
- 多吊牌不要重叠。配对不明确时工具会要求复核，不会强行猜测。

## 扩展钢厂

1. 新建 `scripts/vendor_<短名>.py`，继承 `BaseVendor`，实现 `match`、`build_query_code` 和 `get_pdf_url`。
2. `build_query_code` 必须拒绝非法批号、非法件号和非法完整查询码，并支持校验已有完整查询码。
3. 在 [references/vendors.md](references/vendors.md) 记录识别特征、查询码规则、接口和 PDF 特征；仅写文档不会注册厂商。
4. 使用 `scripts/probe_api.py` 辅助定位接口。抓包结果即使经过常见凭据脱敏，分享前仍需人工检查业务数据。

## 回归测试

```bash
# 默认只运行离线测试，不访问大模型或钢厂接口
pytest

# 显式运行真实照片、真实接口和 PDF 下载测试
pytest -m live
```

离线测试覆盖严格字段规则、二维码合成样本、乱序与歧义配对、并发续传、同码去重、厂商路由、手动码单次执行及模拟完整下载流程。二维码未解出必须使测试失败，不得跳过。

真实测试需要把照片放入 `tests/fixtures/real/`，并在 `tests/fixtures/expected_real.json` 登记：

```json
{"文件名.jpg": {"query_code": "B52611023003224"}}
```

真实测试会请求大模型、永钢接口并下载 PDF。没有真实样本或配置时可以跳过，但不得据此声称真实链路已经验证。
