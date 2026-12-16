"""模块化单体架构守卫（零额外依赖，随现有 pytest 一起跑）。

只解析 `app/` 下所有 ``.py`` 的 import 语句（:mod:`ast`），**从不 import ``app`` 包**，
因此在完整依赖栈未安装时也能运行。它强制：

1. 叶子模块纯度：``kernel``（仅自身）与 ``maps``（仅 kernel）不得依赖任何业务模块；
2. 业务模块（simulation/experiments/cognition/realtime/replay/platform）
   不得反向依赖外层壳 ``app.api`` / ``app.workers``（HTTP/进程入口）；
3. 模块内部领域纯度：非适配器文件不得 import 同模块的适配器文件；
4. 门面规则（棘轮）：业务模块不得跨模块 import 适配器文件（应走模块门面）。

完整边界约定见 ``backend/ARCHITECTURE.md``。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"

# 叶子模块 → 允许 import 的顶层 app.* 命名空间（含自身）。
LEAF_RULES: dict[str, frozenset[str]] = {
    "app.kernel": frozenset({"app.kernel"}),
    "app.maps": frozenset({"app.kernel", "app.maps"}),
}

# 业务模块（7 个纵向模块中除叶子外的其余模块）。
BUSINESS_MODULES: frozenset[str] = frozenset({
    "app.simulation", "app.experiments", "app.cognition",
    "app.realtime", "app.replay", "app.platform",
})

# 有"领域 vs 适配器"之分的模块（platform 是纯基础设施，不参与领域纯度规则）。
DOMAIN_MODULES: frozenset[str] = frozenset({
    "app.simulation", "app.experiments", "app.cognition", "app.realtime",
})

# 外层壳（HTTP 入口 / 进程入口）：业务模块不得反向依赖。
OUTER_SHELL: frozenset[str] = frozenset({"app.api", "app.workers"})

# 适配器文件命名约定：这些是实现基础设施，模块内部私有，跨模块只能走门面。
ADAPTER_SUFFIXES = ("_store", "_provider")
ADAPTER_NAMES = frozenset({"repositories", "budget", "decision_reads", "dispatch", "store"})

# 装配/工厂文件：模块内部负责把适配器装配起来的文件，允许 import 适配器（非领域）。
COMPOSITION_NAMES = frozenset({"consumer", "factory", "worker"})

# 结构性债务棘轮：当前跨模块 import 适配器的允许清单（见 ARCHITECTURE.md）。
CROSS_MODULE_ADAPTER_ALLOWLIST: frozenset[str] = frozenset()


def _under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _module_of(path: Path) -> str:
    rel = path.relative_to(APP_DIR).with_suffix("")
    parts = ("app",) + tuple(part for part in rel.parts if part != "__init__")
    return ".".join(parts)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                found.add(node.module)
    return {name for name in found if name == "app" or name.startswith("app.")}


def _collect() -> dict[str, set[str]]:
    data: dict[str, set[str]] = {}
    for path in sorted(APP_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        data[_module_of(path)] = _imports(path)
    return data


def _leaf_violations(data: dict[str, set[str]]) -> list[tuple[str, str]]:
    violations: list[tuple[str, str]] = []
    for module, imports in data.items():
        for leaf, allowed in LEAF_RULES.items():
            if _under(module, leaf):
                for imported in imports:
                    if not any(_under(imported, ok) for ok in allowed):
                        violations.append((module, imported))
                break
    return violations


def _outer_shell_violations(data: dict[str, set[str]]) -> list[tuple[str, str]]:
    violations: list[tuple[str, str]] = []
    for module, imports in data.items():
        if any(_under(module, business) for business in BUSINESS_MODULES):
            for imported in imports:
                if any(_under(imported, shell) for shell in OUTER_SHELL):
                    violations.append((module, imported))
    return violations


def _owner(module: str) -> str:
    return ".".join(module.split(".")[:2])


def _is_adapter_module(module: str) -> bool:
    parts = module.split(".")
    if len(parts) < 3:
        return False
    basename = parts[-1]
    return basename.endswith(ADAPTER_SUFFIXES) or basename in ADAPTER_NAMES


def _is_composition_module(module: str) -> bool:
    parts = module.split(".")
    return len(parts) >= 3 and parts[-1] in COMPOSITION_NAMES


def _intra_adapter_violations(data: dict[str, set[str]]) -> list[tuple[str, str]]:
    violations: list[tuple[str, str]] = []
    for module, imports in data.items():
        if _is_adapter_module(module):
            continue
        if _is_composition_module(module):
            continue
        if len(module.split(".")) == 2:
            continue  # 跳过门面 __init__.py（其职责就是 re-export 公共面）
        if _owner(module) not in DOMAIN_MODULES:
            continue
        for imported in imports:
            if _is_adapter_module(imported) and _owner(imported) == _owner(module):
                violations.append((module, imported))
    return violations


def _cross_adapter_actual(data: dict[str, set[str]]) -> set[str]:
    actual: set[str] = set()
    for module, imports in data.items():
        if _owner(module) not in BUSINESS_MODULES:
            continue
        for imported in imports:
            if _is_adapter_module(imported) and _owner(imported) != _owner(module):
                actual.add(f"{module} -> {imported}")
    return actual


def _fmt(violations) -> str:
    lines = []
    for item in sorted(violations):
        if isinstance(item, tuple):
            lines.append(f"  {item[0]} -> {item[1]}")
        else:
            lines.append(f"  {item}")
    return "\n".join(lines) or "  (none)"


def _run_checks() -> str:
    data = _collect()

    leaf = _leaf_violations(data)
    assert not leaf, f"叶子模块越界依赖：\n{_fmt(leaf)}"

    shell = _outer_shell_violations(data)
    assert not shell, f"业务模块反向依赖外层壳 app.api/app.workers：\n{_fmt(shell)}"

    intra = _intra_adapter_violations(data)
    assert not intra, f"非适配器文件不得 import 同模块适配器：\n{_fmt(intra)}"

    actual = _cross_adapter_actual(data)
    allowlist = set(CROSS_MODULE_ADAPTER_ALLOWLIST)
    new = actual - allowlist
    stale = allowlist - actual
    assert not new, f"新增跨模块适配器依赖（应走模块门面）：\n{_fmt(sorted(new))}"
    assert not stale, f"跨模块适配器棘轮含已不存在的条目：\n{_fmt(sorted(stale))}"

    return (
        f"架构检查通过：{len(data)} 个模块，叶子/外层壳/领域纯度均正确，"
        f"棘轮冻结 {len(allowlist)} 条跨模块适配器依赖。"
    )


def test_modules_and_dependency_direction() -> None:
    _run_checks()


if __name__ == "__main__":
    try:
        print(_run_checks())
    except AssertionError as exc:
        print(f"架构检查失败：\n{exc}", file=sys.stderr)
        sys.exit(1)
