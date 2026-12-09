"""
厂商注册表（P2-9）：自动发现 scripts/vendor_*.py 中继承 BaseVendor 的类。
新增钢厂只要放一个 vendor_xxx.py 文件，无需改主流程。
"""
from __future__ import annotations
import importlib
import inspect
import os
import pkgutil
import sys
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from base_vendor import BaseVendor  # noqa: E402
# 显式登记顺序（越靠前优先级越高，用于兜底默认厂）
_PREFERRED = ["vendor_yonggang"]
def discover_vendors():
    """扫描同目录 vendor_*.py，返回 BaseVendor 实例列表（按优先级排序）。"""
    found = {}
    for mod_info in pkgutil.iter_modules([_HERE]):
        name = mod_info.name
        if not name.startswith("vendor_") or name == "vendor_registry":
            continue
        try:
            mod = importlib.import_module(name)
        except Exception as e:  # 单个适配器坏了不影响其它
            print(f"[registry] 跳过 {name}: {e}")
            continue
        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if issubclass(obj, BaseVendor) and obj is not BaseVendor \
                    and obj.__module__ == mod.__name__:
                try:
                    found[obj.__name__] = obj()
                except Exception as e:
                    print(f"[registry] 实例化 {obj.__name__} 失败: {e}")
    vendors = list(found.values())
    def _rank(v):
        modname = type(v).__module__
        return _PREFERRED.index(modname) if modname in _PREFERRED else 99
    vendors.sort(key=_rank)
    return vendors
def vendor_key(vendor):
    """返回命令行使用的短名，例如 vendor_yonggang -> yonggang。"""
    return type(vendor).__module__.removeprefix("vendor_")


def find_vendor(name, vendors=None):
    """按短名、厂商中文名或类名查找，找不到返回 None。"""
    if not name:
        return None
    vendors = vendors if vendors is not None else discover_vendors()
    needle = str(name).strip().casefold()
    for vendor in vendors:
        names = (vendor_key(vendor), vendor.VENDOR_NAME, type(vendor).__name__)
        if needle in {n.casefold() for n in names}:
            return vendor
    return None


def pick_vendor(tags, vendors=None):
    """按 OCR 字段匹配厂商；匹配不到返回 None。"""
    vendors = vendors if vendors is not None else discover_vendors()
    for v in vendors:
        try:
            if v.match(tags):
                return v
        except Exception:
            continue
    return None


def default_vendor(vendors=None):
    """兼容旧调用；主流程不得用它猜测未知厂商。"""
    vendors = vendors if vendors is not None else discover_vendors()
    return vendors[0] if vendors else None
VENDORS = discover_vendors()