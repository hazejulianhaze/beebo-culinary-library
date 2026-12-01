#!/usr/bin/env bash
# Streams local 'chef-gemma:latest' GGUF blob directly from Ollama's blob store
# to Hugging Face Hub (zero /tmp disk copy, uses hf_xet fast upload when installed).
#
# Usage:
#   ./scripts/publish_chef_gemma_hf.sh
#   (Optional: HF_REPO_ID="username/chef-gemma-v3.2-GGUF" PRIVATE=1 ./scripts/publish_chef_gemma_hf.sh)
set -euo pipefail

SOURCE_MODEL="${SOURCE_MODEL:-chef-gemma:latest}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

BLOB_PATH="$(ollama show "${SOURCE_MODEL}" --modelfile | awk '/^FROM / {print $2; exit}')"
if [[ -z "${BLOB_PATH}" || ! -f "${BLOB_PATH}" ]]; then
  echo "Error: Could not locate local GGUF blob for ${SOURCE_MODEL}." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
MODELFILE_PATH="${SCRIPT_DIR}/../models/Modelfile.chef-gemma"

BLOB_PATH="${BLOB_PATH}" MODELFILE_PATH="${MODELFILE_PATH}" "${PYTHON_BIN}" - <<'PY'
import os
import sys
from pathlib import Path

try:
    from huggingface_hub import HfApi
except ImportError:
    print("Error: huggingface_hub not installed. Run: pip install -U huggingface_hub", file=sys.stderr)
    raise SystemExit(1)

api = HfApi()
try:
    who = api.whoami()
except Exception as exc:
    print(f"Error: Not logged in to Hugging Face ({exc}). Run `hf auth login` first.", file=sys.stderr)
    raise SystemExit(1)

username = who.get("name") or "user"
repo_id = os.environ.get("HF_REPO_ID") or f"{username}/chef-gemma-v3.2-GGUF"
private = os.environ.get("PRIVATE", "0") == "1"
blob_path = Path(os.environ["BLOB_PATH"])
modelfile_path = Path(os.environ["MODELFILE_PATH"])

print(f"Authenticated as: {username}", flush=True)
print(f"Ensuring Hugging Face model repo exists: {repo_id} (private={private})...", flush=True)
api.create_repo(repo_id=repo_id, repo_type="model", private=private, exist_ok=True)

readme = f"""---
license: apache-2.0
base_model: google/gemma-4-26b-a4b-it
library_name: gguf
tags:
  - gguf
  - ollama
  - culinary
  - recipes
  - gemma4
---

# Chef Gemma V3.2 (GGUF)

Fine-tuned **Gemma 4 26B-A4B Mixture-of-Experts** culinary model (`Q4_K_S`, ~14 GB VRAM) built for **[Beebo: Culinary Library](https://github.com/hazejulianhaze/beebo-culinary-library)**.

Trained for deterministic local cookbook processing:
- Overlapping multi-page recipe window segmentation (`[TASK: SEGMENT_WINDOW]`)
- 3-checklist culinary taxonomy (`[TASK: CATEGORIZE_BATCH]`)
- 14-key structured card compilation (`[TASK: STRUCTURE_CARD_OMNI]`)
- Second Look quality auditing (`[TASK: SECOND_LOOK_JUDGE]`)

## Quick Start with Ollama

```bash
ollama pull hf.co/{repo_id}
ollama cp hf.co/{repo_id} chef-gemma:latest
```
"""

print("Uploading README.md and Modelfile...", flush=True)
api.upload_file(
    path_or_fileobj=readme.encode("utf-8"),
    path_in_repo="README.md",
    repo_id=repo_id,
    repo_type="model",
)
if modelfile_path.is_file():
    api.upload_file(
        path_or_fileobj=str(modelfile_path),
        path_in_repo="Modelfile",
        repo_id=repo_id,
        repo_type="model",
    )

size_gb = blob_path.stat().st_size / (1024 ** 3)
print(f"Streaming GGUF weights ({size_gb:.2f} GiB) directly from {blob_path} -> {repo_id}/chef-gemma-v3.2-q4_k_s.gguf ...", flush=True)
api.upload_file(
    path_or_fileobj=str(blob_path),
    path_in_repo="chef-gemma-v3.2-q4_k_s.gguf",
    repo_id=repo_id,
    repo_type="model",
)
print(f"\nSUCCESS! Published at: https://huggingface.co/{repo_id}", flush=True)
print(f"Ollama pull command:   ollama pull hf.co/{repo_id}", flush=True)
PY
