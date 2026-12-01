# Beebo: Culinary Library

A local, offline cookbook press and PDF-first recipe library.

Drop DRM-free `.pdf` or `.epub` cookbooks onto the 5-pass Press to build a searchable index of recipe cards, dish clusters, and 14-key metadata that **jump you straight to the real cookbook page in the PDF viewer** — with optional `< 1 ms` Share Cards and a 3D Batch-Scale Drum beside the page when you want to scale or print.

> **Scope note:** Opinionated, Linux-first local tool — bring your own working [Ollama](https://ollama.com) setup; shared as-is.

---

## Features

- **5-Pass Local Ingest ("AI Proposes, Deterministic Code Verifies")**
  1. **Pre-Flight & Ink Gate**: Converts EPUBs safely (stripping white-on-white CSS and font locks) and pixel-checks rendered pages so blank renders never slip through silently.
  2. **OCR & Text Cleanup**: Repairs ligature drops (`fi`/`fl`), split scan fractions (`1 / 2` -> `1/2`), metric-paired corrupted OCR fraction symbols (`14g (% oz)` -> `14g (1/2 oz)`), and repeated OCR stutters.
  3. **Windowed Segmentation & 3-Checklist Tagging**: Maps multi-page recipe boundaries (automatically trimming visually blank pages) and tags dishes across **protein**, **dish form**, **cook style**, and **dietary flags**, backed by deterministic culinary guardrails (tea isn't soup; pizza sauce isn't bread; spiralized vegetable "spaghetti" isn't grain pasta; vegan recipes never keep meat tags).
  4. **14-Key Omni Compilation + Quantity Guard**: Compiles structured ingredient groups, steps, times, yield, headnote, and equipment, rejecting any output where a number drifts from the source text.
  5. **Second Look Auto-Polish, Reversible Set-Aside Shelf, & `0 MB` Idle VRAM**: Applies verified boundary/fraction repairs with an undo journal, distinguishes sibling variations from duplicate bodies, lets you set non-recipe pages aside reversibly without deleting files, indexes SQLite FTS5 + canonical Dish Families, and immediately unloads Ollama back to `0 MB` VRAM.
- **Tactile Hardware UI (Zero npm / Zero Build Step)**
  - **3D Mechanical Batch-Scale Drum (`0.5×` to `4×`)**: Flick or scroll the cylindrical wheel inside any recipe to scale quantities into clean culinary fractions (`1/4`, `1/3`, `1/2`, `3/4`, `1 1/2`).
  - **3D Dinner Spin Reel**: Spin through matching dishes on your shelf when deciding what to cook.
  - **Built-in Step Timer Pill**: Click any Prep / Cook / Passive time badge to start a live countdown right in the top bar.
  - **6 Dial Color Schemes + WebGL Aurora Smoke + Reduced-Motion (`hp-mode`)**.

---

## Quick Start

The library server runs on **100% Python 3.10+ standard library** and starts with a **clean, empty shelf** (an optional 1896 public-domain demo book can be loaded or removed in one click from the UI):

```bash
python3 server.py
```

Open `http://127.0.0.1:8770` in your browser.

To enable `.pdf` and `.epub` extraction + visual-ink pixel checks for the Press:

```bash
pip install -r requirements-optional.txt
```

---

## Installing `Chef Gemma V3.2` (or 8 GB Fallback)

GitHub caps individual Git files at 100 MB, so the `14 GB` [`Chef Gemma V3.2` GGUF weights live on Hugging Face](https://huggingface.co/hazejulianhaze/chef-gemma-v3.2-GGUF) (pulled natively by Ollama in one command):

```bash
# 16 GB VRAM tier — pulls hf.co/hazejulianhaze/chef-gemma-v3.2-GGUF and tags chef-gemma:latest
./scripts/install_chef_gemma.sh

# Or pull directly via Ollama:
ollama pull hf.co/hazejulianhaze/chef-gemma-v3.2-GGUF
ollama cp hf.co/hazejulianhaze/chef-gemma-v3.2-GGUF chef-gemma:latest

# 8 GB VRAM tier — pulls stock gemma4:12b fallback (uses full JSON prompts automatically)
./scripts/install_chef_gemma.sh --lite
```

You can also ingest cookbooks from the terminal:

```bash
python3 ingest_book.py /path/to/cookbook.pdf --title "My Family Binder"
# Or run purely offline without Ollama (0 MB VRAM heuristic mode):
python3 ingest_book.py /path/to/notes.md --offline
```

---

## Running Tests

```bash
pytest -q
```

---

## License

Code released under the [MIT License](LICENSE). `Chef Gemma V3.2` weights inherit the Apache 2.0 license of Google's Gemma 4 base model. Starter recipes in `sample_vault/` are adapted from Fannie Merritt Farmer's *The Boston Cooking-School Cook Book* (1896, public domain).
