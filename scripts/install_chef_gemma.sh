#!/usr/bin/env bash
# One-command installer for Chef Gemma V3.2 (16 GB VRAM) or 8 GB fallback.
set -euo pipefail

HF_REPO="${BEEBO_CHEF_HF_REPO:-hf.co/hazejulianhaze/chef-gemma-v3.2-GGUF}"
FALLBACK_MODEL="${BEEBO_FALLBACK_MODEL:-gemma4:12b}"

if ! command -v ollama >/dev/null 2>&1; then
  echo "Error: 'ollama' is not installed. Install it from https://ollama.com first." >&2
  exit 1
fi

if [[ "${1:-}" == "--lite" ]]; then
  echo "Pulling 8 GB VRAM fallback model (${FALLBACK_MODEL})..."
  ollama pull "${FALLBACK_MODEL}"
  echo "Done. Run with: BEEBO_CHEF_MODEL=${FALLBACK_MODEL} python3 server.py"
  exit 0
fi

if ollama list | awk 'NR>1 {print $1}' | grep -qE '^chef-gemma(:|$)'; then
  echo "chef-gemma is already installed in local Ollama."
  exit 0
fi

echo "Pulling Chef Gemma V3.2 (~14 GB, requires 16 GB VRAM) from ${HF_REPO}..."
ollama pull "${HF_REPO}"
echo "Tagging ${HF_REPO} -> chef-gemma:latest..."
ollama cp "${HF_REPO}" chef-gemma:latest
echo "Chef Gemma V3.2 installed as 'chef-gemma'. Start the library with: python3 server.py"
