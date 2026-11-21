"""Static Big-O estimates for generated Python code.

Nothing is executed. The estimates are heuristics -- exact complexity is
undecidable -- but they are deterministic: the same source always yields the
same answer, which is what makes them usable as a comparison axis.

* Time: the `bigopy` library (AST based). It analyses *functions*, but most
  competitive-programming solutions are top-level scripts, so module-level
  statements are first moved into a synthetic function.
* Space: no maintained library does this reliably (BigOwl, for example, calls
  almost everything O(n)), so a small rule set lives here, versioned by
  SPACE_RULES_VERSION so results from different rule sets are never mixed.
"""

from __future__ import annotations

import ast

import bigopy
from bigopy import Complexity

SPACE_RULES_VERSION = "aardvark-space-v1"
SCRIPT_FUNCTION = "__script__"

# Calls that materialise a container proportional to their input.
_MATERIALISING_CALLS = {"list", "set", "dict", "tuple", "sorted", "reversed",
                        "bytearray", "frozenset"}
_MATERIALISING_METHODS = {"split", "splitlines", "readlines", "read", "copy",
                          "append", "add", "extend", "insert", "appendleft",
                          "push", "update"}
_ORDER = {"O(1)": 0, "O(n)": 1, "O(n²)": 2}


def _wrap_script(tree: ast.Module) -> ast.Module:
    """Keep imports/defs/classes at module level; move the rest into a function."""
    keep, script = [], []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                             ast.AsyncFunctionDef, ast.ClassDef)):
            keep.append(node)
        else:
            script.append(node)
    if script:
        keep.append(ast.FunctionDef(
            name=SCRIPT_FUNCTION,
            args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[],
                               kw_defaults=[], defaults=[]),
            body=script, decorator_list=[], type_params=[]))
    return ast.fix_missing_locations(ast.Module(body=keep, type_ignores=[]))


def time_complexity(code: str) -> dict:
    """Return {"class", "confidence", "functions"} for the dominant function."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"class": None, "confidence": None, "functions": {},
                "error": f"syntax error: {exc.msg} (line {exc.lineno})"}
    result = bigopy.analyze_source(ast.unparse(_wrap_script(tree)))
    functions = {f.name: f for f in result.functions}
    if not functions:
        return {"class": Complexity.O_1.value, "confidence": 1.0, "functions": {}}
    dominant = Complexity.dominant(*(f.complexity for f in functions.values()))
    confidence = min((f.confidence for f in functions.values()
                      if f.complexity == dominant), default=None)
    return {"class": dominant.value, "confidence": confidence,
            "functions": {name: f.complexity.value for name, f in functions.items()}}


def _is_container_comp(node: ast.AST) -> bool:
    return isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp))


def space_complexity(code: str) -> dict:
    """Auxiliary-space estimate: one of O(1), O(n), O(n²) plus the reasons."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"class": None, "reasons": [], "rules": SPACE_RULES_VERSION,
                "error": f"syntax error: {exc.msg} (line {exc.lineno})"}
    level, reasons = "O(1)", []

    def raise_to(new: str, why: str, node: ast.AST) -> None:
        nonlocal level
        reasons.append(f"line {getattr(node, 'lineno', '?')}: {why} -> {new}")
        if _ORDER[new] > _ORDER[level]:
            level = new

    for func in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        calls_self = any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                         and c.func.id == func.name for c in ast.walk(func))
        if calls_self:
            raise_to("O(n)", f"recursion in {func.name} uses call-stack space", func)

    for node in ast.walk(tree):
        if _is_container_comp(node):
            nested = _is_container_comp(getattr(node, "elt", None)) \
                or (isinstance(getattr(node, "elt", None), ast.BinOp)
                    and isinstance(node.elt.op, ast.Mult)
                    and isinstance(node.elt.left, ast.List))
            if nested or len(node.generators) >= 2:
                raise_to("O(n²)", "2-D container built by nested comprehension", node)
            else:
                raise_to("O(n)", "container built by comprehension", node)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult) \
                and isinstance(node.left, ast.List) and not isinstance(node.right, ast.Constant):
            inner_list = any(isinstance(e, ast.List) for e in node.left.elts)
            raise_to("O(n²)" if inner_list else "O(n)",
                     "list repetition sized by a variable", node)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _MATERIALISING_CALLS and node.args:
                raise_to("O(n)", f"{func.id}() materialises its argument", node)
            elif isinstance(func, ast.Attribute) and func.attr in _MATERIALISING_METHODS:
                raise_to("O(n)", f".{func.attr}() grows or builds a container", node)
    return {"class": level, "reasons": reasons[:10], "rules": SPACE_RULES_VERSION}


def analyze(code: str) -> dict:
    """Both estimates for one program, flattened for CSV/JSON output."""
    time_part, space_part = time_complexity(code), space_complexity(code)
    return {
        "time_complexity": time_part["class"],
        "time_confidence": time_part["confidence"],
        "time_by_function": time_part["functions"],
        "space_complexity": space_part["class"],
        "space_reasons": space_part["reasons"],
        "complexity_error": time_part.get("error") or space_part.get("error"),
        "complexity_tools": f"bigopy {bigopy.__version__ if hasattr(bigopy, '__version__') else '0.1'}; {SPACE_RULES_VERSION}",
    }
