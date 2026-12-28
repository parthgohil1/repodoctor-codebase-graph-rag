"""Real AST-based Python & JS/TS symbol extractor and cross-file Call-Graph engine.

Builds a directed call graph including:
  - Python functions, async functions, methods, classes (`ast`)
  - Python Starlette/FastAPI HTTP routes (`Route("/api/...", handler)`)
  - JavaScript functions, arrow functions, event calls, and `fetch("/api/...")` calls
  - Automatic cross-language edges linking JS `fetch('/api/x')` -> Python route handler!
"""

from __future__ import annotations

import ast
import re
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "env",
    "dist", "build", ".next", ".pytest_cache", "checkpoints", "docs",
}
SUPPORTED_EXTS = {".py", ".js", ".ts", ".mjs"}

# JS extractors
JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)",
    re.MULTILINE,
)
JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*=>",
    re.MULTILINE,
)
JS_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
JS_FETCH_RE = re.compile(r"""fetch\(\s*["'`](/(?:api)/[^"'`?$]+)""")
PY_ROUTE_RE = re.compile(r"""Route\(\s*["']([^"']+)["']\s*,\s*([A-Za-z_]\w*)""")
JS_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "function", "return", "new",
    "typeof", "console", "fetch", "parse", "stringify", "log", "warn", "error",
    "Promise", "Array", "Object", "Number", "String", "Boolean", "Math", "Date",
    "setTimeout", "clearTimeout", "setInterval", "encodeURIComponent", "decodeURIComponent",
    "addEventListener", "querySelector", "querySelectorAll", "getElementById",
    "createElement", "appendChild", "preventDefault", "stopPropagation", "Map", "Set",
})


@dataclass
class CodeNode:
    id: str                     # e.g. "server.py::api_anomaly_scan"
    name: str                   # e.g. "api_anomaly_scan"
    kind: str                   # "function" | "async_function" | "method" | "class" | "route" | "js_function"
    layer: str                  # "frontend" | "api" | "core" | "test" | "script"
    file: str                   # relative POSIX path
    start_line: int
    end_line: int
    line_count: int
    params: list[str]
    docstring: str
    code: str
    complexity: int
    calls_raw: list[str] = field(default_factory=list)
    http_paths: list[str] = field(default_factory=list)
    in_degree: int = 0
    out_degree: int = 0

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "layer": self.layer,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "line_count": self.line_count,
            "params": self.params,
            "docstring": self.docstring,
            "complexity": self.complexity,
            "http_paths": self.http_paths,
            "in_degree": self.in_degree,
            "out_degree": self.out_degree,
        }

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class CodeEdge:
    source: str
    target: str
    kind: str = "call"  # "call" | "http" | "route" | "contains"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _classify_layer(rel_path: str, kind: str, name: str, http_paths: list[str]) -> str:
    low = rel_path.lower()
    if low.startswith("tests/") or "/test_" in low or low.startswith("test_"):
        return "test"
    if low.endswith((".js", ".ts", ".mjs")) or low.startswith("web/"):
        return "frontend"
    if http_paths or name.startswith("api_") or low.endswith("server.py"):
        return "api"
    if low.startswith(("demo_", "eval_", "generate.py")):
        return "script"
    return "core"


def _py_complexity(node: ast.AST) -> int:
    score = 1
    for child in ast.walk(node):
        if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp)):
            score += 1
        elif isinstance(child, ast.BoolOp):
            score += max(1, len(child.values) - 1)
    return score


def _collect_py_calls(node: ast.AST) -> list[str]:
    calls: list[str] = []
    seen: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            name = ""
            if isinstance(child.func, ast.Name):
                name = child.func.id
            elif isinstance(child.func, ast.Attribute):
                name = child.func.attr
            if name and name not in seen:
                seen.add(name)
                calls.append(name)
    return calls


def _extract_python_file(rel_path: str, source: str) -> tuple[list[CodeNode], dict[str, str]]:
    nodes: list[CodeNode] = []
    route_handlers: dict[str, str] = {}
    for m in PY_ROUTE_RE.finditer(source):
        route_handlers[m.group(1)] = m.group(2)

    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return nodes, route_handlers

    lines = source.splitlines()
    handler_to_paths: dict[str, list[str]] = {}
    for path_str, h_name in route_handlers.items():
        handler_to_paths.setdefault(h_name, []).append(path_str)

    def _slice_code(start: int, end: int) -> str:
        s = max(0, start - 1)
        e = min(len(lines), end)
        return "\n".join(lines[s:e])

    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_line = getattr(top, "end_lineno", top.lineno)
            doc = (ast.get_docstring(top) or "").strip().splitlines()[0] if ast.get_docstring(top) else ""
            params = [a.arg for a in top.args.args]
            http_paths = handler_to_paths.get(top.name, [])
            kind = "async_function" if isinstance(top, ast.AsyncFunctionDef) else "function"
            if http_paths:
                kind = "route"
            node = CodeNode(
                id=f"{rel_path}::{top.name}",
                name=top.name,
                kind=kind,
                layer=_classify_layer(rel_path, kind, top.name, http_paths),
                file=rel_path,
                start_line=top.lineno,
                end_line=end_line,
                line_count=max(1, end_line - top.lineno + 1),
                params=params,
                docstring=doc[:160],
                code=_slice_code(top.lineno, end_line),
                complexity=_py_complexity(top),
                calls_raw=_collect_py_calls(top),
                http_paths=http_paths,
            )
            nodes.append(node)
        elif isinstance(top, ast.ClassDef):
            end_line = getattr(top, "end_lineno", top.lineno)
            doc = (ast.get_docstring(top) or "").strip().splitlines()[0] if ast.get_docstring(top) else ""
            cls_node = CodeNode(
                id=f"{rel_path}::{top.name}",
                name=top.name,
                kind="class",
                layer=_classify_layer(rel_path, "class", top.name, []),
                file=rel_path,
                start_line=top.lineno,
                end_line=end_line,
                line_count=max(1, end_line - top.lineno + 1),
                params=[],
                docstring=doc[:160],
                code=_slice_code(top.lineno, min(end_line, top.lineno + 60)),
                complexity=_py_complexity(top),
                calls_raw=[],
            )
            nodes.append(cls_node)
            for sub in top.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    sub_end = getattr(sub, "end_lineno", sub.lineno)
                    s_doc = (ast.get_docstring(sub) or "").strip().splitlines()[0] if ast.get_docstring(sub) else ""
                    s_params = [a.arg for a in sub.args.args if a.arg != "self"]
                    m_name = f"{top.name}.{sub.name}"
                    nodes.append(
                        CodeNode(
                            id=f"{rel_path}::{m_name}",
                            name=m_name,
                            kind="method",
                            layer=_classify_layer(rel_path, "method", sub.name, []),
                            file=rel_path,
                            start_line=sub.lineno,
                            end_line=sub_end,
                            line_count=max(1, sub_end - sub.lineno + 1),
                            params=s_params,
                            docstring=s_doc[:160],
                            code=_slice_code(sub.lineno, sub_end),
                            complexity=_py_complexity(sub),
                            calls_raw=_collect_py_calls(sub),
                        )
                    )
    return nodes, route_handlers


def _extract_js_block(lines: list[str], start_idx: int) -> tuple[int, str]:
    depth = 0
    started = False
    for i in range(start_idx, min(len(lines), start_idx + 180)):
        line = lines[i]
        opens = line.count("{")
        closes = line.count("}")
        if opens > 0:
            started = True
        depth += opens - closes
        if started and depth <= 0:
            return i + 1, "\n".join(lines[start_idx : i + 1])
    end_i = min(len(lines), start_idx + 40)
    return end_i, "\n".join(lines[start_idx:end_i])


def _extract_js_file(rel_path: str, source: str) -> list[CodeNode]:
    lines = source.splitlines()
    found: list[tuple[int, str, str]] = []
    seen_names: set[str] = set()
    for pat in (JS_FUNC_RE, JS_ARROW_RE):
        for m in pat.finditer(source):
            name = m.group(1)
            if name in seen_names or name in JS_KEYWORDS:
                continue
            seen_names.add(name)
            line_no = source[: m.start()].count("\n") + 1
            found.append((line_no, name, m.group(2).strip()))

    nodes: list[CodeNode] = []
    for line_no, name, param_str in sorted(found):
        end_line, code = _extract_js_block(lines, line_no - 1)
        params = [p.strip().split("=")[0].strip() for p in param_str.split(",") if p.strip()]
        calls = [c for c in dict.fromkeys(JS_CALL_RE.findall(code)) if c != name and c not in JS_KEYWORDS]
        http_paths = list(dict.fromkeys(JS_FETCH_RE.findall(code)))
        comp = 1 + len(re.findall(r"\b(if|for|while|case|catch|\?\s*[^:?]+:|\|\||&&)\b", code))
        nodes.append(
            CodeNode(
                id=f"{rel_path}::{name}",
                name=name,
                kind="js_function",
                layer="frontend",
                file=rel_path,
                start_line=line_no,
                end_line=end_line,
                line_count=max(1, end_line - line_no + 1),
                params=params,
                docstring="",
                code=code,
                complexity=comp,
                calls_raw=calls,
                http_paths=http_paths,
            )
        )
    return nodes


class CodeGraph:
    """Directed cross-language call graph over a local repository."""

    def __init__(self, repo_path: str | Path, repo_id: str | None = None) -> None:
        self.repo_path = Path(repo_path).resolve()
        if not self.repo_path.exists() or not self.repo_path.is_dir():
            raise FileNotFoundError(f"Repository path not found: {self.repo_path}")
        self.repo_id = repo_id or self.repo_path.name
        self.files: list[str] = []
        self.file_sources: dict[str, str] = {}
        self.nodes: dict[str, CodeNode] = {}
        self.edges: list[CodeEdge] = []
        self.out_adj: dict[str, list[str]] = {}
        self.in_adj: dict[str, list[str]] = {}
        self.total_lines: int = 0
        self._build()

    def _scan_files(self) -> dict[str, str]:
        route_map: dict[str, str] = {}
        for path in sorted(self.repo_path.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTS:
                continue
            rel_parts = path.relative_to(self.repo_path).parts
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel_parts):
                continue
            if path.stat().st_size > 400_000:
                continue
            rel = path.relative_to(self.repo_path).as_posix()
            src = path.read_text(encoding="utf-8", errors="replace")
            self.files.append(rel)
            self.file_sources[rel] = src
            self.total_lines += len(src.splitlines())
            if path.suffix.lower() == ".py":
                py_nodes, routes = _extract_python_file(rel, src)
                for n in py_nodes:
                    self.nodes[n.id] = n
                route_map.update(routes)
            else:
                for n in _extract_js_file(rel, src):
                    self.nodes[n.id] = n
        return route_map

    def _build_lookup_maps(self) -> tuple[dict[str, list[str]], dict[tuple[str, str], str]]:
        by_simple_name: dict[str, list[str]] = {}
        by_file_and_name: dict[tuple[str, str], str] = {}
        for nid, n in self.nodes.items():
            simple = n.name.split(".")[-1]
            by_simple_name.setdefault(simple, []).append(nid)
            by_simple_name.setdefault(n.name, []).append(nid)
            by_file_and_name[(n.file, simple)] = nid
            by_file_and_name[(n.file, n.name)] = nid
        return by_simple_name, by_file_and_name

    def _resolve_target(
        self,
        node: CodeNode,
        raw_call: str,
        by_simple: dict[str, list[str]],
        by_file_name: dict[tuple[str, str], str],
    ) -> str | None:
        target = by_file_name.get((node.file, raw_call))
        if target is not None:
            return target
        cands = [c for c in by_simple.get(raw_call, []) if self.nodes[c].layer != "test"] or by_simple.get(raw_call, [])
        if not cands:
            return None
        same_lang = [c for c in cands if Path(self.nodes[c].file).suffix == Path(node.file).suffix]
        return same_lang[0] if same_lang else cands[0]

    def _match_route_handler(self, http_path: str, route_map: dict[str, str]) -> str | None:
        norm_url = http_path.rstrip("/")
        if norm_url in route_map:
            return route_map[norm_url]
        for r_url, h_name in route_map.items():
            base = r_url.split("{")[0].rstrip("/")
            if base and norm_url.startswith(base):
                return h_name
        return None

    def _add_edge(self, src_id: str, dst_id: str, kind: str, edge_keys: set[tuple[str, str, str]]) -> None:
        if src_id == dst_id or src_id not in self.nodes or dst_id not in self.nodes:
            return
        key = (src_id, dst_id, kind)
        if key in edge_keys:
            return
        edge_keys.add(key)
        self.edges.append(CodeEdge(source=src_id, target=dst_id, kind=kind))
        self.out_adj.setdefault(src_id, []).append(dst_id)
        self.in_adj.setdefault(dst_id, []).append(src_id)

    def _build(self) -> None:
        route_map = self._scan_files()
        by_simple, by_file_name = self._build_lookup_maps()
        edge_keys: set[tuple[str, str, str]] = set()

        for nid, node in self.nodes.items():
            for raw_call in node.calls_raw:
                target = self._resolve_target(node, raw_call, by_simple, by_file_name)
                if target is not None:
                    self._add_edge(nid, target, "call", edge_keys)
            for http_path in node.http_paths:
                handler_name = self._match_route_handler(http_path, route_map)
                if handler_name:
                    for tgt_id in by_simple.get(handler_name, []):
                        if self.nodes[tgt_id].kind in ("route", "function", "async_function"):
                            self._add_edge(nid, tgt_id, "http", edge_keys)

        for nid, node in self.nodes.items():
            node.in_degree = len(self.in_adj.get(nid, []))
            node.out_degree = len(self.out_adj.get(nid, []))

    def blast_radius(self, node_id: str, max_depth: int = 2) -> dict[str, Any]:
        """Compute upstream callers (who breaks) and downstream callees (what it touches) via BFS."""
        if node_id not in self.nodes:
            return {"node_id": node_id, "upstream": [], "downstream": []}

        def _bfs(adj: dict[str, list[str]]) -> list[dict[str, Any]]:
            visited = {node_id: 0}
            q = deque([(node_id, 0)])
            out: list[dict[str, Any]] = []
            while q:
                cur, depth = q.popleft()
                if depth >= max_depth:
                    continue
                for nxt in adj.get(cur, []):
                    if nxt in visited:
                        continue
                    visited[nxt] = depth + 1
                    n = self.nodes[nxt]
                    out.append({"id": nxt, "name": n.name, "file": n.file, "layer": n.layer, "depth": depth + 1, "start_line": n.start_line})
                    q.append((nxt, depth + 1))
            out.sort(key=lambda x: (x["depth"], x["file"], x["name"]))
            return out

        return {
            "node_id": node_id,
            "upstream": _bfs(self.in_adj),
            "downstream": _bfs(self.out_adj),
        }

    def trace_path(self, start_id: str, end_id: str, max_hops: int = 6) -> list[str]:
        """Find shortest directed call path between two symbols."""
        if start_id not in self.nodes or end_id not in self.nodes:
            return []
        q = deque([[start_id]])
        seen = {start_id}
        while q:
            path = q.popleft()
            if path[-1] == end_id:
                return path
            if len(path) >= max_hops + 1:
                continue
            for nxt in self.out_adj.get(path[-1], []):
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(path + [nxt])
        return []

    def summary(self) -> dict[str, Any]:
        layers: dict[str, int] = {}
        for n in self.nodes.values():
            layers[n.layer] = layers.get(n.layer, 0) + 1
        http_edges = sum(1 for e in self.edges if e.kind == "http")
        return {
            "repo_id": self.repo_id,
            "repo_path": str(self.repo_path),
            "file_count": len(self.files),
            "total_lines": self.total_lines,
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "cross_language_edges": http_edges,
            "layers": layers,
        }

    def to_graph_payload(self, include_tests: bool = False) -> dict[str, Any]:
        """Export lightweight graph payload for the interactive SVG force/layered UI."""
        visible_nodes = [
            n.to_summary()
            for n in self.nodes.values()
            if include_tests or n.layer != "test"
        ]
        # Keep the visual galaxy crisp & responsive even for very large repos
        if len(visible_nodes) > 120:
            visible_nodes.sort(key=lambda n: (n["layer"] == "api", n["in_degree"] + n["out_degree"], n["complexity"]), reverse=True)
            visible_nodes = visible_nodes[:120]
        visible_ids = {n["id"] for n in visible_nodes}
        visible_edges = [
            e.to_dict()
            for e in self.edges
            if e.source in visible_ids and e.target in visible_ids
        ]
        return {
            "summary": self.summary(),
            "nodes": visible_nodes,
            "edges": visible_edges,
        }
