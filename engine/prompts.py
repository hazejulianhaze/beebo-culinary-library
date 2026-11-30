"""Dual-tier prompt templates for Beebo: Culinary Library.

- Tier 1 (`chef-gemma` V3.2 fine-tune, 16 GB VRAM): Uses compact `[TASK: ...]`
  headers that the fine-tuned model responds to natively with strict JSON.
- Tier 2 (Stock Ollama fallback — e.g. `gemma4:12b`, `qwen3.5:9b`, 8 GB VRAM):
  Uses explicit self-contained JSON schema instructions so standard local
  models work out of the box without fine-tuned weights.
"""
from __future__ import annotations

import json

PROTEIN_VOCAB = (
    "beef", "pork", "poultry", "lamb", "game", "seafood",
    "egg", "dairy", "legume", "tofu-tempeh", "none",
)
DISH_FORM_VOCAB = (
    "soup", "stew", "salad", "sandwich", "pasta-noodle", "rice-grain",
    "bread", "pizza-flatbread", "pastry", "cake", "cookie-bar", "tart",
    "pudding-custard", "frozen-dessert", "sauce-condiment", "seasoning-blend",
    "beverage", "preserve-pickle", "vegetable-side", "main-plate", "snack-appetizer",
)
COOK_STYLE_VOCAB = (
    "roast", "bake", "braise", "simmer", "fry", "saute", "grill-smoke",
    "steam-poach", "raw-cured", "chill-freeze", "ferment",
)
DIETARY_VOCAB = (
    "vegetarian", "vegan", "gluten-free", "dairy-free", "nut-free",
)

OMNI_14_KEYS = (
    "title",
    "headnote",
    "yield_text",
    "servings",
    "prep_time_min",
    "cook_time_min",
    "passive_time_min",
    "total_time_min",
    "equipment",
    "dietary_flags",
    "proteins",
    "dish_forms",
    "cook_styles",
    "ingredient_groups",
    "steps",
)


def is_chef_gemma_model(model: str) -> bool:
    return "chef-gemma" in (model or "").strip().lower()


def build_segment_window_prompt(pages: list[tuple[int, str]], *, compact: bool) -> str:
    win_lines = []
    for pg, txt in pages:
        snippet = (txt or "").strip()[:3200]
        win_lines.append(f"=== PAGE {pg} ===\n{snippet}")
    window_blob = "\n\n".join(win_lines)

    if compact:
        return (
            "[TASK: SEGMENT_WINDOW]\n"
            "Return JSON {\"recipes\": [{\"title\": str, \"start_page\": int, \"end_page\": int, "
            "\"kind\": \"recipe\"|\"subrecipe\"}], \"non_recipe_pages\": [int]}.\n\n"
            f"{window_blob}"
        )
    return (
        "You are a cookbook page segmenter. Read the numbered OCR pages below and "
        "identify every genuine recipe (and standalone sub-recipe), ignoring tables of "
        "contents, indexes, essays, and blank/photo-only pages.\n"
        "Respond ONLY with valid JSON matching:\n"
        "{\"recipes\": [{\"title\": \"Exact Dish Title\", \"start_page\": 12, \"end_page\": 13, "
        "\"kind\": \"recipe\"}], \"non_recipe_pages\": [10, 11]}\n\n"
        f"{window_blob}"
    )


def build_categorize_batch_prompt(items: list[dict], *, compact: bool) -> str:
    payload = json.dumps(
        [{"id": it["id"], "title": it["title"], "body": (it.get("body") or "")[:1800]} for it in items],
        ensure_ascii=False,
    )
    if compact:
        return (
            "[TASK: CATEGORIZE_BATCH]\n"
            f"Allowed proteins={list(PROTEIN_VOCAB)}, dish_forms={list(DISH_FORM_VOCAB)}, "
            f"cook_styles={list(COOK_STYLE_VOCAB)}, dietary_flags={list(DIETARY_VOCAB)}.\n"
            "Return JSON {\"items\": [{\"id\": str, \"proteins\": [str], \"dish_forms\": [str], "
            "\"cook_styles\": [str], \"dietary_flags\": [str]}]}.\n\n"
            f"{payload}"
        )
    return (
        "Assign culinary tags to each recipe based strictly on its actual ingredients and method.\n"
        f"- proteins: subset of {list(PROTEIN_VOCAB)}\n"
        f"- dish_forms: subset of {list(DISH_FORM_VOCAB)}\n"
        f"- cook_styles: subset of {list(COOK_STYLE_VOCAB)}\n"
        f"- dietary_flags: subset of {list(DIETARY_VOCAB)}\n"
        "Respond ONLY with valid JSON: {\"items\": [{\"id\": \"...\", \"proteins\": [], "
        "\"dish_forms\": [], \"cook_styles\": [], \"dietary_flags\": []}]}\n\n"
        f"RECIPES:\n{payload}"
    )


def build_omni_card_prompt(title: str, markdown_body: str, *, compact: bool) -> str:
    body = (markdown_body or "").strip()[:5500]
    schema_hint = (
        "{\"title\": str, \"headnote\": str, \"yield_text\": str, \"servings\": int|null, "
        "\"prep_time_min\": int|null, \"cook_time_min\": int|null, \"passive_time_min\": int|null, "
        "\"total_time_min\": int|null, \"equipment\": [str], \"dietary_flags\": [str], "
        "\"proteins\": [str], \"dish_forms\": [str], \"cook_styles\": [str], "
        "\"ingredient_groups\": [{\"heading\": str, \"items\": [str]}], \"steps\": [str]}"
    )
    if compact:
        return (
            "[TASK: STRUCTURE_CARD_OMNI]\n"
            "Preserve every ingredient quantity and unit verbatim from the text. "
            f"Return strict JSON matching {schema_hint}.\n\n"
            f"# {title}\n{body}"
        )
    return (
        "Compile this recipe card into structured JSON. CRITICAL RULE: Do NOT alter, "
        "convert, round, or invent any ingredient number, fraction, or measurement — copy "
        "ingredient lines faithfully from the recipe text.\n"
        f"Respond ONLY with valid JSON matching:\n{schema_hint}\n\n"
        f"# {title}\n{body}"
    )


def build_second_look_judge_prompt(card_text: str, checks: list[dict], ocr_context: str, *, compact: bool) -> str:
    concerns = json.dumps(checks, ensure_ascii=False)
    ctx = (ocr_context or "").strip()[:3000]
    if compact:
        return (
            "[TASK: SECOND_LOOK_JUDGE]\n"
            "Return JSON {\"verdict\": \"fine\"|\"needs_fixing\", \"reason\": str}.\n"
            f"CONCERNS: {concerns}\n\nCARD:\n{card_text[:3000]}\n\nRAW_OCR:\n{ctx}"
        )
    return (
        "You are a cookbook quality-control judge. Compare the extracted recipe card "
        "against the automated check notes and raw page OCR. Decide if the card is "
        "actually 'fine' (harmless cookbook quirk) or 'needs_fixing' (genuine missing "
        "ingredient, truncated step, or scan error).\n"
        "Respond ONLY with valid JSON: {\"verdict\": \"fine\"|\"needs_fixing\", \"reason\": \"...\"}\n\n"
        f"CONCERNS: {concerns}\n\nCARD:\n{card_text[:3000]}\n\nRAW_OCR:\n{ctx}"
    )
