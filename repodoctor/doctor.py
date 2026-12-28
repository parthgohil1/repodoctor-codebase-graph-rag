"""Real AST static bug-hunter, risk analyzer, and unified diff fix generator."""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass
from typing import Any

from repodoctor.graph import CodeGraph


@dataclass
class Finding:
    id: str
    severity: str       # "critical" | "warning" | "info"
    category: str       # "security" | "reliability" | "complexity" | "maintainability"
    title: str
    file: str
    line: int
    node_id: str | None
    explanation: str
    snippet: str
    fix_diff: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _line_snippet(src: str, line: int) -> str:
    lines = src.splitlines()
    if 1 <= line <= len(lines):
        return lines[line - 1].strip()[:140]
    return ""


def _owner_node(graph: CodeGraph, rel_file: str, line: int) -> str | None:
    best: tuple[int, str] | None = None
    for n in graph.nodes.values():
        if n.file == rel_file and n.start_line <= line <= n.end_line:
            span = n.end_line - n.start_line
            if best is None or span < best[0]:
                best = (span, n.id)
    return best[1] if best else None


def run_health_doctor(graph: CodeGraph) -> dict[str, Any]:
    """Scan every Python & JS file in the repository for real bugs, risks, and complexity hotspots."""
    findings: list[Finding] = []
    idx = 0

    def _add(sev: str, cat: str, title: str, f: str, ln: int, exp: str, diff: str) -> None:
        nonlocal idx
        idx += 1
        findings.append(
            Finding(
                id=f"RD-{idx:03d}",
                severity=sev,
                category=cat,
                title=title,
                file=f,
                line=ln,
                node_id=_owner_node(graph, f, ln),
                explanation=exp,
                snippet=_line_snippet(graph.file_sources.get(f, ""), ln),
                fix_diff=diff,
            )
        )

    for rel_file, src in graph.file_sources.items():
        if rel_file.endswith(".py"):
            try:
                tree = ast.parse(src, filename=rel_file)
            except SyntaxError as exc:
                _add(
                    "critical", "reliability", "Python SyntaxError",
                    rel_file, exc.lineno or 1,
                    f"File fails to parse: {exc.msg}",
                    "- <invalid syntax>\n+ # Fix syntax error before deploying",
                )
                continue

            for node in ast.walk(tree):
                # 1. Bare except or silent except: pass
                if isinstance(node, ast.ExceptHandler):
                    if node.type is None:
                        _add(
                            "warning", "reliability", "Bare except clause swallows system exits",
                            rel_file, node.lineno,
                            "Catching bare `except:` catches KeyboardInterrupt and SystemExit, hiding real crashes.",
                            "- except:\n+ except Exception as exc:\n+     logger.warning('Handled error: %s', exc)",
                        )
                    elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                        _add(
                            "warning", "reliability", "Silent exception swallow (`except ...: pass`)",
                            rel_file, node.lineno,
                            "Silently ignoring exceptions makes bugs invisible during production outages.",
                            "- except Exception:\n-     pass\n+ except Exception as exc:\n+     logger.debug('Ignored error: %s', exc)",
                        )

                # 2. Dangerous eval / exec / shell=True / unsafe torch.load
                if isinstance(node, ast.Call):
                    fn_name = ""
                    if isinstance(node.func, ast.Name):
                        fn_name = node.func.id
                    elif isinstance(node.func, ast.Attribute):
                        fn_name = node.func.attr

                    if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                        _add(
                            "critical", "security", f"Dynamic code execution via `{node.func.id}()`",
                            rel_file, node.lineno,
                            f"Calling built-in `{node.func.id}()` on untrusted input enables arbitrary remote code execution.",
                            f"- {node.func.id}(expr)\n+ ast.literal_eval(expr)  # or explicit safe parser",
                        )
                    if fn_name == "load" and isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") == "torch":
                        has_wo = any(kw.arg == "weights_only" for kw in node.keywords)
                        if not has_wo:
                            _add(
                                "critical", "security", "Unsafe `torch.load()` without `weights_only=True`",
                                rel_file, node.lineno,
                                "Loading pickle checkpoints without `weights_only=True` allows arbitrary code execution.",
                                "- torch.load(path, map_location=device)\n+ torch.load(path, map_location=device, weights_only=True)",
                            )
                    if fn_name in ("get", "post", "put", "delete") and isinstance(node.func, ast.Attribute):
                        base_id = getattr(node.func.value, "id", "")
                        if base_id == "requests" and not any(kw.arg == "timeout" for kw in node.keywords):
                            _add(
                                "warning", "reliability", "HTTP call missing explicit `timeout=`",
                                rel_file, node.lineno,
                                "`requests` calls without a timeout can hang worker threads indefinitely on stalled endpoints.",
                                f"- requests.{fn_name}(url, ...)\n+ requests.{fn_name}(url, ..., timeout=10)",
                            )
                    if any(kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in node.keywords):
                        _add(
                            "critical", "security", "Subprocess invoked with `shell=True`",
                            rel_file, node.lineno,
                            "Passing `shell=True` risks shell command injection if arguments include user input.",
                            "- subprocess.run(cmd, shell=True)\n+ subprocess.run(args_list, shell=False, check=True)",
                        )

        elif rel_file.endswith((".js", ".ts", ".mjs")):
            for line_no, line in enumerate(src.splitlines(), start=1):
                if (
                    ".innerHTML" in line
                    and "esc(" not in line
                    and "escapeHtml(" not in line
                    and "`<" in line
                    and "${" in line
                ):
                    _add(
                        "info", "security", "Direct `innerHTML` template assignment",
                        rel_file, line_no,
                        "Double-check that every interpolated value inside this template literal is HTML-escaped to prevent XSS.",
                        "- el.innerHTML = `<p>${val}</p>`;\n+ el.innerHTML = `<p>${escapeHtml(val)}</p>`;",
                    )

    # 3. Complexity & oversized-function hotspots from AST graph
    for n in graph.nodes.values():
        if n.layer == "test" or n.kind == "class":
            continue
        if n.complexity >= 18:
            _add(
                "warning", "complexity", f"High cyclomatic complexity (`{n.complexity}`) in `{n.name}`",
                n.file, n.start_line,
                f"Function `{n.name}` has {n.complexity} decision paths across {n.line_count} lines, raising bug & regression risk.",
                f"- def {n.name}(...):  # {n.line_count} lines, complexity {n.complexity}\n+ # Extract cohesive helper functions to keep complexity < 12",
            )
        elif n.line_count >= 110:
            _add(
                "info", "maintainability", f"Long function (`{n.line_count}` lines) in `{n.name}`",
                n.file, n.start_line,
                f"`{n.name}` spans {n.line_count} lines; decomposing stages improves testability and readability.",
                f"- # {n.name}: {n.line_count} lines in a single block\n+ # Split parsing, scoring, and formatting into focused helpers",
            )

    sev_rank = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (sev_rank.get(f.severity, 9), f.file, f.line))

    counts = {
        "critical": sum(1 for f in findings if f.severity == "critical"),
        "warning": sum(1 for f in findings if f.severity == "warning"),
        "info": sum(1 for f in findings if f.severity == "info"),
    }
    penalty = counts["critical"] * 18 + counts["warning"] * 5 + counts["info"] * 1.5
    health_score = max(0, min(100, round(100 - min(penalty, 72))))

    # File-level hotspots combining complexity + fan-in/fan-out + findings
    file_stats: dict[str, dict[str, Any]] = {}
    for n in graph.nodes.values():
        if n.layer == "test":
            continue
        st = file_stats.setdefault(n.file, {"file": n.file, "symbols": 0, "complexity": 0, "degree": 0, "findings": 0})
        st["symbols"] += 1
        st["complexity"] += n.complexity
        st["degree"] += n.in_degree + n.out_degree
    for f in findings:
        if f.file in file_stats:
            file_stats[f.file]["findings"] += 1
    hotspots = sorted(
        file_stats.values(),
        key=lambda r: r["findings"] * 10 + r["complexity"] + r["degree"],
        reverse=True,
    )[:8]

    return {
        "health_score": health_score,
        "grade": "A" if health_score >= 88 else ("B" if health_score >= 74 else ("C" if health_score >= 58 else "D")),
        "counts": counts,
        "total_findings": len(findings),
        "hotspots": hotspots,
        "findings": [f.to_dict() for f in findings],
    }
