"""RepoDoctor — Starlette + Uvicorn backend serving Call-Graph, Graph-RAG, and Health Doctor.

Run with:
    python server.py
Then open http://127.0.0.1:8002 in your browser.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from eval_repodoctor import run_benchmark
from repodoctor.doctor import run_health_doctor
from repodoctor.graph import CodeGraph
from repodoctor.rag import CodeRAG

PROJECT_ROOT = Path(__file__).resolve().parent
SCRATCH_ROOT = PROJECT_ROOT.parent
WEB_DIR = PROJECT_ROOT / "web"
EVAL_REPORT_PATH = PROJECT_ROOT / "reports" / "eval_report.json"


class RepoRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._repos: dict[str, dict[str, Any]] = {}
        self._preload()

    def _preload(self) -> None:
        for name, label in (
            ("mini-gpt", "SentinelGPT (mini-gpt)"),
            ("production-rag-eval", "CiteGuard RAG"),
        ):
            p = SCRATCH_ROOT / name
            if p.exists() and p.is_dir():
                self.load_path(p, repo_id=name, label=label)

    def load_path(self, path: str | Path, repo_id: str | None = None, label: str | None = None) -> dict[str, Any]:
        graph = CodeGraph(path, repo_id=repo_id)
        rag = CodeRAG(graph, device="auto")
        doctor = run_health_doctor(graph)
        entry = {
            "id": graph.repo_id,
            "label": label or graph.repo_path.name,
            "path": str(graph.repo_path),
            "graph": graph,
            "rag": rag,
            "doctor": doctor,
        }
        with self._lock:
            self._repos[graph.repo_id] = entry
        return self._public_meta(entry)

    def get(self, repo_id: str) -> dict[str, Any]:
        with self._lock:
            if repo_id and repo_id in self._repos:
                return self._repos[repo_id]
            if not self._repos:
                raise FileNotFoundError("No repositories loaded.")
            return next(iter(self._repos.values()))

    @staticmethod
    def _public_meta(entry: dict[str, Any]) -> dict[str, Any]:
        g: CodeGraph = entry["graph"]
        d = entry["doctor"]
        return {
            "id": entry["id"],
            "label": entry["label"],
            "path": entry["path"],
            "health_score": d["health_score"],
            "grade": d["grade"],
            "total_findings": d["total_findings"],
            **g.summary(),
        }

    def list_repos(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_meta(e) for e in self._repos.values()]


REGISTRY = RepoRegistry()

CURATED_QUESTIONS: dict[str, list[dict[str, str]]] = {
    "mini-gpt": [
        {"label": "Trace Anomaly Scan", "q": "Trace how a log line from the browser gets scanned for anomalies"},
        {"label": "Trace Live Streaming", "q": "How does live token streaming work from browser to GPT?"},
        {"label": "Blast Radius: score_line", "q": "Where is score_line called and how are ROC-AUC thresholds calibrated?"},
        {"label": "Causal Masking", "q": "Where is causal attention masking implemented and verified?"},
        {"label": "Middleware Demo", "q": "How does the demo web app middleware ship logs to SentinelGPT?"},
    ],
    "production-rag-eval": [
        {"label": "Trace Ask & Cite", "q": "Trace asking a question from the browser through hybrid search and refusal"},
        {"label": "Full-Page Modal Flow", "q": "Trace opening a full source page modal from a citation click"},
        {"label": "RRF + Dense SVD", "q": "How does Reciprocal Rank Fusion combine BM25 and SVD embeddings?"},
        {"label": "Faithfulness Check", "q": "Where are citations and numbers checked for faithfulness?"},
        {"label": "Feedback → Eval", "q": "Where are user feedback ratings and eval suite promotions saved?"},
    ],
}


async def index(request: Request):
    del request
    return FileResponse(WEB_DIR / "index.html")


async def api_repos(request: Request):
    del request
    return JSONResponse({"repos": REGISTRY.list_repos(), "curated": CURATED_QUESTIONS})


async def api_browse_folder(request: Request):
    """Open the native OS folder picker dialog on the local machine and return the chosen path."""
    del request

    def _pick() -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            chosen = filedialog.askdirectory(
                title="Select Local Repository Folder for RepoDoctor",
                initialdir=str(SCRATCH_ROOT),
            )
            return chosen or ""
        finally:
            root.destroy()

    import asyncio

    try:
        selected = await asyncio.to_thread(_pick)
    except Exception as exc:
        return JSONResponse({"error": f"Folder picker unavailable: {exc}"}, status_code=500)
    if not selected:
        return JSONResponse({"cancelled": True, "path": ""})
    return JSONResponse({"cancelled": False, "path": str(Path(selected))})


async def api_scan_repo(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)
    raw_path = str(body.get("path", "")).strip()
    if not raw_path:
        return JSONResponse({"error": "Provide a local repository directory path."}, status_code=400)
    try:
        meta = REGISTRY.load_path(raw_path)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"repo": meta})


async def api_graph(request: Request):
    repo_id = request.query_params.get("repo", "")
    include_tests = request.query_params.get("tests", "0") == "1"
    entry = REGISTRY.get(repo_id)
    payload = entry["graph"].to_graph_payload(include_tests=include_tests)
    # Attach finding count per node so risky nodes glow amber/red on the Galaxy!
    f_counts: dict[str, dict[str, Any]] = {}
    for f in entry["doctor"]["findings"]:
        nid = f.get("node_id")
        if not nid:
            continue
        cur = f_counts.setdefault(nid, {"count": 0, "worst": "info"})
        cur["count"] += 1
        order = {"critical": 0, "warning": 1, "info": 2}
        if order.get(f["severity"], 9) < order.get(cur["worst"], 9):
            cur["worst"] = f["severity"]
    for n in payload["nodes"]:
        info = f_counts.get(n["id"])
        n["finding_count"] = info["count"] if info else 0
        n["worst_severity"] = info["worst"] if info else "none"
    return JSONResponse(payload)


async def api_node(request: Request):
    repo_id = request.query_params.get("repo", "")
    node_id = request.query_params.get("id", "")
    entry = REGISTRY.get(repo_id)
    g: CodeGraph = entry["graph"]
    node = g.nodes.get(node_id)
    if node is None:
        return JSONResponse({"error": f"Symbol not found: {node_id}"}, status_code=404)
    findings = [f for f in entry["doctor"]["findings"] if f.get("node_id") == node_id]
    return JSONResponse(
        {
            "node": node.to_dict(),
            "blast_radius": g.blast_radius(node_id, max_depth=2),
            "findings": findings,
        }
    )


async def api_query(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)
    repo_id = str(body.get("repo", ""))
    question = str(body.get("question", "")).strip()
    mode = str(body.get("mode", "graph_rag"))
    top_k = int(body.get("top_k", 6))
    if not question:
        return JSONResponse({"error": "Enter a question about the codebase."}, status_code=400)
    entry = REGISTRY.get(repo_id)
    res = entry["rag"].query(question, mode=mode, top_k=top_k)
    return JSONResponse(res)


async def api_doctor(request: Request):
    repo_id = request.query_params.get("repo", "")
    entry = REGISTRY.get(repo_id)
    return JSONResponse({"repo": REGISTRY._public_meta(entry), **entry["doctor"]})


async def api_eval(request: Request):
    del request
    if EVAL_REPORT_PATH.exists():
        return JSONResponse(json.loads(EVAL_REPORT_PATH.read_text(encoding="utf-8")))
    return JSONResponse(run_benchmark())


routes = [
    Route("/", index, methods=["GET"]),
    Route("/api/repos", api_repos, methods=["GET"]),
    Route("/api/repos/browse", api_browse_folder, methods=["POST"]),
    Route("/api/repos/scan", api_scan_repo, methods=["POST"]),
    Route("/api/graph", api_graph, methods=["GET"]),
    Route("/api/node", api_node, methods=["GET"]),
    Route("/api/query", api_query, methods=["POST"]),
    Route("/api/doctor", api_doctor, methods=["GET"]),
    Route("/api/eval", api_eval, methods=["GET"]),
    Mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static"),
]

app = Starlette(debug=False, routes=routes)


def main() -> None:
    print("Starting RepoDoctor — Neural Codebase Call-Graph & Bug-Trace Studio at http://127.0.0.1:8002")
    uvicorn.run(app, host="127.0.0.1", port=8002, log_level="info")


if __name__ == "__main__":
    main()
