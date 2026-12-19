"""包级延迟导出（PEP 562）——降低启动时无关模块的导入成本。

很多 ``__init__.py`` 为了使用方便会一次性导入整包符号，但启动路径往往只
用到其中一两个，且这些包内部又会连锁导入 HTTP 客户端、进化引擎、可选
适配器等重模块。这里统一用 ``__getattr__`` 按需导入：首次访问符号时才
加载对应子模块，导出名与 ``from pkg import X`` 的原有语义保持不变。
"""

from __future__ import annotations

import sys
from importlib import import_module


def resolve_lazy(package: str, exports: dict[str, tuple[str, str]], name: str):
    target = exports.get(name)
    if target is None:
        raise AttributeError(f"module {package!r} has no attribute {name!r}")
    module_name, attr = target
    value = getattr(import_module(module_name), attr)
    # 缓存到包命名空间：后续访问直接命中，不再走 __getattr__
    sys.modules[package].__dict__[name] = value
    return value


def package_dir(namespace: dict[str, object], exports: dict[str, tuple[str, str]]) -> list[str]:
    names = {key for key in namespace if not key.startswith("_")}
    names.update(exports)
    return sorted(names)