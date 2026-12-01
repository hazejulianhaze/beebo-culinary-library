"""Exact V3.2 57-Tag Bank and `/api/chat` Task Contracts for Chef Gemma V3.2
(with self-contained fallback system prompts for stock 8 GB Ollama models)."""
from __future__ import annotations

import json

# --- Canonical 57-Tag Bank (32 Dish Types + 17 Main Ingredients + 8 Cooking Styles) ---
DISH_TYPES = (
    "main-dish", "soup", "stew", "curry", "pasta-noodle", "grain-rice",
    "casserole-bake", "salad", "sandwich-wrap", "pizza-flatbread", "dumpling",
    "egg-dish", "pancake-waffle", "side-dish", "snack-starter", "dip-spread",
    "charcuterie", "bread", "quickbread", "pastry-tart", "cake", "cookie-bar",
    "dessert", "frozen-dessert", "frosting-filling", "sauce-gravy",
    "dressing-marinade", "preserve-pickle", "seasoning-blend",
    "base-component", "drink", "cocktail",
)

MAIN_INGREDIENTS = (
    "beef", "pork", "lamb", "poultry", "seafood", "game-offal", "cheese-dairy",
    "eggs", "vegetable", "potato-root", "mushroom", "legume", "grain-starch",
    "fruit", "chocolate", "nut-seed", "herb-spice",
)

COOKING_STYLES = (
    "baked-roasted", "fried", "sauteed-stirfried", "simmered-boiled",
    "braised-slow", "grilled-smoked", "steamed", "no-cook-chilled",
)

ALL_VALID_TAGS = tuple(DISH_TYPES + MAIN_INGREDIENTS + COOKING_STYLES)

DIETARY_FLAG_KEYS = (
    "dairy_free", "gluten_free", "nut_free", "spicy", "vegan", "vegetarian",
)

STRUCTURE_CARD_OMNI_KEYS = (
    "canonical_title",
    "cook_minutes",
    "dietary_flags",
    "equipment",
    "headnote",
    "ingredient_groups",
    "method_steps",
    "passive_minutes",
    "prep_minutes",
    "servings_max",
    "servings_min",
    "shelf_summary",
    "subcomponents",
    "yield_raw",
)

# --- Exact Chef Gemma V3.2 System Prompts ---
SEGMENT_WINDOW_SYSTEM = (
    "[TASK: SEGMENT_WINDOW] Declare standalone recipes in scanned pages; code slices text from your anchors, never re-type body text.\n"
    "Inputs: BOOK_META, optional CARRY_IN_STATE, INDEX_AND_TOC_HINTS, FACING_PREV_HEADER (splash title on facing page), PAGES (#P<page> then 0-based <line>|<text>, blanks omitted).\n"
    'Output ONLY JSON: {"page_roles":[{"page":int,"role":ROLE}],"running_headers":[str],'
    '"recipes":[{"canonical_title":str,"continues_from_prev_window":bool,"start_page":int,"start_line":int,'
    '"continues_past_window":bool,"end_page":int,"end_line":int,"embedded_subcomponents":[str],'
    '"shared_method_source_title":str|null,"confidence":"high"|"review","review_code":CODE|null}]}\n'
    "ROLE (1/page): recipe_content, pantry_glossary, menu_or_directory_list, narrative_or_technique_prose, toc_or_index, splash_or_photo, front_or_back_matter.\n"
    "CODE: SWALLOWED_HEADING, TRUNCATED_END, AMBIGUOUS_BOUNDARY, SHARED_METHOD_VARIANT.\n"
    "Fold plate subcomponents into embedded_subcomponents; glossaries/menus/prose get role only. "
    "Open from CARRY_IN_STATE -> continues_from_prev_window=true; open at window end -> continues_past_window=true at last visible line."
)

CATEGORIZE_BATCH_SYSTEM = (
    "[TASK: CATEGORIZE] Tag ONE recipe from its title, ingredients and method.\n"
    'Output ONLY JSON: {"clean_title":str,"dish_type":[1-2],"main_ingredients":[0-4],"cooking_style":[1-2]}\n'
    'clean_title: Title Case; restore header truncated with "..." or split from recipe top.\n'
    "dish_type (1-2; 2nd only if truly dual, e.g. soup+pasta-noodle): " + ", ".join(DISH_TYPES) + ".\n"
    "main_ingredients (0-4 defining stars; [] only for water/sugar/salt/ice): " + ", ".join(MAIN_INGREDIENTS) + ".\n"
    "cooking_style (1-2 primary methods): " + ", ".join(COOKING_STYLES) + ".\n"
    "Rules: never tag binders/fats/wheat flour/1-3 binder eggs/mirepoix/spices/garnish/optional/substitutes. "
    "Raw dough/pastry/stock -> base-component (meat/fish stock keeps animal tag; goat/sheep cheese -> cheese-dairy, never lamb; venison/boar/rabbit/game birds/offal -> game-offal). "
    "Savory pastry pie -> pastry-tart; crustless/mash bake -> casserole-bake. Raw chutney/raita -> dip-spread; cooked/jarred jam/chutney/pickle/curd -> preserve-pickle. "
    "Noodles in soup/curry/stew/main -> pasta-noodle, never grain-starch. herb-spice only when bulk herbs are the body or seasoning-blend. "
    "Tomato/pepper/corn/squash/pumpkin/avocado -> vegetable; berries/citrus/rhubarb/coconut -> fruit (not 1-2 tbsp juice/zest or leaf/flower infusions); ube/taro/yam/cassava -> potato-root; sweet bean paste -> legume. "
    "1-2 min broiler finish adds no style; covered oven poaching -> simmered-boiled.\n"
    'BATCH: tag each "=== ID <id> ===" block using ONLY its own text. '
    'Output ONLY {"results":[{"id":"<bare id>","clean_title":str,"dish_type":[...],"main_ingredients":[...],"cooking_style":[...]}]}.'
)

STRUCTURE_CARD_OMNI_SYSTEM = (
    "[TASK: STRUCTURE_CARD_OMNI] Compile raw single-recipe OCR text into rich structured JSON without inventing or altering any ingredient quantity, unit, or temperature (rejoin wrapped lines; drop page folios, running headers, and stray section banners).\n"
    "Output ONLY JSON with exact keys:\n"
    '{"canonical_title":str,"shelf_summary":str,"headnote":str|null,"yield_raw":str|null,'
    '"servings_min":int|null,"servings_max":int|null,"prep_minutes":int|null,"cook_minutes":int|null,"passive_minutes":int|null,'
    '"dietary_flags":{"dairy_free":bool,"gluten_free":bool,"nut_free":bool,"spicy":bool,"vegan":bool,"vegetarian":bool},'
    '"subcomponents":[str],"ingredient_groups":[{"group":str|null,"items":[str]}],'
    '"method_steps":[{"group":str|null,"step":int,"text":str}],"equipment":[str]}'
)

SECOND_LOOK_JUDGE_SYSTEM = (
    "[TASK: SECOND_LOOK_JUDGE] Inspect flagged card (CHECKS, CARD 0-based <n>|line, pages [start_page-1..end_page+1] OCR with [=card a-b] elisions) and decide if a real defect exists.\n"
    'Output ONLY JSON: {"verdict":"needs_fixing"|"fine","action":ACTION,"reason":"1-2 sentences","repair_payload":{...}|null}\n'
    'ACTION: dismiss_false_positive (fine, null) | remove_non_recipe (null) | rename_title ({"new_title":str}) | '
    'split_card ({"split_line_index":int,"split_line_text":exact str,"second_title":str,"second_page":int,"second_tags":[TAG]}) | '
    'rescue_page ({"page":int,"title":str,"tags":[TAG]}) | retag ({"tags":[TAG]}) | manual_review (null).\n'
    "TAG from: " + ", ".join(sorted(ALL_VALID_TAGS)) + "."
)


def is_chef_gemma_model(model: str) -> bool:
    return "chef-gemma" in (model or "").strip().lower()


def build_segment_window_messages(book_title: str, pages: list[tuple[int, str]]) -> tuple[str, str]:
    parts = ["BOOK_META:" + json.dumps({"title": book_title}, ensure_ascii=False, separators=(",", ":"))]
    parts.append("PAGES:")
    for pg, txt in pages:
        parts.append(f"#P{pg}")
        for idx, ln in enumerate((txt or "").splitlines()):
            if ln.strip():
                parts.append(f"{idx}|{ln}")
    return SEGMENT_WINDOW_SYSTEM, "\n".join(parts)


def build_categorize_batch_messages(items: list[dict]) -> tuple[str, str]:
    blocks = []
    for it in items:
        exc = (it.get("body") or "").strip()[:1350]
        blocks.append(f"=== ID {it['id']} ===\nTITLE: {it['title']}\n{exc}")
    return CATEGORIZE_BATCH_SYSTEM, "\n\n".join(blocks)


def build_omni_card_messages(raw_card_or_body: str) -> tuple[str, str]:
    lines = []
    for ln in (raw_card_or_body or "").splitlines():
        s = ln.strip()
        if not lines and (not s or s.startswith("# ") or s.startswith("Pages:")):
            continue
        if s.startswith("#") and all(tok.startswith("#") for tok in s.split()):
            continue
        lines.append(ln)
    clean_body = "\n".join(lines).strip()[:5500]
    return STRUCTURE_CARD_OMNI_SYSTEM, clean_body


def build_second_look_judge_messages(card_text: str, checks: list[dict], ocr_context: str) -> tuple[str, str]:
    card_lines = (card_text or "").splitlines()
    card_block = "\n".join(f"{i}|{ln}" for i, ln in enumerate(card_lines) if ln.strip() or i == 0)
    check_lines = [f"- {c.get('code')}: {c.get('note')}" for c in (checks or [])] or ["- (none)"]
    user_parts = ["CHECKS:\n" + "\n".join(check_lines), "CARD:\n" + card_block]
    if (ocr_context or "").strip():
        user_parts.append("OCR:\n" + ocr_context.strip()[:2800])
    return SECOND_LOOK_JUDGE_SYSTEM, "\n\n".join(user_parts)
