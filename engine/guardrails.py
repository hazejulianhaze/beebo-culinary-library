"""Deterministic guardrails: AI proposes, Python verifies.

Includes:
  1. OCR ligature & garbled fraction repair (`clean_ocr_text`).
  2. Quantity Guard (`verify_omni_quantities`) — rejects any structured JSON
     where an ingredient quantity/number is invented or altered vs the source card.
  3. 14-Key Omni schema normalizer & validator (`validate_and_normalize_omni`).
  4. Title-taxonomy guardrails (`apply_title_taxonomy_guardrails`) — prevents
     surface-word misclassifications (e.g. spiced tea as soup, pizza sauce as bread,
     éclair/choux as cake, vegetarian titles keeping meat tags).
  5. Monotonic Span Stitcher (`propose_span_stitch`) — recovers dropped opening or
     page-boundary ingredient lines directly from raw page OCR.
"""
from __future__ import annotations

import re
from typing import Any

from .prompts import COOK_STYLE_VOCAB, DIETARY_VOCAB, DISH_FORM_VOCAB, PROTEIN_VOCAB

VULGAR_FRAC_MAP = {
    "¼": "1/4",
    "½": "1/2",
    "¾": "3/4",
    "⅓": "1/3",
    "⅔": "2/3",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
}

LIGATURE_MAP = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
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
    """Normalize ligatures, strip stray CID placeholders, and repair split fractions."""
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
    """Extract canonical numeric/fraction tokens from text for Quantity Guard checks."""
    s = text or ""
    for vf, ascii_f in VULGAR_FRAC_MAP.items():
        s = re.sub(rf"(\d)\s*{re.escape(vf)}", rf"\1 {ascii_f}", s)
        s = s.replace(vf, ascii_f)
    s = _GARBLED_SPACE_FRAC_RE.sub(r"\1/\2", s)
    tokens = [re.sub(r"\s+", " ", m.group(0).strip()) for m in _QTY_TOKEN_RE.finditer(s)]
    return tokens


def verify_omni_quantities(source_markdown: str, omni: dict[str, Any]) -> tuple[bool, str]:
    """Ensure structured `ingredient_groups` never invent numbers absent from `source_markdown`."""
    groups = omni.get("ingredient_groups")
    if not isinstance(groups, list) or not groups:
        return False, "missing_ingredient_groups"

    # Strip page metadata and trailing #tag footers from source before tokenizing
    body_lines = [
        ln for ln in (source_markdown or "").splitlines()
        if not ln.strip().startswith(("<!--", "Source:", "Pages:"))
        and not re.match(r"^\s*(?:#[a-z0-9_-]+\s*)+$", ln.strip(), re.I)
    ]
    source_tokens = set(normalize_numeric_tokens("\n".join(body_lines)))
    # Permit sub-parts of compound fractions ("1 1/2" permits "1" and "1/2")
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


def apply_title_taxonomy_guardrails(cat: dict[str, list[str]], title: str) -> dict[str, list[str]]:
    """Enforce deterministic culinary guardrails over LLM-proposed tags."""
    proteins = [p for p in (cat.get("proteins") or []) if p in PROTEIN_VOCAB]
    forms = [f for f in (cat.get("dish_forms") or []) if f in DISH_FORM_VOCAB]
    styles = [s for s in (cat.get("cook_styles") or []) if s in COOK_STYLE_VOCAB]
    dietary = [d for d in (cat.get("dietary_flags") or []) if d in DIETARY_VOCAB]

    t = (title or "").lower()

    # 1. Tea / chai / tisane / coffee is a beverage, never soup
    if re.search(r"\b(tea|chai|tisane|infusion|espresso|latte|coffee|lemonade|cocktail)\b", t):
        forms = [f for f in forms if f != "soup"]
        if "beverage" not in forms:
            forms.insert(0, "beverage")

    # 2. Pizza sauce / spice blend is a sauce/seasoning, never bread/pizza
    if re.search(r"\b(pizza\s+sauce|marinara|spice\s+blend|rub|garam\s+masala)\b", t):
        forms = [f for f in forms if f not in ("bread", "pizza-flatbread")]
        target = "seasoning-blend" if re.search(r"\b(blend|rub|garam\s+masala)\b", t) else "sauce-condiment"
        if target not in forms:
            forms.insert(0, target)
    elif re.search(r"\b(pizza|calzone|focaccia)\b", t):
        forms = [f for f in forms if f not in ("pastry", "cake")]
        if "pizza-flatbread" not in forms:
            forms.insert(0, "pizza-flatbread")

    # 3. Choux / éclair / profiterole is pastry, not cake
    if re.search(r"\b(eclair|éclair|profiterole|choux|croissant|galette)\b", t):
        forms = [f for f in forms if f != "cake"]
        if "pastry" not in forms:
            forms.insert(0, "pastry")

    # 4. Rice pudding / kheer / payasam is pudding-custard, not pastry
    if re.search(r"\b(rice\s+pudding|kheer|payasam|custard|crème\s+brûlée|creme\s+brulee)\b", t):
        forms = [f for f in forms if f != "pastry"]
        if "pudding-custard" not in forms:
            forms.insert(0, "pudding-custard")

    # 5. Legume / tofu title attestation
    if re.search(r"\b(lentil|chickpea|chann?a|chole|rajma|dal|dahl|black\s+bean|white\s+bean|cannellini)\b", t):
        proteins = [p for p in proteins if p != "none"]
        if "legume" not in proteins:
            proteins.append("legume")
    if re.search(r"\b(tofu|tempeh)\b", t):
        proteins = [p for p in proteins if p != "none"]
        if "tofu-tempeh" not in proteins:
            proteins.append("tofu-tempeh")

    # 6. Explicit vegan / vegetarian titles never carry meat/seafood tags
    if re.search(r"\b(vegan|vegetarian|meatless|plant[- ]based)\b", t):
        proteins = [p for p in proteins if p not in ("beef", "pork", "poultry", "lamb", "game", "seafood")]
        if "vegan" in t:
            proteins = [p for p in proteins if p not in ("egg", "dairy")]
            for flag in ("vegan", "vegetarian", "dairy-free"):
                if flag not in dietary:
                    dietary.append(flag)
        elif "vegetarian" not in dietary:
            dietary.append("vegetarian")

    if not proteins:
        proteins = ["none"]
    if len(proteins) > 1 and "none" in proteins:
        proteins = [p for p in proteins if p != "none"]

    return {
        "proteins": list(dict.fromkeys(proteins)),
        "dish_forms": list(dict.fromkeys(forms)) or ["main-plate"],
        "cook_styles": list(dict.fromkeys(styles)),
        "dietary_flags": list(dict.fromkeys(dietary)),
    }


def validate_and_normalize_omni(
    raw: dict[str, Any] | None,
    *,
    source_markdown: str,
    fallback_title: str = "",
) -> tuple[bool, dict[str, Any] | None, str]:
    """Validate structured Omni JSON against schema + Quantity Guard."""
    if not isinstance(raw, dict):
        return False, None, "not_a_dict"

    title = str(raw.get("title") or fallback_title or "").strip()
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
                    norm_groups.append({
                        "heading": str(g.get("heading") or "").strip(),
                        "items": items,
                    })
            elif isinstance(g, str) and g.strip():
                norm_groups.setdefault if False else None
                if not norm_groups:
                    norm_groups.append({"heading": "", "items": []})
                norm_groups[0]["items"].append(clean_ocr_text(g))

    steps_in = raw.get("steps") or []
    norm_steps = [
        re.sub(r"^\s*\d+[.)]\s*", "", clean_ocr_text(str(s))).strip()
        for s in (steps_in if isinstance(steps_in, list) else [])
        if str(s or "").strip()
    ]
    if not norm_steps:
        return False, None, "missing_steps"

    tags = apply_title_taxonomy_guardrails(
        {
            "proteins": [str(x).lower().strip() for x in (raw.get("proteins") or [])],
            "dish_forms": [str(x).lower().strip() for x in (raw.get("dish_forms") or [])],
            "cook_styles": [str(x).lower().strip() for x in (raw.get("cook_styles") or [])],
            "dietary_flags": [str(x).lower().strip() for x in (raw.get("dietary_flags") or [])],
        },
        title,
    )

    prep = _opt_int(raw.get("prep_time_min"))
    cook = _opt_int(raw.get("cook_time_min"))
    passive = _opt_int(raw.get("passive_time_min"))
    total = _opt_int(raw.get("total_time_min"))
    if total is None and any(x is not None for x in (prep, cook, passive)):
        total = (prep or 0) + (cook or 0) + (passive or 0)

    normalized = {
        "title": title,
        "headnote": clean_ocr_text(str(raw.get("headnote") or "")),
        "yield_text": clean_ocr_text(str(raw.get("yield_text") or "")),
        "servings": _opt_int(raw.get("servings")),
        "prep_time_min": prep,
        "cook_time_min": cook,
        "passive_time_min": passive,
        "total_time_min": total,
        "equipment": [str(e).strip().lower() for e in (raw.get("equipment") or []) if str(e or "").strip()][:12],
        "dietary_flags": tags["dietary_flags"],
        "proteins": tags["proteins"],
        "dish_forms": tags["dish_forms"],
        "cook_styles": tags["cook_styles"],
        "ingredient_groups": norm_groups,
        "steps": norm_steps,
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
    """Detect a dropped ingredient line in `raw_ocr_pages` adjacent to matched card lines
    and return a verified insertion repair (`insert_after_line`, `lines_to_insert`)."""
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
            # Place opening ingredient inside `## Ingredients` rather than stranding in headnote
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
