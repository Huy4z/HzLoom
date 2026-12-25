"""Measure explicitly named limits on handwritten Python code."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

SCOPES = {"src", "tests", "templates", "tools"}
GENERIC_MODULE = re.compile(r"(?:utils?|helpers?|common|misc|temp|part_?\d+)")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
CONTROL = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
)
BRANCH = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case, ast.IfExp)


@dataclass(frozen=True)
class Finding:
    path: str
    name: str
    rule: str
    line: int
    actual: int
    limit: int

    @property
    def key(self) -> str:
        return f"{self.path}:{self.name}:{self.rule}"


def control_metrics(body: list[ast.stmt]) -> tuple[int, int]:
    max_depth = 0
    branches = 0

    def visit(node: ast.AST, depth: int, elif_link: bool = False) -> None:
        nonlocal max_depth, branches
        if isinstance(node, (*FUNCTIONS, ast.ClassDef, ast.Lambda)):
            return
        depth += int(isinstance(node, CONTROL) and not elif_link)
        max_depth = max(max_depth, depth)
        branches += int(isinstance(node, BRANCH))
        for child in ast.iter_child_nodes(node):
            chained = (
                isinstance(node, ast.If)
                and isinstance(child, ast.If)
                and child in node.orelse
                and child.col_offset == node.col_offset
            )
            visit(child, depth, chained)

    for statement in body:
        visit(statement, 0)
    return max_depth, branches


def inspect_source(path: str, source: str) -> list[Finding]:
    findings: list[Finding] = []
    lines = len(source.splitlines())
    if lines > 600:
        findings.append(Finding(path, "", "file length", 601, lines, 600))
    location = Path(path)
    if any(GENERIC_MODULE.fullmatch(part) for part in (*location.parts[:-1], location.stem)):
        findings.append(Finding(path, "", "module name", 1, 1, 0))

    def visit(node: ast.AST, prefix: str) -> None:
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            prefix = f"{prefix}.{node.name}" if prefix else node.name
        if isinstance(node, FUNCTIONS):
            start = min([node.lineno, *(x.lineno for x in node.decorator_list)])
            depth, branches = control_metrics(node.body)
            for rule, actual, limit in (
                ("function length", (node.end_lineno or node.lineno) - start + 1, 60),
                ("control depth", depth, 4),
                ("branches", branches, 12),
            ):
                if actual > limit:
                    findings.append(Finding(path, prefix, rule, start, actual, limit))
        for child in ast.iter_child_nodes(node):
            visit(child, prefix)

    tree = ast.parse(source, filename=path)
    depth, branches = control_metrics(tree.body)
    if depth > 4:
        findings.append(Finding(path, "<module>", "control depth", 1, depth, 4))
    if branches > 12:
        findings.append(Finding(path, "<module>", "branches", 1, branches, 12))
    visit(tree, "")
    return findings


def is_python(path: str) -> bool:
    return Path(path).suffix == ".py" and path.split("/")[0] in SCOPES and "__pycache__" not in path


def regressions(findings: list[Finding], ceilings: dict[str, int]) -> list[tuple[Finding, int]]:
    return [
        (item, ceiling)
        for item in findings
        if item.actual > (ceiling := ceilings.get(item.key, item.limit))
    ]
