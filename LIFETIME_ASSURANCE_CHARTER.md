# Beebo Culinary Library — Lifetime Assurance Charter

This charter defines the non-negotiable quality, reproducibility, and verification standards for the cookbook digitization and structuring engine.

## 1. Core Invariants
- **Zero rubric weakening:** Never weaken audit rules, tag guardrails, or test assertions to manufacture a pass.
- **Zero silent drops:** Every structured-card compilation failure is retried with bumped context/timeout and logged explicitly.
- **Quantity conservation:** Every compiled 14-key structured card must conserve printed quantities and numeric tokens from its source recipe.
- **Deterministic time reconciliation:** Active-heat cook times and passive rest/chill times are reconciled deterministically against method steps so brief prep steps never overwrite the main cook duration.
- **Self-contained book artifacts:** Each book's `_work/omni_cards.json` stores `body_sha`, `schema_version`, `model_digest`, and the 14-key structured payload so library indexes can be rebuilt from the book folders alone.
- **Idle VRAM discipline:** Unload local models on completion so idle VRAM returns to `0 MB`.

## 2. Canonical Single-Book Stage Order
1. Pre-window TOC/Index & PDF bookmark hints
2. Windowed segmentation
3. Optical TOC/Index title healing
4. 3-Checklist categorization & lexical attestation
5. Second-Look sweep & LLM judge
6. Lossless Markdown formatting
7. Folio cross-reference wiki-links
8. 14-Key structured Omni sidecar (`body_sha` computed **after** formatting & wiki-links)
9. Visual-ink page verification
10. Full card & schema audit
