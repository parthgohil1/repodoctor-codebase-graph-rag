"""Unit & API tests for RepoDoctor AST Call-Graph, Health Doctor, and Graph-RAG."""

from __future__ import annotations

import unittest
from pathlib import Path

from starlette.testclient import TestClient

from repodoctor.doctor import run_health_doctor
from repodoctor.graph import CodeGraph
from repodoctor.rag import CodeRAG
from server import app

SCRATCH = Path(__file__).resolve().parent.parent.parent


class TestRepoDoctorCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.graph = CodeGraph(SCRATCH / "production-rag-eval", repo_id="production-rag-eval")
        cls.rag = CodeRAG(cls.graph, device="cpu")
        cls.doctor = run_health_doctor(cls.graph)

    def test_cross_language_http_edges_extracted(self) -> None:
        s = self.graph.summary()
        self.assertGreater(s["node_count"], 50)
        self.assertGreater(s["edge_count"], 80)
        self.assertGreaterEqual(s["cross_language_edges"], 5)
        # Ensure JS askQuestion -> Python api_query edge exists
        http_edges = [(e.source, e.target) for e in self.graph.edges if e.kind == "http"]
        self.assertTrue(any("askQuestion" in src and "api_query" in tgt for src, tgt in http_edges))

    def test_blast_radius_and_trace_path(self) -> None:
        br = self.graph.blast_radius("server.py::api_query", max_depth=2)
        self.assertGreaterEqual(len(br["upstream"]), 1)
        self.assertGreaterEqual(len(br["downstream"]), 1)
        path = self.graph.trace_path("web/app.js::askQuestion", "server.py::api_query", max_hops=3)
        self.assertEqual(path[0], "web/app.js::askQuestion")
        self.assertEqual(path[-1], "server.py::api_query")

    def test_health_doctor_ignores_torch_model_eval(self) -> None:
        mg_graph = CodeGraph(SCRATCH / "mini-gpt", repo_id="mini-gpt")
        mg_doc = run_health_doctor(mg_graph)
        # PyTorch's model.eval() must NOT be misclassified as Python's dynamic eval()!
        self.assertEqual(mg_doc["counts"]["critical"], 0)
        self.assertGreater(mg_doc["health_score"], 50)

    def test_graph_rag_query_returns_flow_chain(self) -> None:
        res = self.rag.query("Trace asking a question from browser to api_query", mode="graph_rag", top_k=6)
        self.assertGreaterEqual(len(res["results"]), 4)
        self.assertGreaterEqual(len(res["flow_chain"]), 2)
        self.assertGreater(res["latency_ms"], 0.0)


class TestRepoDoctorAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def test_endpoints(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/static/styles.css").status_code, 200)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)

        repos = self.client.get("/api/repos")
        self.assertEqual(repos.status_code, 200)
        ids = [r["id"] for r in repos.json()["repos"]]
        self.assertIn("mini-gpt", ids)
        self.assertIn("production-rag-eval", ids)

        g = self.client.get("/api/graph?repo=mini-gpt")
        self.assertEqual(g.status_code, 200)
        self.assertGreater(len(g.json()["nodes"]), 20)

        q = self.client.post("/api/query", json={"repo": "mini-gpt", "question": "Trace anomaly scan", "mode": "graph_rag"})
        self.assertEqual(q.status_code, 200)
        self.assertGreaterEqual(len(q.json()["results"]), 3)

        doc = self.client.get("/api/doctor?repo=mini-gpt")
        self.assertEqual(doc.status_code, 200)
        self.assertIn("health_score", doc.json())

        ev = self.client.get("/api/eval")
        self.assertEqual(ev.status_code, 200)
        self.assertIn("graph_rag", ev.json()["summary"])


if __name__ == "__main__":
    unittest.main()
