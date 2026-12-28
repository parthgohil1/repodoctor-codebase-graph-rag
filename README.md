# RepoDoctor — Neural Codebase Call-Graph RAG & Bug-Trace Studio

An interactive **AST-powered Call-Graph RAG, Blast-Radius Tracer, and Static Bug-Fix Studio** built in Python, PyTorch (CUDA/CPU), NumPy, Starlette, and animated SVG/JavaScript.

Unlike plain `Ctrl+F` or naive PDF Q&A, **RepoDoctor** actually parses your codebase's syntax tree, **links JavaScript `fetch('/api/...')` calls directly to Python route handlers**, visualizes live animated call pulses across layers, traces multi-hop execution flows, computes upstream/downstream blast radius, and hunts real static bugs with suggested fix diffs.

## Screenshots

### Grafana-Style Dashboard & Interactive Call-Graph Galaxy
![RepoDoctor Dashboard & Call-Graph Galaxy](docs/dashboard-galaxy.png)

### Health Doctor (`91/100 Grade A` on SentinelGPT)
![RepoDoctor Health Doctor](docs/health-doctor.png)

## Quick Start

```powershell
pip install -r requirements.txt

# Run the 14-question multi-hop Code-RAG benchmark across mini-gpt & production-rag-eval
python eval_repodoctor.py

# Launch the interactive Call-Graph Galaxy Studio
python server.py
# Open http://127.0.0.1:8002

# Run unit & API tests
python -m unittest discover -s tests -v
```

## Features & Tabs
- **Grafana-Style Dark Observability Dashboard:** Dark `#0b0d11` canvas with `#14171d` panels, orange/green/blue/purple/red status accents, 5 stat panels with inline sparklines, and a Layer Distribution Bar Gauge.
- **Dashboard & Galaxy:** Draggable, zoomable, pannable animated SVG constellation with live photon flow pulses, cross-language JS↔Py HTTP links, pulsing warning radar rings, hover neighborhood lighting, and a slide-over Code & Blast-Radius Inspector drawer.
  - **Separate Page Scroll vs Galaxy Dive Mode:** Defaults to **Page Scroll Mode** so scrolling over the galaxy scrolls the page normally. Click **⌖ Dive Into Galaxy** (or hold `Ctrl` + scroll) to zoom/pan the galaxy; press **`Esc`** or click **✕ Exit Galaxy** to return to page scrolling.
- **Trace & Diagnose:** Graph-augmented hybrid Code-RAG (`camelCase`/`snake_case` BM25 + PyTorch SVD + degree-damped call-graph expansion) rendering an animated multi-hop execution flow chain + side-by-side Naive BM25 vs Graph-RAG comparison.
- **Health Doctor:** Real AST static analyzer (`except: pass`, bare `except`, dynamic `eval`/`exec`, `torch.load` without `weights_only=True`, `shell=True`, missing `timeout=`, complexity/length hotspots) with radial Health Gauge and unified diff fix patches.
- **Eval & Load Repo:** Click **📁 Add Local Repo** (header) or **📁 Browse Folder…** to open a native OS folder picker (via `POST /api/repos/browse`), or paste any local Python/JS/TS directory path to scan & graph it live, alongside the benchmark chart.
