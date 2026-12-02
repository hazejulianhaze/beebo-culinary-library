"""engine/omni_compiler.py — Public-safe 14-key STRUCTURE_CARD_OMNI schema validator,
dynamic context-window selector, and deterministic time reconciler.
"""
from __future__ import annotations

import re
from typing import Any

OMNI_SCHEMA_VERSION = "v3.2.1"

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

DIETARY_FLAG_KEYS = (
    "dairy_free",
    "gluten_free",
    "nut_free",
    "spicy",
    "vegan",
    "vegetarian",
)

_ACTIVE_DUR_RE = re.compile(
    r"\b(?:bake|roast|simmer|boil|braise|grill|broil|fry|saut[eé]|steam|smoke|cook)\b[^.\n]{0,70}?\b(\d+)\s*(?:to\s*(\d+)\s*)?(minutes?|mins?|hours?|hrs?)\b",
    re.I,
)
_MICROWAVE_PREP_RE = re.compile(
    r"\bmicrowave\b[^.\n]{0,50}?\b(\d+)\s*(?:minutes?|mins?)\b",
    re.I,
)
_PASSIVE_DUR_RE = re.compile(
    r"\b(?:chill|refrigerate|freeze|marinate|rest|rise|proof|soak|steep|cool|overnight)\b[^.\n]{0,60}?(?:(\d+)\s*(?:to\s*(\d+)\s*)?(minutes?|mins?|hours?|hrs?))?",
    re.I,
)


def choose_omni_options(clean_body: str, base_timeout: int = 180) -> tuple[int, int]:
    """Return `(num_ctx, timeout_s)` scaled to recipe length."""
    n = len(clean_body or "")
    if n < 4500:
        return 4096, max(int(base_timeout), 180)
    if n <= 9000:
        return 8192, max(int(base_timeout), 240)
    return 12288, max(int(base_timeout), 360)


def validate_structure_card_omni_payload(obj: Any) -> tuple[bool, str]:
    """Validate that `obj` conforms to the 14-key STRUCTURE_CARD_OMNI schema."""
    if not isinstance(obj, dict):
        return False, "not_dict"
    missing = [k for k in STRUCTURE_CARD_OMNI_KEYS if k not in obj]
    if missing:
        return False, f"missing_keys:{','.join(missing)}"
    extra = [k for k in obj if k not in STRUCTURE_CARD_OMNI_KEYS]
    if extra:
        return False, f"extra_keys:{','.join(extra)}"
    if not isinstance(obj.get("canonical_title"), str) or not obj["canonical_title"].strip():
        return False, "empty_canonical_title"
    df = obj.get("dietary_flags")
    if not isinstance(df, dict) or set(df.keys()) != set(DIETARY_FLAG_KEYS):
        return False, "bad_dietary_flags"
    if not all(isinstance(df[k], bool) for k in DIETARY_FLAG_KEYS):
        return False, "non_bool_dietary_flags"
    igs = obj.get("ingredient_groups")
    if not isinstance(igs, list):
        return False, "bad_ingredient_groups"
    for grp in igs:
        if not isinstance(grp, dict) or not isinstance(grp.get("items"), list) or not all(isinstance(x, str) for x in grp["items"]):
            return False, "bad_ingredient_group_elem"
    steps = obj.get("method_steps")
    if not isinstance(steps, list):
        return False, "bad_method_steps"
    for st in steps:
        if isinstance(st, str):
            if not st.strip():
                return False, "empty_method_step"
        elif isinstance(st, dict):
            if not isinstance(st.get("text"), str) or not st["text"].strip():
                return False, "bad_method_step_elem"
        else:
            return False, "bad_method_step_elem"
    if not isinstance(obj.get("equipment"), list):
        return False, "bad_equipment"
    return True, "ok"


def _to_minutes(num_s: str, num2_s: str | None, unit_s: str) -> int:
    val = int(num2_s) if num2_s else int(num_s)
    return val * 60 if unit_s.lower().startswith("h") else val


def reconcile_omni_times(obj: dict, source_body: str = "") -> dict:
    """Reconcile `cook_minutes` and `passive_minutes` against explicit durations in `method_steps`."""
    if not isinstance(obj, dict):
        return obj
    step_txt = "\n".join(
        str(st.get("text") if isinstance(st, dict) else st) for st in (obj.get("method_steps") or [])
    )
    txt = step_txt.strip() or source_body
    micro_spans = [m.span() for m in _MICROWAVE_PREP_RE.finditer(txt)]
    active_mins = [
        _to_minutes(m.group(1), m.group(2), m.group(3))
        for m in _ACTIVE_DUR_RE.finditer(txt)
        if not any(ms[0] <= m.start() <= ms[1] for ms in micro_spans)
    ]
    cook_m = obj.get("cook_minutes")
    if active_mins:
        main_cook = max(active_mins)
        if isinstance(cook_m, int) and cook_m <= 3 and main_cook >= 8:
            obj["cook_minutes"] = main_cook
        elif cook_m is None and not re.search(r"\bno[- ]cook\b", txt, re.I):
            obj["cook_minutes"] = main_cook

    passive_mins = []
    for m in _PASSIVE_DUR_RE.finditer(txt):
        if m.group(1):
            passive_mins.append(_to_minutes(m.group(1), m.group(2), m.group(3)))
        elif "overnight" in m.group(0).lower():
            passive_mins.append(480)
    if obj.get("passive_minutes") is None and passive_mins:
        main_passive = max(passive_mins)
        if main_passive >= 15:
            obj["passive_minutes"] = main_passive
    return obj
