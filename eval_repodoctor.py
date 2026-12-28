"""Automated Code-RAG Evaluation comparing Naive BM25 vs Symbol Hybrid vs Graph-Augmented RAG."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from repodoctor.graph import CodeGraph
from repodoctor.rag import CodeRAG

PROJECT_ROOT = Path(__file__).resolve().parent
SCRATCH_ROOT = PROJECT_ROOT.parent

BENCHMARK_QUERIES: list[dict[str, Any]] = [
    # mini-gpt (SentinelGPT)
    {"id": "mg1", "repo": "mini-gpt", "question": "Trace how a log line from the browser gets scanned for anomalies", "expected": ["web/app.js::runAnomalyScan", "server.py::api_anomaly_scan", "anomaly.py::score_line"]},
    {"id": "mg2", "repo": "mini-gpt", "question": "Where is causal attention masking implemented and applied?", "expected": ["gpt.py::Head.forward", "gpt.py::GPTLanguageModel.forward"]},
    {"id": "mg3", "repo": "mini-gpt", "question": "How are model checkpoints loaded safely from disk?", "expected": ["gpt.py::load_checkpoint", "server.py::ModelCache.get"]},
    {"id": "mg4", "repo": "mini-gpt", "question": "Trace batch log scanning from the UI to PyTorch scoring", "expected": ["web/app.js::runBatchScan", "server.py::api_anomaly_batch", "anomaly.py::score_line"]},
    {"id": "mg5", "repo": "mini-gpt", "question": "Where are ROC-AUC and leak-free val P99 thresholds calculated?", "expected": ["anomaly.py::compute_roc_auc", "anomaly.py::calibrate_val_thresholds", "evaluate.py::run_evaluation"]},
    {"id": "mg6", "repo": "mini-gpt", "question": "How does live token streaming work from browser to GPT?", "expected": ["web/app.js::startStreamGeneration", "server.py::api_generate_stream", "gpt.py::GPTLanguageModel.stream_generate"]},
    {"id": "mg7", "repo": "mini-gpt", "question": "What happens when a user clicks Mutate and Verify in Attention Lab?", "expected": ["server.py::api_causal_test", "gpt.py::GPTLanguageModel.forward"]},
    {"id": "mg8", "repo": "mini-gpt", "question": "How does the demo web app middleware ship logs to SentinelGPT?", "expected": ["demo_app_integration.py::SentinelLogMiddleware.dispatch", "server.py::api_anomaly_scan"]},
    # production-rag-eval (CiteGuard RAG)
    {"id": "rg1", "repo": "production-rag-eval", "question": "Trace asking a question from the browser through hybrid search and refusal", "expected": ["web/app.js::askQuestion", "server.py::api_query", "rag/pipeline.py::RAGEngine.query", "rag/generator.py::synthesize_grounded_answer"]},
    {"id": "rg2", "repo": "production-rag-eval", "question": "Where are PDF footers stripped and paragraphs chunked?", "expected": ["rag/chunking.py::load_document_pages", "rag/chunking.py::build_contextual_paragraph_chunks"]},
    {"id": "rg3", "repo": "production-rag-eval", "question": "How does Reciprocal Rank Fusion combine BM25 and SVD embeddings?", "expected": ["rag/retrieval.py::reciprocal_rank_fusion", "rag/pipeline.py::RAGEngine.query"]},
    {"id": "rg4", "repo": "production-rag-eval", "question": "Where are citations and numbers checked for faithfulness?", "expected": ["rag/generator.py::verify_answer_faithfulness", "rag/generator.py::synthesize_grounded_answer"]},
    {"id": "rg5", "repo": "production-rag-eval", "question": "Trace opening a full source page modal from a citation click", "expected": ["web/app.js::openPageReader", "server.py::api_page", "rag/pipeline.py::RAGEngine.get_page"]},
    {"id": "rg6", "repo": "production-rag-eval", "question": "Where are user feedback ratings and eval suite promotions saved?", "expected": ["web/app.js::submitFeedback", "server.py::api_feedback_post"]},
]


def run_benchmark() -> dict[str, Any]:
    engines: dict[str, CodeRAG] = {}
    for repo_name in ("mini-gpt", "production-rag-eval"):
        p = SCRATCH_ROOT / repo_name
        if p.exists():
            engines[repo_name] = CodeRAG(CodeGraph(p, repo_id=repo_name))

    modes = ("naive_bm25", "symbol_hybrid", "graph_rag")
    summary: dict[str, Any] = {}
    details: dict[str, list[dict[str, Any]]] = {}

    for mode in modes:
        r1_list: list[float] = []
        r5_list: list[float] = []
        mrr_list: list[float] = []
        lat_list: list[float] = []
        rows: list[dict[str, Any]] = []
        for q in BENCHMARK_QUERIES:
            eng = engines.get(q["repo"])
            if not eng:
                continue
            res = eng.query(q["question"], mode=mode, top_k=5)
            got_ids = [r["id"] for r in res["results"]]
            exp = set(q["expected"])
            hits = [i + 1 for i, gid in enumerate(got_ids) if gid in exp]
            r1 = 1.0 if (got_ids and got_ids[0] in exp) else 0.0
            r5 = len(hits) / max(len(exp), 1)
            mrr = (1.0 / hits[0]) if hits else 0.0
            r1_list.append(r1)
            r5_list.append(r5)
            mrr_list.append(mrr)
            lat_list.append(res["latency_ms"])
            rows.append({"id": q["id"], "repo": q["repo"], "question": q["question"], "hit_at_1": bool(r1), "recall_at_5": round(r5, 3), "mrr": round(mrr, 3), "got_top": got_ids[0] if got_ids else "none"})
        summary[mode] = {
            "hit_at_1": round(float(np.mean(r1_list)), 4) if r1_list else 0.0,
            "multi_hop_recall_at_5": round(float(np.mean(r5_list)), 4) if r5_list else 0.0,
            "mrr": round(float(np.mean(mrr_list)), 4) if mrr_list else 0.0,
            "avg_latency_ms": round(float(np.mean(lat_list)), 2) if lat_list else 0.0,
            "query_count": len(r1_list),
        }
        details[mode] = rows

    out = {"summary": summary, "details": details}
    out_path = PROJECT_ROOT / "reports" / "eval_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    rep = run_benchmark()
    print("=== RepoDoctor Code-RAG Benchmark (14 Multi-Hop Questions across 2 Real Repos) ===")
    for mode, m in rep["summary"].items():
        print(
            f"{mode:15s} | Hit@1={m['hit_at_1']*100:5.1f}% | Multi-Hop R@5={m['multi_hop_recall_at_5']*100:5.1f}% "
            f"| MRR={m['mrr']:.3f} | Avg={m['avg_latency_ms']:.2f}ms"
        )
