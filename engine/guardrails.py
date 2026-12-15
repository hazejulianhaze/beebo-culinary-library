"""Deterministic guardrails for the V3.2 57-Tag Bank, 14-Key Omni Contract,
OCR fraction/stutter cleanup, blank-span trimming, and Second Look synthesis."""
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
_LATEX_PCT_RE = re.compile(r"\\\(\s*\\%\s*\\\)|\\%")
_UNDERSCORE_STUTTER_RE = re.compile(r"(?:_+\s*){3,}")
_TOKEN_STUTTER_RE = re.compile(r"\b(\S{1,6})(?:\s+\1){4,}\b")
_QTY_TOKEN_RE = re.compile(r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?")
_ING_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\d+(?:\s+\d+/\d+|/\d+|\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞]|"
    r"a\s+pinch|pinch\s+of|kosher\s+salt|sea\s+salt|salt\s+and|freshly\s+ground)\b",
    re.I,
)
_CULINARY_PCT_OK_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*%\s*(?:cocoa|cacao|protein|hydration|fat|milkfat|butterfat|brine|alcohol|abv|moisture|yield)\b",
    re.I,
)
_CORRUPTED_PCT_UNIT_RE = re.compile(
    r"(?<!\d)(\d*\s*%[*.\-4s]?|\d+‰)\s*(?:-\s*)?"
    r"(cups?|tablespoons?|tbsp|teaspoons?|tsp|ounces?|oz|pounds?|lbs?|inch|inches)\b",
    re.I,
)
_COMMON_IMP_FRACS = (
    (0.125, "1/8"),
    (0.25, "1/4"),
    (1.0 / 3.0, "1/3"),
    (0.375, "3/8"),
    (0.5, "1/2"),
    (0.625, "5/8"),
    (2.0 / 3.0, "2/3"),
    (0.75, "3/4"),
    (0.875, "7/8"),
)


def _nearest_culinary_fraction(val: float, max_err: float = 0.09) -> str | None:
    if val <= 0:
        return None
    whole = int(val)
    rem = val - whole
    if rem < 0.06 and whole >= 1:
        return str(whole)
    best_f = None
    best_d = max_err
    for f_val, f_str in _COMMON_IMP_FRACS:
        d = abs(rem - f_val)
        if d <= best_d:
            best_d = d
            best_f = f_str
    if best_f is None:
        return None
    return f"{whole} {best_f}" if whole >= 1 else best_f


def repair_corrupted_fractions(text: str) -> str:
    """ deterministically repair metric-paired '%' OCR fraction glyphs where metric arbitrates."""
    if not text or ("%" not in text and "‰" not in text):
        return text
    out_lines: list[str] = []
    for raw_ln in text.splitlines():
        ln = _LATEX_PCT_RE.sub("%", raw_ln)
        if _CULINARY_PCT_OK_RE.search(ln):
            out_lines.append(ln)
            continue

        # 1. Metric grams paired with (% oz) or (N % oz), e.g. `12g (% oz)` or `250 grams (8 % oz)`
        m_g_oz = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:g|grams?)\s*\(\s*(\d*)\s*%\s*oz\s*\)", ln, re.I)
        if m_g_oz:
            grams = float(m_g_oz.group(1))
            oz_total = grams / 28.3495
            frac_s = _nearest_culinary_fraction(oz_total, max_err=0.11)
            if frac_s:
                ln = re.sub(r"\(\s*\d*\s*%\s*oz\s*\)", f"({frac_s} oz)", ln, count=1, flags=re.I)

        # 2. Metric cm paired with `N%-inch (M-cm)` -> e.g. `11%-inch (30-cm)` -> `11 3/4-inch (30-cm)`
        m_cm_in = re.search(r"\b(\d*)\s*%-(inch(?:es)?)\s*\(\s*(\d+(?:\.\d+)?)\s*-?\s*cm\s*\)", ln, re.I)
        if m_cm_in:
            cm_val = float(m_cm_in.group(3))
            in_str = _nearest_culinary_fraction(cm_val / 2.54, max_err=0.12)
            if in_str:
                ln = re.sub(r"\b\d*\s*%-(inch(?:es)?)", rf"{in_str}-\1", ln, count=1, flags=re.I)

        # 3. Metric ml / g paired with `% cup` for standard baking liquids/yolks/whites (240 ml = 1 cup, ~200-240 g = 1 cup)
        m_ml_cup = re.search(r"\b(\d+(?:\.\d+)?)\s*ml\b.*?%\s*cups?\b|%\s*cups?\s*\(\s*(\d+(?:\.\d+)?)\s*ml\s*\)", ln, re.I)
        if m_ml_cup:
            ml_val = float(m_ml_cup.group(1) or m_ml_cup.group(2))
            cup_str = _nearest_culinary_fraction(ml_val / 240.0, max_err=0.09)
            if cup_str:
                ln = re.sub(r"\d*\s*%\s*(cups?\b)", rf"{cup_str} \1", ln, count=1, flags=re.I)

        out_lines.append(ln)
    return "\n".join(out_lines)


def scan_corrupted_fractions(text: str) -> list[dict[str, Any]]:
    """Detect remaining corrupted '%' fraction symbols before culinary units."""
    findings: list[dict[str, Any]] = []
    for idx, raw_ln in enumerate((text or "").splitlines(), 1):
        ln = _LATEX_PCT_RE.sub("%", raw_ln)
        if _CULINARY_PCT_OK_RE.search(ln):
            continue
        m = _CORRUPTED_PCT_UNIT_RE.search(ln)
        if m:
            findings.append({
                "line": idx,
                "token": m.group(1).strip(),
                "unit": m.group(2),
                "excerpt": raw_ln.strip()[:120],
            })
    return findings


def has_ngram_stutter(text: str, n: int = 4, min_repeats: int = 4) -> tuple[str, int] | None:
    words = (text or "").split()
    if len(words) < n * min_repeats:
        return None
    counts: dict[tuple[str, ...], int] = {}
    for i in range(len(words) - n + 1):
        gram = tuple(w.lower() for w in words[i : i + n])
        counts[gram] = counts.get(gram, 0) + 1
    phrase_t, worst = max(counts.items(), key=lambda kv: kv[1])
    if worst >= min_repeats:
        return " ".join(phrase_t), worst
    return None


def clean_ocr_text(raw: str) -> str:
    if not raw:
        return ""
    text = raw
    for k, v in LIGATURE_MAP.items():
        text = text.replace(k, v)
    text = _CID_TAG_RE.sub("", text)
    text = _LATEX_PCT_RE.sub("%", text)
    text = _UNDERSCORE_STUTTER_RE.sub(" ", text)
    text = _TOKEN_STUTTER_RE.sub(r"\1", text)
    text = _GARBLED_SPACE_FRAC_RE.sub(r"\1/\2", text)
    text = repair_corrupted_fractions(text)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in text.splitlines()]
    return "\n".join(lines).strip()


def normalize_numeric_tokens(text: str) -> list[str]:
    s = text or ""
    for vf, ascii_f in VULGAR_FRAC_MAP.items():
        s = re.sub(rf"(\d)\s*{re.escape(vf)}", rf"\1 {ascii_f}", s)
        s = s.replace(vf, ascii_f)
    s = _GARBLED_SPACE_FRAC_RE.sub(r"\1/\2", s)
    toks = []
    for m in _QTY_TOKEN_RE.finditer(s):
        tok = re.sub(r"\s+", " ", m.group(0).strip())
        if tok.isdigit():
            tok = tok.lstrip("0") or "0"
        toks.append(tok)
    return toks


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
    if re.search(r"\b(cocktail|martini|negroni|margarita|daiquiri|spritz|bellini)\b", t):
        dish_type = [d for d in dish_type if d != "soup"]
        if "cocktail" not in dish_type:
            dish_type.insert(0, "cocktail")
    elif re.search(r"\b(tea|chai|tisane|infusion|espresso|latte|coffee|lemonade)\b", t) and not re.search(r"\btea\s+sandwich", t):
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

    # 3. Choux / éclair / profiterole / croissant / savory or curry pies -> pastry-tart
    if re.search(r"\b(eclair|éclair|profiterole|choux|croissant|galette|pies?|tarts?)\b", t):
        dish_type = [d for d in dish_type if d != "cake"]
        if re.search(r"\b(pies?|tarts?)\b", t) and "curry" in dish_type:
            dish_type = [d for d in dish_type if d != "curry"]
        if "pastry-tart" not in dish_type:
            dish_type.insert(0, "pastry-tart")

    # 4. Ice-cream sandwiches & fruit sorbets (botanical vs culinary guard)
    if re.search(r"\b(ice[- ]cream\s+sandwich\w*|sorbet|granita|gelato)\b", t):
        dish_type = [d for d in dish_type if d != "sandwich-wrap"]
        if "frozen-dessert" not in dish_type:
            dish_type.insert(0, "frozen-dessert")
        if "tomato" in t and "sorbet" in t:
            main_ing = [m for m in main_ing if m != "vegetable"]
            if "fruit" not in main_ing:
                main_ing.append("fruit")
    elif re.search(r"\b(rice\s+pudding|kheer|payasam|custard|crème\s+brûlée|creme\s+brulee)\b", t):
        dish_type = [d for d in dish_type if d != "pastry-tart"]
        if "dessert" not in dish_type:
            dish_type.insert(0, "dessert")

    # 5. Spiralized vegetable noodles (courgette/zucchini 'spaghetti') are vegetable, not pasta-noodle
    if re.search(r"\b(courgette|zucchini|squash|carrot|beet|cucumber)\b.*\b(spaghetti|noodles?)\b", t):
        dish_type = [d for d in dish_type if d != "pasta-noodle"]
        main_ing = [m for m in main_ing if m != "grain-starch"]
        if "vegetable" not in main_ing:
            main_ing.insert(0, "vegetable")

    # 6. Legume / tofu title attestation
    if re.search(r"\b(lentil|chickpea|chann?a|chole|rajma|dal|dahl|tofu|tempeh|black\s+bean|white\s+bean|navy\s+bean)\b", t):
        if "legume" not in main_ing:
            main_ing.append("legume")

    # 7. Explicit vegan / vegetarian titles never carry meat/seafood tags
    if re.search(r"\b(vegan|vegetarian|meatless|plant[- ]based)\b", t):
        main_ing = [m for m in main_ing if m not in ("beef", "pork", "lamb", "poultry", "seafood", "game-offal")]
        if "vegan" in t:
            main_ing = [m for m in main_ing if m not in ("eggs", "cheese-dairy")]

    # 8. Title cooking-method attestation when room remains
    if len(cook_style) < 2:
        if re.search(r"\b(roast|roasted|roasting|baked)\b", t) and "baked-roasted" not in cook_style:
            cook_style.append("baked-roasted")
        elif re.search(r"\b(grill|grilled|smoked|smoking|charcoal)\b", t) and "grilled-smoked" not in cook_style:
            cook_style.append("grilled-smoked")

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
    if not s or len(s) > 115 or s.endswith("."):
        return False
    return bool(_ING_LINE_RE.match(s))


def propose_span_stitch(
    card_markdown: str,
    raw_ocr_pages: list[str],
    sibling_owned_norms: set[str] | None = None,
) -> dict[str, Any] | None:
    card_lines = (card_markdown or "").splitlines()
    if len(card_lines) < 4 or not raw_ocr_pages:
        return None

    sib_norms = sibling_owned_norms or set()
    card_norms = {_norm_compare_line(ln): idx for idx, ln in enumerate(card_lines) if _norm_compare_line(ln)}
    ing_header_idx = next(
        (i for i, ln in enumerate(card_lines) if re.match(r"^\s*##\s+ingredients\b", ln, re.I)),
        None,
    )

    ocr_lines = [ln.strip() for pg in raw_ocr_pages for ln in (pg or "").splitlines() if ln.strip()]
    for idx, oln in enumerate(ocr_lines):
        onorm = _norm_compare_line(oln)
        if not onorm or onorm in card_norms or onorm in sib_norms or not is_stitchable_ingredient_line(oln):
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
    act = str(repair.get("action") or "stitch_span")
    if act == "trim_blank_span":
        kept = [int(p) for p in (repair.get("pages") or []) if p]
        return set_pages_in_markdown(card_markdown, kept)
    if act in ("repair_fractions", "clean_stutter"):
        return clean_ocr_text(card_markdown) + "\n"
    lines = (card_markdown or "").splitlines()
    idx = int(repair.get("insert_after_line", 0))
    to_add = [str(x) for x in (repair.get("lines") or []) if str(x).strip()]
    idx = max(0, min(len(lines), idx + 1))
    merged = lines[:idx] + to_add + lines[idx:]
    return "\n".join(merged).rstrip() + "\n"


def set_pages_in_markdown(card_markdown: str, pages: list[int]) -> str:
    if not pages:
        return card_markdown
    sp = sorted(set(int(p) for p in pages if int(p) > 0))
    if not sp:
        return card_markdown
    pg_str = f"{sp[0]}" if len(sp) == 1 else f"{sp[0]}-{sp[-1]}"
    out = re.sub(r"^(Pages?\s*:\s*).*$", rf"\g<1>{pg_str}", card_markdown, count=1, flags=re.M | re.I)
    return out


def trim_blank_pages_from_markdown(card_markdown: str, current_pages: list[int], blank_pages: set[int]) -> tuple[str, list[int]]:
    kept = [int(p) for p in current_pages if int(p) not in blank_pages]
    if not kept or len(kept) == len(current_pages):
        return card_markdown, current_pages
    return set_pages_in_markdown(card_markdown, kept), kept


def _extract_prose_and_qty_sets(title: str, content: str) -> tuple[str, set[str], set[str], set[str]]:
    norm_t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    lines = [ln.strip() for ln in (content or "").splitlines() if ln.strip()]
    prose_set = {
        re.sub(r"\s+", " ", ln.lower())
        for ln in lines
        if len(ln) >= 35
        and not ln.startswith(("#", "Pages:", "Source:"))
        and not re.match(r"^(?:\d|[½¼¾⅓⅔⅛⅜⅝⅞]|[*•\-])", ln)
        and re.sub(r"[^a-z0-9]+", " ", ln.lower()).strip() != norm_t
    }
    qty_set = {
        re.sub(r"\s+", " ", re.sub(r"^[-*•]\s*", "", ln.lower()))
        for ln in lines
        if len(ln) <= 95 and re.match(r"^(?:[-*•]\s*)?(?:\d|[½¼¾⅓⅔⅛⅜⅝⅞])", ln)
    }
    all_norm_lines = {re.sub(r"[^a-z0-9]+", " ", ln.lower()).strip() for ln in lines}
    return norm_t, prose_set, qty_set, all_norm_lines


def are_distinct_sibling_variations(card_a: dict[str, Any], card_b: dict[str, Any]) -> bool:
    """Return True when two adjacent cards sharing base-method prose are genuinely
    distinct sibling variations (>= 2 exclusive quantified ingredients each, distinct
    titles, neither title swallowed inside the other's body, and < 85% prose overlap)."""
    ta, pa, qa, la = _extract_prose_and_qty_sets(card_a.get("title") or "", card_a.get("content") or "")
    tb, pb, qb, lb = _extract_prose_and_qty_sets(card_b.get("title") or "", card_b.get("content") or "")
    if not ta or not tb or ta == tb:
        return False
    swallowed = (len(ta) >= 5 and ta in lb) or (len(tb) >= 5 and tb in la)
    if swallowed:
        return False
    enough_exclusive = (
        (len(qa - qb) >= 2 and len(qb - qa) >= 2)
        or (len(qa - qb) >= 1 and len(qb - qa) >= 1 and len(qa & qb) == 0)
    )
    if not enough_exclusive:
        return False
    min_prose = max(1, min(len(pa), len(pb)))
    shared_ratio = len(pa & pb) / min_prose
    return shared_ratio < 0.85


def detect_duplicate_bodies(cards: list[dict[str, Any]]) -> dict[str, str]:
    """Return `{filename: duplicate_partner_filename}` for assembly duplicates,
    exempting verified distinct sibling variations."""
    flagged: dict[str, str] = {}
    seen_exact: dict[str, tuple[str, int]] = {}
    seen_profiles: list[tuple[str, int, dict[str, Any], set[str]]] = []

    for c in cards:
        fn = str(c.get("filename") or "")
        pg = int(c.get("page") or 1)
        body_lines = [
            ln.strip()
            for ln in (c.get("content") or "").splitlines()
            if ln.strip() and not ln.strip().startswith(("# ", "Pages:", "Source:"))
        ]
        norm_body = re.sub(r"\s+", " ", "\n".join(body_lines).lower()).strip()
        if len(norm_body) >= 120:
            if norm_body in seen_exact:
                prev_fn, prev_pg = seen_exact[norm_body]
                if abs(pg - prev_pg) <= 5:
                    flagged[fn] = prev_fn
                    flagged.setdefault(prev_fn, fn)
                    continue
            seen_exact[norm_body] = (fn, pg)

        _nt, pset, _qset, _lset = _extract_prose_and_qty_sets(c.get("title") or "", c.get("content") or "")
        if len(pset) >= 4:
            for prev_fn, prev_pg, prev_card, prev_pset in seen_profiles:
                if abs(pg - prev_pg) <= 2 and len(pset & prev_pset) >= 4:
                    if are_distinct_sibling_variations(c, prev_card):
                        continue
                    flagged[fn] = prev_fn
                    flagged.setdefault(prev_fn, fn)
                    break
            seen_profiles.append((fn, pg, c, pset))

    return flagged


def verify_cross_card_distinct(
    host_card: dict[str, Any],
    partner_card: dict[str, Any],
    *,
    chat_fn=None,
    model: str | None = None,
) -> tuple[bool, str]:
    """Fail-closed side-by-side verifier for `duplicate-body` flags.
    Returns `(True, reason)` ONLY when both cards are provably distinct recipes."""
    def _clean_lines(content: str) -> list[str]:
        return [
            ln.strip()
            for ln in (content or "").splitlines()
            if ln.strip() and not ln.strip().startswith(("# ", "Pages:", "Source:"))
        ]

    a_raw = _clean_lines(host_card.get("content") or "")
    b_raw = _clean_lines(partner_card.get("content") or "")
    a_set = {_norm_compare_line(ln) for ln in a_raw if _norm_compare_line(ln)}
    b_set = {_norm_compare_line(ln) for ln in b_raw if _norm_compare_line(ln)}
    shared = len(a_set & b_set)
    denom = max(1, min(len(a_set), len(b_set)))
    sr = shared / denom

    ta = re.sub(r"[^a-z0-9]+", " ", str(host_card.get("title") or "").lower()).strip()
    tb = re.sub(r"[^a-z0-9]+", " ", str(partner_card.get("title") or "").lower()).strip()
    a_body_low = (host_card.get("content") or "").lower()
    b_body_low = (partner_card.get("content") or "").lower()
    swallowed = bool(
        (len(ta) >= 5 and ta in b_body_low)
        or (len(tb) >= 5 and tb in a_body_low)
    )
    if sr >= 0.45 or swallowed:
        return False, f"high_overlap_or_swallowed(sr={sr:.2f})"

    if sr == 0.0 and shared == 0 and ta and tb and ta != tb:
        return True, "verified_distinct_sibling: 0 shared lines and distinct titles"

    if chat_fn is None:
        return False, "llm_disabled"

    def _pair_excerpt(lines: list[str]) -> list[str]:
        if len(lines) <= 45:
            return lines
        return lines[:30] + ["..."] + lines[-15:]

    sys_p = "Compare two cookbook recipe cards side-by-side and return JSON only."
    usr_p = (
        "Compare these two adjacent cookbook recipe cards side-by-side.\n"
        'Return ONLY JSON: {"same_or_merged": bool, "reason": str}.\n'
        "Set same_or_merged=true if they are duplicates of the same recipe, continuation halves, "
        "or one swallows/corrupts the other. Set same_or_merged=false ONLY if they are clearly "
        "two distinct recipes.\n\n"
        f"CARD A: {host_card.get('title')} (pages={host_card.get('pages')})\n"
        + "\n".join(_pair_excerpt(a_raw))
        + "\n\n"
        f"CARD B: {partner_card.get('title')} (pages={partner_card.get('pages')})\n"
        + "\n".join(_pair_excerpt(b_raw))
    )
    try:
        resp = chat_fn(sys_p, usr_p, model=model)
        if isinstance(resp, dict) and resp.get("same_or_merged") is False:
            return True, f"verified_distinct_sibling: {str(resp.get('reason') or '')[:160]}"
    except Exception as exc:
        return False, f"pair_check_error:{type(exc).__name__}"
    return False, "pair_check_not_distinct"
