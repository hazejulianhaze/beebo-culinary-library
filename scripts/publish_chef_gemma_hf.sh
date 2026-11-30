#!/usr/bin/env bash
# Maintainer helper: exports local 'chef-gemma:latest' GGUF blob from Ollama
# and uploads it to a public Hugging Face GGUF repository (free hosting for 14 GB weights,
# directly pullable via `ollama pull hf.co/<user>/chef-gemma-v3.2-GGUF`).
#
# Usage:
#   HF_REPO_ID="hazejulianhaze/chef-gemma-v3.2-GGUF" ./scripts/publish_chef_gemma_hf.sh
set -euo pipefail

HF_REPO_ID="${HF_REPO_ID:-hazejulianhaze/chef-gemma-v3.2-GGUF}"
SOURCE_MODEL="${SOURCE_MODEL:-chef-gemma:latest}"

BLOB_PATH="$(ollama show "${SOURCE_MODEL}" --modelfile | awk '/^FROM / {print $2; exit}')"
if [[ -z "${BLOB_PATH}" || ! -f "${BLOB_PATH}" ]]; then
  echo "Error: Could not locate local GGUF blob for ${SOURCE_MODEL}." >&2
  exit 1
fi

echo "Located GGUF blob: ${BLOB_PATH}"
if ! command -v hf >/dev/null 2>&1 && ! command -v huggingface-cli >/dev/null 2>&1; then
  echo "Install Hugging Face CLI first: pip install -U 'huggingface_hub[cli]' && hf auth login" >&2
  exit 1
fi

CLI_BIN="$(command -v hf || command -v huggingface-cli)"
TMP_STAGE="$(mktemp -d)"
trap 'rm -rf "${TMP_STAGE}"' EXIT

ln -s "${BLOB_PATH}" "${TMP_STAGE}/chef-gemma-v3.2-q4_k_s.gguf"
cp "$(dirname "$0")/../models/Modelfile.chef-gemma" "${TMP_STAGE}/Modelfile"

cat > "${TMP_STAGE}/README.md" <<EOF
---
license: apache-2.0
base_model: google/gemma-4-26b-a4b-it
tags:
  - gguf
  - ollama
  - culinary
  - recipes
  - gemma4
---

# Chef Gemma V3.2 (GGUF)

Fine-tuned Gemma 4 26B-A4B Mixture-of-Experts culinary model for **Beebo: Culinary Library** (\`Q4_K_S\`, ~14 GB VRAM).
Handles multi-page recipe window segmentation, 3-checklist culinary taxonomy, 14-key structured card compilation, and Second Look quality auditing.

## Quick Start with Ollama

\`\`\`bash
ollama pull hf.co/${HF_REPO_ID}
ollama cp hf.co/${HF_REPO_ID} chef-gemma:latest
\`\`\`
EOF

echo "Uploading Chef Gemma V3.2 GGUF + model card to https://huggingface.co/${HF_REPO_ID} ..."
if [[ "$(basename "${CLI_BIN}")" == "hf" ]]; then
  "${CLI_BIN}" repo create "${HF_REPO_ID}" --type model --exist-ok
  "${CLI_BIN}" upload "${HF_REPO_ID}" "${TMP_STAGE}" . --repo-type model
else
  "${CLI_BIN}" repo create "${HF_REPO_ID}" --type model -y || true
  "${CLI_BIN}" upload "${HF_REPO_ID}" "${TMP_STAGE}" . --repo-type model
fi
echo "Published! Anyone can now run: ./scripts/install_chef_gemma.sh"
