"""Graph-Augmented Hybrid Code RAG: Identifier-Aware BM25 + PyTorch SVD + Call-Graph Expansion."""

from __future__ import annotations

import math
import os
import re
import time
from collections import Counter
from typing import Any

import numpy as np
import requests
import torch

from repodoctor.graph import CodeGraph, CodeNode

CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
CODE_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+")
CODE_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "how", "does", "what", "where", "which", "when", "why", "who", "into",
    "about", "break", "breaks", "happens", "change", "changes", "trace", "show",
    "find", "give", "used", "using", "def", "self", "return", "none", "true", "false",
    "import", "const", "let", "var", "async", "await", "function", "class", "if", "else",
    "try", "except", "for", "in", "of", "to", "is", "it", "on", "at", "by", "as", "or",
})


def split_code_tokens(text: str) -> list[str]:
    """Tokenize code keeping exact identifiers AND camelCase/snake_case sub-words."""
    out: list[str] = []
    for raw in CODE_TOKEN_RE.findall(text):
        low = raw.lower()
        if len(low) >= 2 and low not in CODE_STOP:
            out.append(low)
        # Expand snake_case and camelCase parts
        expanded = CAMEL_SPLIT_RE.sub(" ", raw).replace("_", " ").lower().split()
        for part in expanded:
            if len(part) >= 2 and part != low and part not in CODE_STOP:
                out.append(part)
    return out


class CodeRAG:
    """Compares Naive BM25 vs Symbol-Aware Hybrid vs Graph-Augmented Hybrid + Call-Path Tracer."""

    def __init__(self, graph: CodeGraph, device: str = "auto") -> None:
        self.graph = graph
        self.nodes: list[CodeNode] = list(graph.nodes.values())
        self.node_idx: dict[str, int] = {n.id: i for i, n in enumerate(self.nodes)}
        self.device = ("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device

        # Identifier-rich index text (symbol name + file + http routes + docstring + code)
        self.texts = [
            f"{n.file} {n.name} {n.name} {' '.join(n.http_paths)} {n.docstring} {' '.join(n.params)} {n.code[:1600]}"
            for n in self.nodes
        ]
        self.raw_texts = [n.code for n in self.nodes]
        self._fit_bm25()
        self._fit_dense()

    def _fit_bm25(self) -> None:
        self.doc_tf: list[Counter[str]] = []
        self.raw_tf: list[Counter[str]] = []
        df: Counter[str] = Counter()
        raw_df: Counter[str] = Counter()
        for txt, rtxt in zip(self.texts, self.raw_texts):
            toks = split_code_tokens(txt)
            c = Counter(toks)
            self.doc_tf.append(c)
            for t in c:
                df[t] += 1

            rtoks = re.findall(r"[a-z0-9_]+", rtxt.lower())
            rc = Counter(rtoks)
            self.raw_tf.append(rc)
            for t in rc:
                raw_df[t] += 1

        N = max(len(self.nodes), 1)
        self.avg_dl = float(np.mean([sum(c.values()) for c in self.doc_tf])) if self.doc_tf else 1.0
        self.idf = {t: math.log((N - f + 0.5) / (f + 0.5) + 1.0) for t, f in df.items()}
        self.raw_avg_dl = float(np.mean([sum(c.values()) for c in self.raw_tf])) if self.raw_tf else 1.0
        self.raw_idf = {t: math.log((N - f + 0.5) / (f + 0.5) + 1.0) for t, f in raw_df.items()}

    def _fit_dense(self, dim: int = 96) -> None:
        N = len(self.nodes)
        if N == 0:
            self.vocab: dict[str, int] = {}
            self.doc_mat = np.zeros((0, 0), dtype=np.float32)
            self.proj = np.zeros((0, 0), dtype=np.float32)
            self.d_idf = np.zeros(0, dtype=np.float32)
            return
        df: Counter[str] = Counter()
        feats_list: list[Counter[str]] = []
        for txt in self.texts:
            f: Counter[str] = Counter()
            for t in split_code_tokens(txt):
                f[f"t:{t}"] += 1.5
            for tok in re.findall(r"[a-z0-9_]{3,}", txt.lower()):
                p = f"<{tok}>"
                for n in (3, 4):
                    if len(p) >= n:
                        for i in range(len(p) - n + 1):
                            f[f"c:{p[i:i+n]}"] += 0.25
            feats_list.append(f)
            for k in f:
                df[k] += 1

        keys = [k for k, _ in df.most_common(4500)]
        self.vocab = {k: i for i, k in enumerate(keys)}
        mat = np.zeros((N, len(keys)), dtype=np.float32)
        d_idf = np.array([math.log((1 + N) / (1 + df[k])) + 1.0 for k in keys], dtype=np.float32)
        self.d_idf = d_idf
        for r, f in enumerate(feats_list):
            for k, val in f.items():
                col = self.vocab.get(k)
                if col is not None:
                    mat[r, col] = (1.0 + math.log(1.0 + val)) * d_idf[col]
        mat /= np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-8)

        k_dim = min(dim, N, len(keys))
        t_mat = torch.from_numpy(mat).to(self.device)
        with torch.no_grad():
            U, S, Vh = torch.linalg.svd(t_mat, full_matrices=False)
            emb = U[:, :k_dim] * S[:k_dim].unsqueeze(0)
            emb /= torch.clamp(emb.norm(dim=1, keepdim=True), min=1e-8)
            self.doc_mat = emb.cpu().numpy().astype(np.float32)
            self.proj = Vh[:k_dim, :].T.cpu().numpy().astype(np.float32)

    def _bm25(self, query: str, naive: bool = False) -> np.ndarray:
        N = len(self.nodes)
        scores = np.zeros(N, dtype=np.float64)
        if N == 0:
            return scores
        if naive:
            q_toks = re.findall(r"[a-z0-9_]+", query.lower())
            tfs, idf, avg_dl = self.raw_tf, self.raw_idf, self.raw_avg_dl
        else:
            q_toks = split_code_tokens(query)
            tfs, idf, avg_dl = self.doc_tf, self.idf, self.avg_dl
        k1, b = 1.5, 0.75
        for i, c in enumerate(tfs):
            dl = sum(c.values())
            denom_base = k1 * (1 - b + b * dl / max(avg_dl, 1e-6))
            s = 0.0
            for qt in q_toks:
                f = c.get(qt, 0)
                if f > 0:
                    s += idf.get(qt, 0.0) * (f * (k1 + 1)) / (f + denom_base)
            scores[i] = s
        return scores

    def _dense(self, query: str) -> np.ndarray:
        if not self.vocab:
            return np.zeros(len(self.nodes), dtype=np.float64)
        vec = np.zeros(len(self.vocab), dtype=np.float32)
        for t in split_code_tokens(query):
            col = self.vocab.get(f"t:{t}")
            if col is not None:
                vec[col] += 1.5 * self.d_idf[col]
        for tok in re.findall(r"[a-z0-9_]{3,}", query.lower()):
            p = f"<{tok}>"
            for n in (3, 4):
                if len(p) >= n:
                    for i in range(len(p) - n + 1):
                        col = self.vocab.get(f"c:{p[i:i+n]}")
                        if col is not None:
                            vec[col] += 0.25 * self.d_idf[col]
        norm = float(np.linalg.norm(vec))
        if norm > 1e-8:
            vec /= norm
        q_emb = vec @ self.proj
        qn = float(np.linalg.norm(q_emb))
        if qn > 1e-8:
            q_emb /= qn
        return (self.doc_mat @ q_emb).astype(np.float64)

    def _optional_llm_summary(self, question: str, chain_nodes: list[CodeNode]) -> str | None:
        """Optional live LLM synthesis if OLLAMA_HOST or OPENAI_API_KEY is configured."""
        ctx = "\n\n".join(
            f"[{n.file}:{n.start_line}-{n.end_line} {n.name}]\n{n.code[:900]}"
            for n in chain_nodes[:4]
        )
        prompt = (
            "You are RepoDoctor, a concise senior software engineer. "
            "Trace the exact execution flow using ONLY the provided functions and cite file:line.\n\n"
            f"Question: {question}\n\nCode:\n{ctx}"
        )
        ollama = os.environ.get("OLLAMA_HOST")
        if ollama:
            try:
                r = requests.post(
                    f"{ollama.rstrip('/')}/api/generate",
                    json={"model": os.environ.get("OLLAMA_MODEL", "llama3.2"), "prompt": prompt, "stream": False},
                    timeout=15,
                )
                if r.ok:
                    return r.json().get("response", "").strip() or None
            except Exception:
                return None
        return None

    def query(self, question: str, mode: str = "graph_rag", top_k: int = 6) -> dict[str, Any]:
        """mode: 'naive_bm25' | 'symbol_hybrid' | 'graph_rag'"""
        t0 = time.perf_counter()
        if not self.nodes:
            return {"question": question, "mode": mode, "results": [], "flow_chain": [], "answer": "No code symbols indexed.", "latency_ms": 0.0}

        if mode == "naive_bm25":
            raw_s = self._bm25(question, naive=True)
            order = [int(i) for i in np.argsort(-raw_s)[:top_k]]
            max_s = max(float(raw_s[order[0]]), 1e-6) if order else 1.0
            scored = [(i, float(raw_s[i] / max_s), 0.0) for i in order]
        else:
            b = self._bm25(question, naive=False)
            d = self._dense(question)
            # Weighted RRF over identifier-aware BM25 + Dense SVD
            k_rrf = 40
            b_rank = {int(i): r for r, i in enumerate(np.argsort(-b)[:24], start=1)}
            d_rank = {int(i): r for r, i in enumerate(np.argsort(-d)[:24], start=1)}
            base = np.zeros(len(self.nodes), dtype=np.float64)
            q_low = question.lower()
            for i, n in enumerate(self.nodes):
                rrf = (1.2 / (k_rrf + b_rank.get(i, 60))) + (1.0 / (k_rrf + d_rank.get(i, 60)))
                # Exact symbol or route mention boost
                exact = 0.0
                if n.name.split(".")[-1].lower() in q_low and len(n.name) >= 4:
                    exact += 0.03
                if any(p.lower() in q_low for p in n.http_paths):
                    exact += 0.03
                # Downrank unit tests unless user asks about tests
                test_pen = 0.65 if (n.layer == "test" and "test" not in q_low) else 1.0
                base[i] = (rrf + exact) * test_pen

            if mode == "symbol_hybrid":
                order = [int(i) for i in np.argsort(-base)[:top_k]]
                max_s = max(float(base[order[0]]), 1e-6)
                scored = [(i, float(base[i] / max_s), 0.0) for i in order]
            else:
                # Degree-damped 1-hop call-graph expansion (prevents utility hubs like `escapeHtml`
                # from hijacking #1 while boosting true cross-file multi-hop neighbors!)
                seed_idxs = [int(i) for i in np.argsort(-base)[:4]]
                g_boost = np.zeros(len(self.nodes), dtype=np.float64)
                for s_rank, s_i in enumerate(seed_idxs):
                    sid = self.nodes[s_i].id
                    s_val = base[s_i] * (0.85 ** s_rank)
                    out_nbs = self.graph.out_adj.get(sid, [])
                    in_nbs = self.graph.in_adj.get(sid, [])
                    for nb in out_nbs:
                        ni = self.node_idx.get(nb)
                        if ni is not None and self.nodes[ni].layer != "test":
                            deg = max(1, self.nodes[ni].in_degree + self.nodes[ni].out_degree)
                            g_boost[ni] += s_val * 0.22 / math.sqrt(deg)
                    for nb in in_nbs:
                        ni = self.node_idx.get(nb)
                        if ni is not None and self.nodes[ni].layer != "test":
                            deg = max(1, self.nodes[ni].in_degree + self.nodes[ni].out_degree)
                            g_boost[ni] += s_val * 0.18 / math.sqrt(deg)
                # Keep strong seed bonus so graph expansion complements rather than replaces exact matches
                total = base + g_boost
                order = [int(i) for i in np.argsort(-total)[:top_k]]
                max_s = max(float(total[order[0]]), 1e-6)
                scored = [(i, float(total[i] / max_s), float(g_boost[i] / max_s)) for i in order]

        results = []
        top_ids = []
        for idx, sc, boost in scored:
            n = self.nodes[idx]
            top_ids.append(n.id)
            results.append(
                {
                    **n.to_summary(),
                    "score": round(sc, 4),
                    "graph_boost": round(boost, 4),
                    "code_preview": "\n".join(n.code.splitlines()[:10]),
                }
            )

        # Build an ordered multi-hop execution flow chain connecting top retrieved nodes!
        flow_chain: list[dict[str, Any]] = []
        flow_edges: list[dict[str, str]] = []
        if top_ids:
            # Prefer starting from frontend -> api -> core if present in top results
            layer_order = {"frontend": 0, "api": 1, "script": 2, "core": 3, "test": 4}
            ordered = sorted(top_ids[:5], key=lambda nid: layer_order.get(self.nodes[self.node_idx[nid]].layer, 5))
            seen_chain = set()
            for a, b in zip(ordered, ordered[1:]):
                p = self.graph.trace_path(a, b, max_hops=3)
                if len(p) >= 2:
                    for x, y in zip(p, p[1:]):
                        if x not in seen_chain:
                            seen_chain.add(x)
                            flow_chain.append(self.nodes[self.node_idx[x]].to_summary())
                        if y not in seen_chain:
                            seen_chain.add(y)
                            flow_chain.append(self.nodes[self.node_idx[y]].to_summary())
                        ek = (x, y)
                        if ek not in {(e["source"], e["target"]) for e in flow_edges}:
                            kind = "http" if any(ed.source == x and ed.target == y and ed.kind == "http" for ed in self.graph.edges) else "call"
                            flow_edges.append({"source": x, "target": y, "kind": kind})
            if not flow_chain:
                flow_chain = [self.nodes[self.node_idx[nid]].to_summary() for nid in ordered[:4]]

        chain_nodes = [self.graph.nodes[c["id"]] for c in flow_chain]
        llm_answer = self._optional_llm_summary(question, chain_nodes) if mode == "graph_rag" else None
        if llm_answer:
            answer = llm_answer
            synth_mode = "llm"
        else:
            synth_mode = "graph_trace"
            if flow_chain:
                steps_txt = " → ".join(f"`{c['name']}` ({c['file']}:{c['start_line']})" for c in flow_chain[:5])
                lead = flow_chain[0]
                br = self.graph.blast_radius(lead["id"], max_depth=1)
                answer = (
                    f"Traced execution chain: {steps_txt}. "
                    f"Primary symbol `{lead['name']}` ({lead['layer']} layer, complexity {lead['complexity']}) "
                    f"has {len(br['upstream'])} direct caller(s) and calls {len(br['downstream'])} downstream symbol(s)."
                )
            else:
                answer = "No matching code symbols found."

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "question": question,
            "mode": mode,
            "synth_mode": synth_mode,
            "answer": answer,
            "results": results,
            "flow_chain": flow_chain[:6],
            "flow_edges": flow_edges,
            "latency_ms": round(elapsed_ms, 2),
        }
