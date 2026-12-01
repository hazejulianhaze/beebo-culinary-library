"""Deterministic guardrails for the V3.2 57-Tag Bank and 14-Key Omni Contract."""
from __future__ import annotations

import re
from typing import Any

from .prompts import COOKING_STYLES, DIETARY_FLAG_KEYS, DISH_TYPES, MAIN_INGREDIENTS

VULGAR_FRAC_MAP = {
    "¼": "1/4", "½": "1/2", "¾": "3/4", "⅓": "1/3", "⅔": "2/3",
    "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}

LIGATURE_MAP = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
}

_GARBLED_SPACE_FRAC_RE = re.compile(r"\b([1-7])\s*/\s*([2348])\b")
_CID_TAG_RE = re.compile(r"\(cid:\d+\)")
_QTY_TOKEN_RE = re.compile(r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?")
_ING_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\d+(?:\s+\d+/\d+|/\d+|\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞]|"
    r"a\s+pinch|pinch\s+of|kosher\s+salt|sea\s+salt|salt\s+and|freshly\s+ground)\b",
    re.I,
)


def clean_ocr_text(raw: str) -> str:
    if not raw:
        return ""
    text = raw
    for k, v in LIGATURE_MAP.items():
        text = text.replace(k, v)
    text = _CID_TAG_RE.sub("", text)
    text = _GARBLED_SPACE_FRAC_RE.sub(r"\1/\2", text)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in text.splitlines()]
    return "\n".join(lines).strip()


def normalize_numeric_tokens(text: str) -> list[str]:
    s = text or ""
    for vf, ascii_f in VULGAR_FRAC_MAP.items():
        s = re.sub(rf"(\d)\s*{re.escape(vf)}", rf"\1 {ascii_f}", s)
        s = s.replace(vf, ascii_f)
    s = _GARBLED_SPACE_FRAC_RE.sub(r"\1/\2", s)
    return [re.sub(r"\s+", " ", m.group(0).strip()) for m in _QTY_TOKEN_RE.finditer(s)]


def verify_omni_quantities(source_markdown: str, omni: dict[str, Any]) -> tuple[bool, str]:
    groups = omni.get("ingredient_groups")
    if not isinstance(groups, list) or not groups:
        return False, "missing_ingredient_groups"

    body_lines = [
        ln for ln in (source_markdown or "").splitlines()
        if not ln.strip().startswith(("<!--", "Source:", "Pages:"))
        and not re.match(r"^\s*(?:#[a-z0-9_-]+\s*)+$", ln.strip(), re.I)
    ]
    source_tokens = set(normalize_numeric_tokens("\n".join(body_lines)))
    expanded_source = set(source_tokens)
    for tok in list(source_tokens):
        if " " in tok:
            expanded_source.update(tok.split())

    total_items = 0
    for grp in groups:
        if not isinstance(grp, dict):
            return False, "malformed_group"
        items = grp.get("items")
        if not isinstance(items, list):
            return False, "malformed_group_items"
        for item in items:
            s_item = str(item or "").strip()
            if not s_item:
                continue
            total_items += 1
            for tok in normalize_numeric_tokens(s_item):
                if tok not in expanded_source:
                    return False, f"hallucinated_quantity:{tok}"

    if total_items == 0:
        return False, "empty_ingredients"
    return True, "ok"


def apply_title_taxonomy_guardrails(cat: dict[str, Any], title: str) -> dict[str, list[str]]:
    """Enforce deterministic culinary guardrails across the 57-tag V3.2 vocabulary."""
    raw_dish = cat.get("dish_type") or cat.get("dish_forms") or []
    raw_ing = cat.get("main_ingredients") or cat.get("proteins") or []
    raw_style = cat.get("cooking_style") or cat.get("cook_styles") or []

    dish_type = [d for d in raw_dish if d in DISH_TYPES]
    main_ing = [m for m in raw_ing if m in MAIN_INGREDIENTS]
    cook_style = [c for c in raw_style if c in COOKING_STYLES]

    t = (title or "").lower()

    # 1. Tea / chai / tisane / coffee is drink, never soup; cocktails -> cocktail
    if re.search(r"\b(cocktail|martini|negroni|margarita|daiquiri|spritz)\b", t):
        dish_type = [d for d in dish_type if d != "soup"]
        if "cocktail" not in dish_type:
            dish_type.insert(0, "cocktail")
    elif re.search(r"\b(tea|chai|tisane|infusion|espresso|latte|coffee|lemonade)\b", t):
        dish_type = [d for d in dish_type if d != "soup"]
        if "drink" not in dish_type:
            dish_type.insert(0, "drink")

    # 2. Pizza sauce / spice blend vs pizza / focaccia
    if re.search(r"\b(pizza\s+sauce|marinara|spice\s+blend|rub|garam\s+masala)\b", t):
        dish_type = [d for d in dish_type if d not in ("bread", "pizza-flatbread")]
        target = "seasoning-blend" if re.search(r"\b(blend|rub|garam\s+masala)\b", t) else "sauce-gravy"
        if target not in dish_type:
            dish_type.insert(0, target)
    elif re.search(r"\b(pizza|calzone|focaccia)\b", t):
        dish_type = [d for d in dish_type if d not in ("pastry-tart", "cake")]
        if "pizza-flatbread" not in dish_type:
            dish_type.insert(0, "pizza-flatbread")

    # 3. Choux / éclair / profiterole / croissant -> pastry-tart, not cake
    if re.search(r"\b(eclair|éclair|profiterole|choux|croissant|galette)\b", t):
        dish_type = [d for d in dish_type if d != "cake"]
        if "pastry-tart" not in dish_type:
            dish_type.insert(0, "pastry-tart")

    # 4. Rice pudding / kheer / payasam / custard -> dessert, not pastry-tart
    if re.search(r"\b(rice\s+pudding|kheer|payasam|custard|crème\s+brûlée|creme\s+brulee)\b", t):
        dish_type = [d for d in dish_type if d != "pastry-tart"]
        if "dessert" not in dish_type:
            dish_type.insert(0, "dessert")

    # 5. Legume / tofu title attestation
    if re.search(r"\b(lentil|chickpea|chann?a|chole|rajma|dal|dahl|tofu|tempeh|black\s+bean|white\s+bean|navy\s+bean)\b", t):
        if "legume" not in main_ing:
            main_ing.append("legume")

    # 6. Explicit vegan / vegetarian titles never carry meat/seafood tags
    if re.search(r"\b(vegan|vegetarian|meatless|plant[- ]based)\b", t):
        main_ing = [m for m in main_ing if m not in ("beef", "pork", "lamb", "poultry", "seafood", "game-offal")]
        if "vegan" in t:
            main_ing = [m for m in main_ing if m not in ("eggs", "cheese-dairy")]

    return {
        "dish_type": list(dict.fromkeys(dish_type))[:2] or ["main-dish"],
        "main_ingredients": list(dict.fromkeys(main_ing))[:4],
        "cooking_style": list(dict.fromkeys(cook_style))[:2],
    }


def validate_and_normalize_omni(
    raw: dict[str, Any] | None,
    *,
    source_markdown: str,
    fallback_title: str = "",
) -> tuple[bool, dict[str, Any] | None, str]:
    """Validate & normalize 14-key `STRUCTURE_CARD_OMNI` payloads + Quantity Guard."""
    if not isinstance(raw, dict):
        return False, None, "not_a_dict"

    title = str(raw.get("canonical_title") or raw.get("title") or fallback_title or "").strip()
    if not title:
        return False, None, "missing_title"

    def _opt_int(val: Any) -> int | None:
        if val is None or val == "":
            return None
        try:
            n = int(round(float(val)))
            return n if 0 <= n <= 10080 else None
        except (TypeError, ValueError):
            return None

    groups_in = raw.get("ingredient_groups") or []
    norm_groups: list[dict[str, Any]] = []
    if isinstance(groups_in, list):
        for g in groups_in:
            if isinstance(g, dict):
                items = [clean_ocr_text(str(x)) for x in (g.get("items") or []) if str(x or "").strip()]
                if items:
                    grp_name = g.get("group") if "group" in g else g.get("heading")
                    norm_groups.append({
                        "group": str(grp_name).strip() if grp_name else None,
                        "items": items,
                    })

    raw_steps = raw.get("method_steps") if "method_steps" in raw else (raw.get("steps") or [])
    norm_steps: list[dict[str, Any]] = []
    if isinstance(raw_steps, list):
        for idx, s in enumerate(raw_steps, 1):
            if isinstance(s, dict):
                txt = clean_ocr_text(str(s.get("text") or "")).strip()
                if txt:
                    norm_steps.append({
                        "group": str(s["group"]).strip() if s.get("group") else None,
                        "step": int(s.get("step") or idx),
                        "text": re.sub(r"^\s*\d+[.)]\s*", "", txt),
                    })
            elif str(s or "").strip():
                norm_steps.append({
                    "group": None,
                    "step": idx,
                    "text": re.sub(r"^\s*\d+[.)]\s*", "", clean_ocr_text(str(s))).strip(),
                })
    if not norm_steps:
        return False, None, "missing_steps"

    df_raw = raw.get("dietary_flags")
    dietary_dict: dict[str, bool] = {k: False for k in DIETARY_FLAG_KEYS}
    if isinstance(df_raw, dict):
        for k in DIETARY_FLAG_KEYS:
            dietary_dict[k] = bool(df_raw.get(k, False))
    elif isinstance(df_raw, list):
        norm_l = {str(x).lower().replace("-", "_") for x in df_raw}
        for k in DIETARY_FLAG_KEYS:
            dietary_dict[k] = k in norm_l

    s_min = _opt_int(raw.get("servings_min") if "servings_min" in raw else raw.get("servings"))
    s_max = _opt_int(raw.get("servings_max")) or s_min
    prep_m = _opt_int(raw.get("prep_minutes") if "prep_minutes" in raw else raw.get("prep_time_min"))
    cook_m = _opt_int(raw.get("cook_minutes") if "cook_minutes" in raw else raw.get("cook_time_min"))
    passive_m = _opt_int(raw.get("passive_minutes") if "passive_minutes" in raw else raw.get("passive_time_min"))

    normalized = {
        "canonical_title": title,
        "shelf_summary": clean_ocr_text(str(raw.get("shelf_summary") or raw.get("headnote") or "")),
        "headnote": clean_ocr_text(str(raw.get("headnote") or "")) or None,
        "yield_raw": clean_ocr_text(str(raw.get("yield_raw") or raw.get("yield_text") or "")) or None,
        "servings_min": s_min,
        "servings_max": s_max,
        "prep_minutes": prep_m,
        "cook_minutes": cook_m,
        "passive_minutes": passive_m,
        "dietary_flags": dietary_dict,
        "subcomponents": [str(x).strip() for x in (raw.get("subcomponents") or []) if str(x or "").strip()],
        "ingredient_groups": norm_groups,
        "method_steps": norm_steps,
        "equipment": [str(e).strip().lower() for e in (raw.get("equipment") or []) if str(e or "").strip()][:12],
    }

    ok, reason = verify_omni_quantities(source_markdown, normalized)
    if not ok:
        return False, None, reason
    return True, normalized, "ok"


def _norm_compare_line(s: str) -> str:
    s = re.sub(r"^\s*#{1,6}\s+", "", s or "")
    s = re.sub(r"^\s*[-*•]\s*", "", s)
    return re.sub(r"\W+", "", s.lower())


def is_stitchable_ingredient_line(line: str) -> bool:
    s = (line or "").strip()
    if not s or len(s) > 110 or s.endswith("."):
        return False
    return bool(_ING_LINE_RE.match(s))


def propose_span_stitch(card_markdown: str, raw_ocr_pages: list[str]) -> dict[str, Any] | None:
    card_lines = (card_markdown or "").splitlines()
    if len(card_lines) < 4 or not raw_ocr_pages:
        return None

    card_norms = {_norm_compare_line(ln): idx for idx, ln in enumerate(card_lines) if _norm_compare_line(ln)}
    ing_header_idx = next(
        (i for i, ln in enumerate(card_lines) if re.match(r"^\s*##\s+ingredients\b", ln, re.I)),
        None,
    )

    ocr_lines = [ln.strip() for pg in raw_ocr_pages for ln in (pg or "").splitlines() if ln.strip()]
    for idx, oln in enumerate(ocr_lines):
        onorm = _norm_compare_line(oln)
        if not onorm or onorm in card_norms or not is_stitchable_ingredient_line(oln):
            continue
        prev_card_idx = card_norms.get(_norm_compare_line(ocr_lines[idx - 1])) if idx > 0 else None
        next_card_idx = card_norms.get(_norm_compare_line(ocr_lines[idx + 1])) if idx + 1 < len(ocr_lines) else None

        bullet = oln if oln.lstrip().startswith(("-", "*")) else f"- {oln}"
        if prev_card_idx is not None:
            after_idx = prev_card_idx
            if ing_header_idx is not None and after_idx < ing_header_idx:
                after_idx = ing_header_idx
            return {
                "action": "stitch_span",
                "insert_after_line": after_idx,
                "lines": [bullet],
                "summary": f"Restore dropped ingredient line: {bullet}",
            }
        if next_card_idx is not None:
            after_idx = max(0, next_card_idx - 1)
            if ing_header_idx is not None and after_idx < ing_header_idx:
                after_idx = ing_header_idx
            return {
                "action": "stitch_span",
                "insert_after_line": after_idx,
                "lines": [bullet],
                "summary": f"Restore dropped opening ingredient line: {bullet}",
            }
    return None


def apply_stitch_repair(card_markdown: str, repair: dict[str, Any]) -> str:
    lines = (card_markdown or "").splitlines()
    idx = int(repair.get("insert_after_line", 0))
    to_add = [str(x) for x in (repair.get("lines") or []) if str(x).strip()]
    idx = max(0, min(len(lines), idx + 1))
    merged = lines[:idx] + to_add + lines[idx:]
    return "\n".join(merged).rstrip() + "\n"
