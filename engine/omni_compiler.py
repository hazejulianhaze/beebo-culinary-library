"""engine/omni_compiler.py — Public-safe 14-key STRUCTURE_CARD_OMNI schema validator,
dynamic context-window selector, and deterministic time reconciler.
"""
from __future__ import annotations

import math
import re
import unicodedata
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

_FRAC_VALS = {"¼": 0.25, "½": 0.5, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 0.125, "⅜": 0.375, "⅝": 0.625, "⅞": 0.875}
_DUR_NUM_PAT = r"(?:\d+\s*[¼½¾⅓⅔⅛⅜⅝⅞]|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞])"
_ACTIVE_VERB_RE = re.compile(
    r"\b(?:bake|baking|roast(?:ing)?|simmer(?:ing)?|mijoter|boil(?:ing)?|brais(?:e|ing)|grill(?:ing)?|broil(?:ing)?|fry(?:ing)?|saut[eé](?:ing)?|steam(?:ing)?|smok(?:e|ing)|cook(?:ing)?|slow[- ]?cook(?:ing)?|char(?:r(?:ed|ing)|grill(?:ing)?)?|set\s+a\s+timer\s+for|toast(?:ing)?|brown(?:ing)?|sear(?:ing)?|poach(?:ing)?|blanch(?:ing)?|process(?:ing)?|over\s+(?:a\s+)?(?:low|medium[- ]low|medium|medium[- ]high|high)\s+heat|cuire|cuisson|cuisez|revenir|bouillir|r[oô]ti(?:r|ssez)|r[eé]dui(?:re|sez)|saisi(?:r|ssez)|dore[rz]|grille[rz]|po[eê]le[rz]|frire|enfourne[rz]|chauffe[rz]|fondre|feu\s+(?:doux|moyen|vif|fort)|bubbl(?:e|ing)|sweat(?:ing)?)\b"
    r"|\b(?:transfer|return)\s+to\s+the\s+oven\b"
    r"|(?:^|[.;,]\s*|\band\s+|\bthen\s+)(?:gently\s+|slowly\s+)?heat(?:ing)?\s+(?!the\s+oven\b|oven\b)(?:(?:the|it|them|everything|mixture|sauce|soup|oil|butter|milk|cream|pan|skillet|pot)\b|through|gently|slowly|over|on|until|for|in\b)"
    r"|\bmelt(?:ing)?\b(?!\s+in\s+your\s+mouth)",
    re.I,
)
_ACTIVE_TAIL_PASSIVE_CUT_RE = re.compile(
    r"\b(?:then\s+)?(?:let\s+|leave\s+(?:it\s+|them\s+)?(?:to\s+)?)?(?:cool|rest|chill|stand|sit|marinate|refrigerate|steep(?:ing)?|infus(?:e|ing)|set\s+aside|turn\s+off\s+the\s+heat|remove\s+from\s+(?:the\s+)?heat)\b|\bleave\s+(?:it\s+|them\s+)?for\b",
    re.I,
)
_DUR_UNIT_PAT = (
    rf"(?:\b(?P<ch>{_DUR_NUM_PAT})\s*(?:hours?|hrs?|heures?)\s*(?:(?:and|,)\s*)?(?P<cm>{_DUR_NUM_PAT})\s*(?:minutes?|mins?)\b"
    rf"|\b(?P<r1>{_DUR_NUM_PAT})\s*(?:to|à|[–\-])\s*(?P<r2>{_DUR_NUM_PAT})\s*(?P<ru>minutes?|mins?|hours?|hrs?|heures?)\b"
    rf"|\b(?P<s1>{_DUR_NUM_PAT})\s*(?P<su>minutes?|mins?|hours?|hrs?|heures?)\b"
    rf"|\b(?P<a1>an?)\s+(?P<au>hour|minute)\b"
    rf"|\b(?P<cp>a\s+couple\s+of)\s+(?P<cpu>hours?|minutes?)\b)"
)
_DUR_TOKEN_RE = re.compile(_DUR_UNIT_PAT, re.I)
_SKIP_COOK_SENT_RE = re.compile(
    r"\b(?:variation|meanwhile|at\s+the\s+same\s+time|(?:for|to\s+make)\s+(?:mini\s+)?(?:cupcakes|muffins)|alternatively|microwave\b[^.\n]{0,50}\b(?:seconds?|1\s+minute|until\s+(?:melted|softened|warm)|to\s+(?:melt|soften|warm))|reheat|(?:keep|keeps|store|stored|lasts?|freeze|freezes?)\s+(?:for\s+)?(?:up\s+to\s+)?\d+\s+(?:days?|weeks?|months?)|in\s+advance)\b",
    re.I,
)
_STORAGE_SENT_RE = re.compile(
    r"\b(?:keeps?|store|stored|leftovers?|freezes?\s+well|may\s+be\s+stored|will\s+keep|make\s+ahead\b[^.\n]{0,60}\b(?:refrigerat\w*|stor\w*|kept|keep|freez\w*))\b",
    re.I,
)
_PASSIVE_DUR_RE = re.compile(
    rf"(?:\b(?:chill|refrigerate|freeze|marinate|brin(?:e|ing)|rest|rise|proof|prove|soak|steep|cool|dehydrate|ferment(?:ing)?|let\s+(?:(?:the\s+\w+|it|them)\s+)?sit|stand|infuse|let\s+set|leave\s+to\s+set(?:\s+\w+)?|set\s+(?:(?:the\s+\w+|\w+)\s+)?in\s+the\s+(?:fridge|refrigerator)|place\s+in\s+the\s+(?:fridge|refrigerator|freezer)|set\s+aside(?:\s+to\s+[a-z]+)?|setting\s+time)\b[^.\n]{{0,80}}?{_DUR_UNIT_PAT}|\b(?P<ov>overnight)\b)",
    re.I,
)
_SERVINGS_RAW_RE = re.compile(
    r"\bserves\s+(\d+)(?:\s*(?:to|[–\-])\s*(\d+))?(?!\s+(?:minutes?|hours?|days?)\b)\b"
    r"|\bfor\s+(\d+)(?:\s*(?:to|[–\-])\s*(\d+))?(?!\s+(?:[a-z\-]+\s+){0,2}(?:pies?|loaves?|loaf|cakes?|tarts?|jars?|terrines?|galantines?|p[aâ]t[eé]s?|batches?|cookies?|bars?|skewers?|muffins?|cupcakes?|rolls?|buns?|rounds?|sheets?|pans?|cups?|pints?|quarts?|minutes?|hours?|days?|g|kg|ml|l|oz|lb|lbs|grams?|kilograms?|pounds?|ounces?)\b)\b"
    r"|\bmakes\s+(\d+)(?:\s*(?:to|[–\-])\s*(\d+))?\s+(?:[a-z\-]+\s+){0,2}(?:servings?|portions?)\b",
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
    for ik in ("servings_min", "servings_max", "prep_minutes", "cook_minutes", "passive_minutes"):
        v = obj.get(ik)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool)):
            return False, f"non_int_{ik}"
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


def _parse_dur_num(s: str) -> float:
    s = s.strip()
    for ch, val in _FRAC_VALS.items():
        if ch in s:
            whole = s.replace(ch, "").strip()
            return (float(whole) if whole else 0.0) + val
    if " " in s and "/" in s:
        w, f = s.split(None, 1)
        a, b = f.split("/", 1)
        return float(w) + float(a) / float(b)
    if "/" in s:
        m_glued = re.fullmatch(r"([1-9])(1/2|1/3|2/3|1/4|3/4|1/8|3/8|5/8|7/8)", s)
        if m_glued:
            a_g, b_g = m_glued.group(2).split("/", 1)
            return float(m_glued.group(1)) + float(a_g) / float(b_g)
        a_s, b_s = s.split("/", 1)
        a_i, b_i = int(a_s), int(b_s)
        if a_i >= 2 and b_i > a_i and math.gcd(a_i, b_i) > 1:
            return float(b_i)
        return float(a_i) / float(b_i)
    return float(s)


def _to_minutes(num_s: str, num2_s: str | None, unit_s: str) -> int:
    val = max(_parse_dur_num(num_s), _parse_dur_num(num2_s)) if num2_s else _parse_dur_num(num_s)
    return round(val * 60) if unit_s.lower().startswith("h") else round(val)


def _dur_match_to_minutes(m: re.Match[str]) -> int:
    gd = m.groupdict()
    if gd.get("ch"):
        return round(_parse_dur_num(gd["ch"]) * 60 + _parse_dur_num(gd["cm"]))
    if gd.get("r1"):
        return _to_minutes(gd["r1"], gd["r2"], gd["ru"])
    if gd.get("s1"):
        return _to_minutes(gd["s1"], None, gd["su"])
    if gd.get("cp"):
        return 120 if (gd.get("cpu") or "").lower().startswith("h") else 2
    return 60 if (gd.get("au") or "").lower().startswith("h") else 1


def reconcile_omni_times(obj: dict, source_body: str = "") -> dict:
    """Reconcile `cook_minutes` and `passive_minutes` against explicit durations in `method_steps`."""
    if not isinstance(obj, dict):
        return obj
    steps_raw = [
        str(st.get("text") if isinstance(st, dict) else st) for st in (obj.get("method_steps") or [])
    ]
    txt_all = "\n".join(steps_raw).strip() or source_body

    _follow_dur_re = re.compile(r"\b(?:this|they|it)\s+(?:will\s+|should\s+)?(?:take|need)s?\b", re.I)
    per_step: list[int] = []
    for step_txt in (steps_raw or [source_body]):
        if re.match(r"^\s*variation\b", step_txt, re.I):
            continue
        prev_active_no_dur = False
        for sent in re.split(r"(?<=[.!?])\s+", step_txt):
            if _SKIP_COOK_SENT_RE.search(sent):
                prev_active_no_dur = False
                continue
            cut = re.split(r"\bor\s+(?:bake|roast|cook|simmer|grill|broil|fry)\b", sent, maxsplit=1, flags=re.I)[0]
            mv = _ACTIVE_VERB_RE.search(cut)
            if not mv:
                if (
                    prev_active_no_dur
                    and _follow_dur_re.search(sent)
                    and not _PASSIVE_DUR_RE.search(sent)
                    and not _STORAGE_SENT_RE.search(sent)
                ):
                    tail = _ACTIVE_TAIL_PASSIVE_CUT_RE.split(sent, maxsplit=1)[0]
                else:
                    prev_active_no_dur = False
                    continue
            else:
                tail = _ACTIVE_TAIL_PASSIVE_CUT_RE.split(cut[mv.start():], maxsplit=1)[0]
            durs = []
            for m in _DUR_TOKEN_RE.finditer(tail):
                d = _dur_match_to_minutes(m)
                if d <= 900:
                    if re.match(r"\s*(?:per\s+side|(?:on\s+)?each\s+side)\b", tail[m.end():], re.I):
                        d *= 2
                    if d <= 900:
                        durs.append(d)
            if durs:
                prev_active_no_dur = False
                per_step.append(
                    sum(durs)
                    if re.search(
                        r"\b(?:another|additional|further|then|more|flip\w*[^.\n]{0,40}\band\s+(?:broil|bake|cook|grill|sear|fry|roast)|turn\w*[^.\n]{0,40}\band\s+(?:broil|bake|cook|grill|sear|fry|roast))\b",
                        tail,
                        re.I,
                    )
                    else max(durs)
                )
            else:
                prev_active_no_dur = bool(
                    mv
                    and not re.search(r"\b(?:cool|rest|chill|refrigerat|marinat|stand|sit|preheat|steep|infus|set\s+aside)\b", sent, re.I)
                )

    cook_m = obj.get("cook_minutes")
    if per_step:
        tot = sum(per_step)
        est = tot if tot <= 900 else max(per_step)
        if cook_m is None and not re.search(r"\bno[- ]cook\b", txt_all, re.I):
            obj["cook_minutes"] = est
        elif isinstance(cook_m, int) and est <= 900 and cook_m < est and (est - cook_m >= 5) and (cook_m < max(per_step) or cook_m <= est * 0.7):
            obj["cook_minutes"] = est

    passive_mins: list[int] = []
    for sent in re.split(r"(?<=[.!?])\s+", txt_all):
        if _STORAGE_SENT_RE.search(sent):
            continue
        for m in _PASSIVE_DUR_RE.finditer(sent):
            passive_mins.append(480 if m.group("ov") else _dur_match_to_minutes(m))
    if passive_mins:
        main_passive = max(passive_mins)
        if main_passive >= 15 and (
            obj.get("passive_minutes") is None
            or (isinstance(obj.get("cook_minutes"), int) and obj["cook_minutes"] > 900 and main_passive >= obj["cook_minutes"])
        ):
            obj["passive_minutes"] = main_passive
    if obj.get("passive_minutes") is None:
        for grp in obj.get("ingredient_groups") or []:
            if isinstance(grp, dict) and any(
                re.search(r"\b(?:soaked|marinated|brined|chilled|refrigerated)\s+overnight\b", str(it), re.I)
                for it in (grp.get("items") or [])
            ):
                obj["passive_minutes"] = 480
                break
    cook_now = obj.get("cook_minutes")
    pass_now = obj.get("passive_minutes")
    if isinstance(cook_now, int) and cook_now > 900 and isinstance(pass_now, int) and pass_now >= cook_now:
        if per_step:
            tot = sum(per_step)
            est = tot if tot <= 900 else max(per_step)
            obj["cook_minutes"] = est if est <= 900 else None
        else:
            obj["cook_minutes"] = None

    prep_now = obj.get("prep_minutes")
    if isinstance(prep_now, int) and prep_now >= 720:
        cook_chk = obj.get("cook_minutes")
        pass_chk = obj.get("passive_minutes")
        is_cook_total = isinstance(cook_chk, int) and cook_chk >= 180 and prep_now <= cook_chk + 180
        if not is_cook_total and (pass_chk is None or (isinstance(pass_chk, int) and pass_chk < prep_now)):
            obj["passive_minutes"] = prep_now
        obj["prep_minutes"] = None

    return obj


def reconcile_omni_servings(obj: dict) -> dict:
    """Fill `servings_min`/`servings_max` from explicit serving `yield_raw` headers when null."""
    if not isinstance(obj, dict) or obj.get("servings_min") is not None:
        return obj
    yraw = str(obj.get("yield_raw") or "")
    if not yraw:
        return obj
    m = _SERVINGS_RAW_RE.search(yraw)
    if m:
        s1 = int(m.group(1) or m.group(3) or m.group(5))
        s2_raw = m.group(2) or m.group(4) or m.group(6)
        s2 = int(s2_raw) if s2_raw else s1
        if 1 <= s1 <= s2 <= 200:
            obj["servings_min"] = s1
            obj["servings_max"] = s2
    return obj


def normalize_numeric_token_counts(cnt: dict[str, int]) -> dict[str, int]:
    """Normalize leading-zero integer tokens (`'02'` -> `'2'`) and drop broken zero-only tokens."""
    out: dict[str, int] = {}
    for k, v in cnt.items():
        if re.fullmatch(r"0+", k):
            continue
        nk = k.lstrip("0") if k.isdigit() else k
        if nk:
            out[nk] = out.get(nk, 0) + v
    return out


_AMOUNTS_HDR_RE = re.compile(r"^(?:#{1,3}\s*)?Amounts\s*:\s*$", re.I)
_QTY_UNIT_LINE_RE = re.compile(
    r"^(?:[\d¼½¾⅓⅔⅛⅜⅝⅞.,/\s\-]+(?:g|kg|mg|ml|cl|dl|l|oz|lb|lbs|tsp|tbsp|cups?|pcs?|pieces?|slices?|pinch|dash)\b.*|to\s+(?:garnish|taste|serve))$",
    re.I,
)
_REPEAT_YIELD_RE = re.compile(r"^(?:MAKES|SERVES|YIELD)\b.{0,40}\d+", re.I)


def reunite_detached_amounts_column(text: str) -> tuple[str, bool]:
    """Reunite graphic-layout cards that place dot-leader ingredient names in one block
    and a detached `Amounts:` column later in the card."""
    lines = text.splitlines()
    amt_idx = next((i for i, ln in enumerate(lines) if _AMOUNTS_HDR_RE.match(ln.strip())), -1)
    if amt_idx == -1:
        return text, False

    amt_end = amt_idx + 1
    amounts: list[str] = []
    while amt_end < len(lines):
        s = lines[amt_end].strip()
        if not s:
            if amounts:
                break
            amt_end += 1
            continue
        if _QTY_UNIT_LINE_RE.match(s) or re.match(r"^\d+(?:[.,/]\d+)?\s*(?:g|kg|ml|l|oz|lb)\b", s, re.I):
            amounts.append(s)
            amt_end += 1
        else:
            break

    if len(amounts) < 2:
        return text, False

    ing_indices = [
        i for i in range(amt_idx)
        if lines[i].strip()
        and not lines[i].strip().startswith(("#", "---", "**Source"))
        and ":" not in lines[i].strip()[:20]
        and re.search(r"\.\.\s*$|\s\.\s*$", lines[i].strip())
    ]
    if len(ing_indices) < len(amounts):
        return text, False

    new_lines = list(lines)
    for idx, amt in zip(ing_indices[: len(amounts)], amounts):
        clean_ing = re.sub(r"[\s.]+$", "", new_lines[idx].strip())
        new_lines[idx] = f"{amt} {clean_ing}"

    del new_lines[amt_idx:amt_end]
    out = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")
    return out, (out != text)


def detect_repeat_yield_split_points(text: str) -> list[tuple[str, str]] | None:
    """Detect fused multi-recipe cards where a completed recipe is followed by a short
    dish title + fresh `MAKES`/`SERVES` yield header + fresh ingredients + method."""
    c_idx = text.find("## Content\n")
    body = text[c_idx + len("## Content\n"):] if c_idx != -1 else text
    lines = body.splitlines()
    yield_idxs = [i for i, ln in enumerate(lines) if _REPEAT_YIELD_RE.match(ln.strip())]
    if len(yield_idxs) < 2:
        return None

    splits: list[tuple[int, str]] = []
    for yi in yield_idxs[1:]:
        ti = yi - 1
        while ti >= 0 and not lines[ti].strip():
            ti -= 1
        if ti <= 5:
            continue
        cand_t = lines[ti].strip()
        if 2 <= len(cand_t) <= 65 and not cand_t.endswith((".", "!", "?", ",")) and not re.match(r"^(?:\d|#|##|###)", cand_t):
            splits.append((ti, cand_t))

    if not splits:
        return None

    parts: list[tuple[str, str]] = []
    prev_start = 0
    m_h1 = re.search(r"^#\s+(.+)$", text, re.M)
    prev_title = m_h1.group(1).strip() if m_h1 else lines[0].strip()
    for split_i, next_title in splits:
        chunk = "\n".join(lines[prev_start:split_i]).strip()
        if len(chunk.split()) >= 25:
            parts.append((prev_title, chunk))
        prev_start = split_i + 1
        prev_title = next_title.title() if next_title.islower() else next_title
    last_chunk = "\n".join(lines[prev_start:]).strip()
    if len(last_chunk.split()) >= 25:
        parts.append((prev_title, last_chunk))

    return parts if len(parts) >= 2 else None


def normalize_omni_aliases(obj: Any) -> Any:
    """Fold common time-alias keys (e.g. `inactive_minutes`, `hands_off_time` -> `passive_minutes`)
    into the canonical 14-key schema before strict validation."""
    if not isinstance(obj, dict):
        return obj
    aliases = (
        ("inactive_minutes", "passive_minutes"),
        ("hands_off_minutes", "passive_minutes"),
        ("rest_minutes", "passive_minutes"),
        ("resting_minutes", "passive_minutes"),
        ("chill_minutes", "passive_minutes"),
        ("chilling_minutes", "passive_minutes"),
        ("rise_minutes", "passive_minutes"),
        ("rising_minutes", "passive_minutes"),
        ("proving_minutes", "passive_minutes"),
        ("proofing_minutes", "passive_minutes"),
        ("marinating_minutes", "passive_minutes"),
        ("standing_minutes", "passive_minutes"),
        ("cooling_minutes", "passive_minutes"),
        ("soaking_minutes", "passive_minutes"),
        ("steeping_minutes", "passive_minutes"),
        ("setting_minutes", "passive_minutes"),
        ("setting_time", "passive_minutes"),
        ("wait_minutes", "passive_minutes"),
        ("wait_time", "passive_minutes"),
        ("fermenting_minutes", "passive_minutes"),
        ("fermenting_time", "passive_minutes"),
        ("fermentation_minutes", "passive_minutes"),
        ("fermentation_time", "passive_minutes"),
        ("hands_off_time", "passive_minutes"),
        ("inactive_time", "passive_minutes"),
        ("resting_time", "passive_minutes"),
        ("chilling_time", "passive_minutes"),
        ("rising_time", "passive_minutes"),
        ("proving_time", "passive_minutes"),
        ("proofing_time", "passive_minutes"),
        ("standing_time", "passive_minutes"),
        ("cooling_time", "passive_minutes"),
        ("marinating_time", "passive_minutes"),
        ("passive_time", "passive_minutes"),
        ("active_minutes", "prep_minutes"),
        ("hands_on_minutes", "prep_minutes"),
        ("preparation_minutes", "prep_minutes"),
        ("effort_minutes", "prep_minutes"),
        ("hands_on_time", "prep_minutes"),
        ("active_time", "prep_minutes"),
        ("prep_time", "prep_minutes"),
        ("proc_minutes", "prep_minutes"),
        ("preparation_time", "prep_minutes"),
        ("effort_time", "prep_minutes"),
        ("bake_minutes", "cook_minutes"),
        ("baking_minutes", "cook_minutes"),
        ("cooking_minutes", "cook_minutes"),
        ("roast_minutes", "cook_minutes"),
        ("simmer_minutes", "cook_minutes"),
        ("cook_time", "cook_minutes"),
        ("cooking_time", "cook_minutes"),
        ("baking_time", "cook_minutes"),
    )
    for src_k, dst_k in aliases:
        if src_k in obj:
            val = obj.pop(src_k)
            if obj.get(dst_k) is None and isinstance(val, int) and not isinstance(val, bool):
                obj[dst_k] = val
    for drop_k in ("total_minutes", "total_time", "elapsed_minutes", "elapsed_time", "notes", "storage", "storage_notes", "storage_time"):
        obj.pop(drop_k, None)
    for tk in ("prep_minutes", "cook_minutes", "passive_minutes"):
        tv = obj.get(tk)
        if isinstance(tv, str):
            mt = _DUR_TOKEN_RE.search(tv)
            if mt:
                obj[tk] = _dur_match_to_minutes(mt)
            elif tv.strip().isdigit():
                obj[tk] = int(tv.strip())
            else:
                obj[tk] = None
    for sk in ("servings_min", "servings_max"):
        sv = obj.get(sk)
        if isinstance(sv, str):
            obj[sk] = int(sv.strip()) if sv.strip().isdigit() else None
    return obj


_ASCII_GLUED_UNIT_PAT = r"(?:cups?|tbsp\.?|tsp\.?|tablespoons?|teaspoons?|oz\.?|ounces?|lb\.?|lbs\.?|pounds?|quarts?|qts?\.?|pints?|pts?\.?|inches?|in\.|cm|mm|kg|g|ml|l|sticks?|cloves?|cans?|slices?|bags?|bottles?|jars?|bunches?|heads?|sprigs?|hours?|hrs?|heures?|minutes?|mins?|days?)\b"
_ASCII_GLUED_MIXED_RE = re.compile(
    rf"(?<!\d)(?<!/)([1-9])(1/2|1/3|2/3|1/4|3/4|1/8|3/8|5/8|7/8)(?=\s*[-–]?\s*{_ASCII_GLUED_UNIT_PAT}|\s*\()",
    re.I,
)
_SUP_DIGIT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_SUB_DIGIT_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SUP_SUB_FRAC_RE = re.compile(r"(\d)?([⁰¹²³⁴⁵⁶⁷⁸⁹]+)\s*[⁄/]\s*([₀₁₂₃₄₅₆₇₈₉]+)")


def normalize_broken_pdf_fractions(text: str) -> str:
    """Repair broken PDF Unicode fraction-slash (U+2044) stacked numerators, trailing
    denominators, linebreaks, and fused mixed fractions (Unicode & ASCII)."""
    if not text:
        return text
    out = text
    if _SUP_SUB_FRAC_RE.search(out):
        out = _SUP_SUB_FRAC_RE.sub(
            lambda m: f"{(m.group(1) + ' ') if m.group(1) else ''}{m.group(2).translate(_SUP_DIGIT_MAP)}/{m.group(3).translate(_SUB_DIGIT_MAP)}",
            out,
        )
    if "⁄" in out:
        lines = out.splitlines()
        out_lines: list[str] = []
        i, n = 0, len(lines)
        while i < n:
            if re.fullmatch(r"\d+\s*⁄", lines[i].strip()):
                nums: list[str] = []
                j = i
                while j < n:
                    s = lines[j].strip()
                    if not s:
                        j += 1
                        continue
                    m_num = re.fullmatch(r"(\d+)\s*⁄", s)
                    if m_num:
                        nums.append(m_num.group(1))
                        j += 1
                    else:
                        break
                if len(nums) >= 2:
                    hdr_line = None
                    k = j
                    while k < n and not lines[k].strip():
                        k += 1
                    if k < n and re.fullmatch(r"##\s*Ingredients", lines[k].strip(), re.I):
                        hdr_line = lines[k]
                        k += 1
                    denom_idxs: list[int] = []
                    m_idx = k
                    while m_idx < n and len(denom_idxs) < len(nums):
                        s = lines[m_idx].strip()
                        if not s:
                            m_idx += 1
                            continue
                        if re.match(r"^[2348]\b(?!\s*[⁄.])", s):
                            denom_idxs.append(m_idx)
                            m_idx += 1
                        else:
                            break
                    if len(denom_idxs) == len(nums):
                        if hdr_line is not None:
                            out_lines.append(hdr_line)
                        for num, di in zip(nums, denom_idxs):
                            out_lines.append(f"{num}⁄{lines[di].strip()}")
                        i = denom_idxs[-1] + 1
                        continue
            out_lines.append(lines[i])
            i += 1

        final_lines: list[str] = []
        i, m = 0, len(out_lines)
        while i < m:
            ln = out_lines[i]
            if re.search(r"\d+\s*⁄(?!\d)", ln):
                j = i + 1
                while re.search(r"\d+\s*⁄(?!\d)", ln):
                    k = j
                    while k < m and not out_lines[k].strip():
                        k += 1
                    if k < m and re.fullmatch(r"[2348]", out_lines[k].strip()):
                        denom = out_lines[k].strip()
                        ln = re.sub(r"(\d+)\s*⁄(?!\d)", rf"\1⁄{denom}", ln, count=1)
                        j = k + 1
                    else:
                        break
                final_lines.append(ln)
                i = j
                continue
            final_lines.append(ln)
            i += 1

        out = "\n".join(final_lines)
        out = re.sub(r"(\d+)\s*⁄\s*\n+(##\s*Ingredients\s*\n+)([2348])\b(?!\s*[⁄.])", r"\2\1⁄\3", out)
        out = re.sub(r"(\d+)\s*⁄\s*\n+([2348])\b(?!\s*[⁄.])", r"\1⁄\2", out)
        out = re.sub(r"\b(\d+)([1357])⁄([248])\b", r"\1 \2/\3", out)
        out = re.sub(r"\b(\d+)([12])⁄(3)\b", r"\1 \2/\3", out)
        out = re.sub(r"(\d+)⁄(\d+)", r"\1/\2", out)
    if "/" in out:
        out = _ASCII_GLUED_MIXED_RE.sub(r"\1 \2", out)
    if " ." in out:
        out = re.sub(r"(?<!\d)(\d+)\s+\.(\d+)(?=\s*(?:lb|lbs|oz|kg|g|ml|l|cups?|tbsp|tsp)\b)", r"\1.\2", out, flags=re.I)
    return out


_MEAT_FAT_RE = re.compile(
    r"\b(?:lard|tallow|schmaltz|suet|bacon|pancetta|prosciutto|guanciale|pork|beef|veal|lamb|mutton|venison|chicken|turkey|duck|goose|poultry|quail|rabbit|sausage|chorizo|salami|ham|anchov(?:y|ies)|oysters?|shrimp|prawns?|crab|lobster|clams?|mussels?|scallops?|squid|octopus|salmon|tuna|cod|haddock|pollock|halibut|trout|sardines?|mackerel|herring|sea\s+bass|snapper|tilapia|catfish|swordfish|monkfish|sole|plaice|fish\s+sauce|fish\s+stock|bone\s+broth|bonito|dashi|gelatine?|demi[- ]glace|caldo\s+de\s+(?:pollo|res|carne|pescado|cerdo|gallina|pavo)|pollo|cerdo|jam[oó]n|tocino|manteca\s+de\s+cerdo|chicharr[oó]n|carnitas|camar[oó]n(?:es)?|pescado|at[uú]n|salm[oó]n|poulet|b[oœ]uf|veau|porc|agneau|canard|jambon|lardons?|volaille|crevettes?|saumon|cabillaud|bouillon\s+de\s+(?:poule|poulet|volaille|b[oœ]uf|veau|poisson)|fond\s+de\s+(?:volaille|veau|b[oœ]uf|canard|gibier)|fumet\s+de\s+poisson|chair\s+[aà]\s+saucisse|saucisses?|chorizos?)\b",
    re.I,
)
_DAIRY_RE = re.compile(
    r"\b(?:butter|buttermilk|single\s+cream|double\s+cream|clotted\s+cream|heavy\s+cream|whipping\s+cream|sour\s+cream|cr[eè]me\s+fra[iî]che|half[- ]and[- ]half|whole\s+milk|skim\s+milk|condensed\s+milk|evaporated\s+milk|milk\s+powder|cream\s+cheese|goat(?:'s)?\s+cheese|ricotta|mascarpone|parmesan|pecorino|cheddar|mozzarella|gruy[eè]re|taleggio|fontina|feta|brie|camembert|burrata|halloumi|paneer|labneh|yogurt|ghee|whey|queso|crema\s+(?:fresca|mexicana|espesa|agria|[aá]cida|para\s+batir)|leche(?:\s+(?:entera|evaporada|condensada))?|mantequilla|beurre|fromage|cr[eè]me\s+(?:liquide|enti[eè]re|[eé]paisse|fleurette|fouett[eé]e)|lait(?:\s+(?:entier|demi[- ]?[eé]cr[eé]m[eé]|concentr[eé]))?)\b",
    re.I,
)
_PLANT_DAIRY_PREFIX_RE = re.compile(
    r"\b(?:peanut|almond|cashew|coconut|cocoa|apple|pumpkin|sunflower|sesame|oat|soy|rice|hemp|vegan|plant|non-dairy|shea)\s+(?:butter|milk|cream|cheese|yogurt)\b|\bbutter\s+(?:lettuce|beans?|squash)\b|\bcream\s+of\s+(?:tartar|coconut)\b|\bbeurre\s+de\s+(?:cacao|cacahu[eè]te|karit[eé]|amande|noisette|pommes?)\b|\blait\s+de\s+(?:coco|soja|amande|avoine|riz)\b|\bleche\s+de\s+(?:coco|soya|soja|almendra|avena|arroz|tigre)\b|\bcr[eè]me\s+de\s+(?:coco|marrons?|cassis|menthe|tartre)\b|\bcrema\s+de\s+(?:coco|cacahuate|man[ií]|almendra)\b",
    re.I,
)
_EGG_HONEY_RE = re.compile(r"\b(?:eggs?|egg\s+yolks?|egg\s+whites?|honey|mayonnaise|[oœ]ufs?|huevos?|miel)\b", re.I)
_GLUTEN_RE = re.compile(
    r"\b(?:wheat\s+flour|all[- ]purpose\s+flour|plain\s+flour|bread\s+flour|cake\s+flour|pastry\s+flour|strong\s+white\s+flour|self[- ]raising\s+flour|self[- ]rising\s+flour|00\s+flour|semolina|puff\s+pastry|shortcrust\s+pastry|phyllo|filo|pasta|spaghetti|macaroni|penne|fettuccine|linguine|tagliatelle|lasagn[ae]|orzo|rigatoni|ditalini|ziti|fusilli|farfalle|orecchiette|tortellini|tortelloni|ravioli|bucatini|pappardelle|rotini|cannelloni|manicotti|jumbo\s+shells|pasta\s+shells|gnocchi|brioche|ciabatta|baguette|focaccia|sourdough|challah|croutons?|saltines?|flour\s+tortillas?|breadcrumbs|panko|barley|rye\s+flour|couscous|bulgur|farro|spelt|freekeh|seitan|soy\s+sauce|udon|ramen|macaronis|spaghettis|tagliatelles|lasagnes|raviolis|gnocchis|nouilles|p[aâ]tes|p[aâ]te\s+(?:[aà]\s+(?:pain|tarte|pizza)|feuillet[eé]e|bris[eé]e|sabl[eé]e)|chapelure|biscottes?|baguettes|brioches|croissants?)\b",
    re.I,
)
_GLUTEN_EXEMPT_RE = re.compile(
    r"\b(?:gluten[- ]free|tamari|optional|or\s+|rice\s+pasta|corn\s+pasta|chickpea\s+pasta|bean\s+pasta|buckwheat|cannelloni\s+beans?|cauliflower\s+gnocchi|ricotta\s+gnocchi|to\s+serve|for\s+serving|nouilles\s+de\s+riz|sans\s+gluten)\b",
    re.I,
)
_NUT_RE = re.compile(
    r"\b(?:almonds?|walnuts?|pecans?|hazelnuts?|pistachios?|cashews?|macadamias?|pine\s+nuts?|peanuts?|peanut\s+oil|chestnuts?|brazil\s+nuts?|praline|marzipan)\b",
    re.I,
)
_NUT_EXEMPT_RE = re.compile(
    r"\b(?:water\s+chestnuts?|chestnut\s+mushrooms?|mushrooms?\s*(?:\(|,\s*(?:such\s+as|like|including)\b|or\s+)[^.\n]{0,30}\bchestnut\b|nut[- ]free|optional|or\s+|to\s+serve)\b",
    re.I,
)


_NEGATED_REPL_CLAUSE_RE = re.compile(r"\b(?:instead\s+of|in\s+place\s+of|rather\s+than)\b[^,);]*", re.I)


def reconcile_omni_dietary_flags(obj: dict) -> dict:
    """Reconcile `dietary_flags` against non-optional animal/dairy/egg/gluten ingredients."""
    if not isinstance(obj, dict):
        return obj
    df = obj.get("dietary_flags")
    if not isinstance(df, dict):
        return obj
    for grp in obj.get("ingredient_groups") or []:
        if not isinstance(grp, dict):
            continue
        for raw_item in grp.get("items") or []:
            low = str(raw_item or "").strip().lower()
            if not low:
                continue
            low = _NEGATED_REPL_CLAUSE_RE.sub("", low).strip()
            if not low:
                continue
            if not _GLUTEN_EXEMPT_RE.search(low) and _GLUTEN_RE.search(low):
                df["gluten_free"] = False
            if not _NUT_EXEMPT_RE.search(low) and _NUT_RE.search(low):
                df["nut_free"] = False
            if re.search(r"\b(?:optional|or\s+vegetable|vegetable\s+or|or\s+mushroom|vegan|plant-based|dairy-free|non-dairy|v[eé]g[eé]tal|ou\s+l[eé]gumes)\b", low):
                continue
            if _MEAT_FAT_RE.search(re.sub(r"\b(?:coconut\s+bacon|beefsteak\s+tomato|c[oœ]ur[- ]de[- ]b[oœ]uf|oyster\s+mushroom|eggplant|white\s+rabbit|duck\s+egg|mushroom\s+demi[- ]glace)\b", "", low)):
                df["vegetarian"] = False
                df["vegan"] = False
            if _DAIRY_RE.search(_PLANT_DAIRY_PREFIX_RE.sub("", low)):
                df["dairy_free"] = False
                df["vegan"] = False
            if _EGG_HONEY_RE.search(re.sub(r"\b(?:eggplant|flax\s+egg)\b", "", low)):
                df["vegan"] = False
    if df.get("vegan") and not df.get("vegetarian"):
        df["vegan"] = False
    return obj


_EQUIP_SIZE_LINE_RE = re.compile(
    r"\b(?:pint|quart|cup)[- ]?(?:sized\s+)?(?:mason\s+|canning\s+|glass\s+)?(?:jars?|containers?|bowls?|dishes?|pans?|tins?|molds?)\b",
    re.I,
)
_VULGAR_FRACS = {
    "¼": "1/4", "½": "1/2", "¾": "3/4", "⅓": "1/3", "⅔": "2/3",
    "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}
_UNIT_MAP = {
    "g": "g", "gr": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg", "mg": "mg",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml",
    "millilitre": "ml", "millilitres": "ml", "cl": "cl", "dl": "dl",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l",
    "oz": "oz", "ounce": "oz", "ounces": "oz",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "cup": "cup", "cups": "cup",
    "tbsp": "tbsp", "tbsps": "tbsp", "tablespoon": "tbsp", "tablespoons": "tbsp",
    "tsp": "tsp", "tsps": "tsp", "teaspoon": "tsp", "teaspoons": "tsp",
    "quart": "qt", "quarts": "qt", "pint": "pt", "pints": "pt",
}
_QTY_UNIT_PAIR_RE = re.compile(
    r"(?P<qty>\d+[^\S\n]+\d+[/⁄]\d+|\d+[/⁄]\d+|(?:\d+[^\S\n]*)?[¼½¾⅓⅔⅛⅜⅝⅞]|\d+(?:[.,]\d+)?)"
    r"\s*[-–]?\s*(?P<u1>fl\.?\s*oz|" + "|".join(sorted(_UNIT_MAP, key=len, reverse=True)) + r")(?![A-Za-z])",
    re.I,
)
_ING_LEAD_PAIR_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\d+[^\S\n]+\d+[/⁄]\d+|\d+[/⁄]\d+|(?:\d+[^\S\n]*)?[¼½¾⅓⅔⅛⅜⅝⅞]|\d+(?:[.,]\d+)?)\s*(?:[-–]\s*\d+)?\s*(?:fl\.?\s*oz|" + "|".join(sorted(_UNIT_MAP, key=len, reverse=True)) + r")\b",
    re.I,
)


def _count_src_line_hits(nk: str, norm_src_lns: list[str]) -> int:
    if not nk:
        return 0
    toks_nk = re.findall(r"[a-z0-9/]+", nk)
    hits = 0
    for ln_k in norm_src_lns:
        if nk == ln_k or (len(nk) >= 12 and nk in ln_k):
            hits += 1
            continue
        toks_ln = re.findall(r"[a-z0-9/]+", ln_k)
        if toks_nk and toks_nk == toks_ln:
            hits += 1
        elif len(toks_nk) >= 3 and len(toks_nk) == len(toks_ln):
            diffs = [(a, b) for a, b in zip(toks_nk, toks_ln) if a != b]
            if (
                len(diffs) == 1
                and len(diffs[0][0]) >= 4
                and len(diffs[0][1]) >= 4
                and difflib.SequenceMatcher(None, diffs[0][0], diffs[0][1]).ratio() >= 0.75
            ):
                hits += 1
    return hits


_META_ONLY_ING_ITEM_RE = re.compile(
    r"^(?:MAKES|SERVES|YIELD|PREP(?:ARATION)?|COOK(?:ING)?|TOTAL\s+TIME|ACTIVE\s+TIME|PASSIVE\s+TIME|LEVEL|DIFFICULTY|STORAGE)\s*:?\s*(?:\d|SERVES|MAKES|ABOUT|EASY|MEDIUM|HARD|UP\s+TO|$)",
    re.I,
)
_NUTRITION_SINGLE_ITEM_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*(?:mg|mcg|re|iu)\s+(?:potassium|phosphorus|calcium|cholesterol|vitamin\s+[a-z0-9]+)|vitamin\s+[a-z0-9]+\s+\d+(?:\.\d+)?\s*(?:%|mg|mcg|re|iu)?|of\s+\d+[- ]layer\s+cake,\s+without\s+frosting,\s+\d+g)\s*$",
    re.I,
)


def reconcile_omni_ingredient_groups(obj: dict, source_body: str = "") -> dict:
    """Drop intra-group LLM duplicates, exact duplicate named groups, and items in
    `group: null` that duplicate an item in a named subgroup when `src_hits <= 1`."""
    if not isinstance(obj, dict):
        return obj
    grps = obj.get("ingredient_groups")
    if not isinstance(grps, list) or not grps:
        return obj
    norm_src_lns = [_norm_dedup_key(ln) for ln in (source_body or "").splitlines() if ln.strip()]
    collapsed_src = " ".join(norm_src_lns)

    def _src_hits(nk_s: str) -> int:
        h = _count_src_line_hits(nk_s, norm_src_lns)
        if len(nk_s) >= 12:
            h = max(h, collapsed_src.count(nk_s))
        return h

    seen_named: set[tuple[str, tuple[str, ...]]] = set()
    deduped_grps: list[dict] = []
    for g in grps:
        if not isinstance(g, dict):
            continue
        gname = g.get("group")
        if isinstance(gname, str) and re.match(r"^\s*nutrition(?:al)?(?:\s+(?:information|facts|analysis|values?|per\s+serving|per\s+portion))*\s*:?\s*$", gname, re.I):
            continue
        raw_items = g.get("items") or []
        seen_in_g: dict[str, int] = {}
        items = []
        for it in raw_items:
            s_it = str(it)
            if _NUTRITION_HDR_RE.match(s_it.strip()) or _NUTRITION_STAT_LINE_RE.search(s_it) or _NUTRITION_SINGLE_ITEM_RE.match(s_it.strip()):
                continue
            nk = _norm_dedup_key(s_it)
            if nk and seen_in_g.get(nk, 0) >= 1 and _src_hits(nk) <= seen_in_g[nk]:
                continue
            items.append(it)
            if nk:
                seen_in_g[nk] = seen_in_g.get(nk, 0) + 1
        if items and all(_META_ONLY_ING_ITEM_RE.match(str(it).strip()) for it in items):
            items = []
        g_clean = {**g, "items": items}
        if isinstance(gname, str) and gname.strip():
            sig = (gname.strip().lower(), tuple(_norm_dedup_key(str(it)) for it in items if str(it).strip()))
            if sig in seen_named:
                continue
            seen_named.add(sig)
        deduped_grps.append(g_clean)
    named_keys = {
        _norm_dedup_key(str(it))
        for g in deduped_grps
        if isinstance(g.get("group"), str) and g["group"].strip()
        for it in (g.get("items") or [])
        if str(it).strip()
    }
    if named_keys and any(not (isinstance(g.get("group"), str) and g["group"].strip()) for g in deduped_grps):
        final_grps: list[dict] = []
        for g in deduped_grps:
            gname = g.get("group")
            if isinstance(gname, str) and gname.strip():
                final_grps.append(g)
                continue
            kept_items = [
                it for it in (g.get("items") or [])
                if not ((nk := _norm_dedup_key(str(it))) and nk in named_keys and _src_hits(nk) <= 1)
            ]
            if kept_items:
                final_grps.append({**g, "items": kept_items})
        if final_grps:
            deduped_grps = final_grps
    obj["ingredient_groups"] = deduped_grps
    return obj


def _canon_qty_token(raw_q: str) -> str:
    q = raw_q.strip()
    for vf, ascii_f in _VULGAR_FRACS.items():
        if vf in q:
            q = q.replace(vf, f" {ascii_f}").strip()
    q = re.sub(r"\s+", " ", q).replace("⁄", "/")
    if " " in q and "/" in q:
        whole_s, frac_s = q.split(" ", 1)
        num_s, den_s = frac_s.split("/", 1)
        if whole_s.isdigit() and num_s.isdigit() and den_s.isdigit() and int(den_s) > 0:
            return f"{int(whole_s) * int(den_s) + int(num_s)}/{int(den_s)}"
    if q.isdigit():
        return q.lstrip("0") or ""
    return q


def extract_qty_unit_pairs(text: str) -> dict[tuple[str, str], int]:
    """Return multiset of `(canonical_qty, canonical_unit)` pairs in `text`."""
    counts: dict[tuple[str, str], int] = {}
    for m in _QTY_UNIT_PAIR_RE.finditer(text or ""):
        q = _canon_qty_token(m.group("qty"))
        if not q:
            continue
        u_raw = re.sub(r"[\s.]+", " ", m.group("u1").lower()).strip()
        u = "fl_oz" if u_raw.startswith("fl") else _UNIT_MAP.get(u_raw, u_raw)
        counts[(q, u)] = counts.get((q, u), 0) + 1
    return counts


_SUBSECTION_HDR_RE = re.compile(r"^(?:#{3,4}\s+\S|for\s+the\s+\S|to\s+(?:serve|finish|assemble|garnish)\b)", re.I)
_ING_QTY_DUP_RE = re.compile(
    r"(?:\d|[¼½¾⅓⅔⅛⅜⅝⅞])(?:.*(?:\b(?:cup|cups|tbsp\.?|tsp\.?|tablespoons?|teaspoons?|oz\.?|ounces?|lb\.?|lbs\.?|pounds?|g|grams?|kg|ml|milliliters?|l|liters?|quarts?|pints?|cloves?|sticks?|cans?|packages?|slices?|heads?|bunches?|eggs?)\b|\s[TtCc]\.))",
    re.I,
)


def _norm_dedup_key(ln: str) -> str:
    s = ln
    for vf, af in _VULGAR_FRACS.items():
        if vf in s:
            s = re.sub(rf"(?<=\d){vf}", f" {af}", s).replace(vf, af)
    s = unicodedata.normalize("NFKC", s).strip().lower()
    s = s.replace("⁄", "/")
    s = re.sub(r"^[•*\-–—·▪◦>\s]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


_BARE_SEC_WORD_RE = re.compile(
    r"\b(?:rub|sauce|marinade|dressing|glaze|frosting|icing|topping|filling|dough|crust|pastry|syrup|caramel|pistou|salsa|relish|chutney|broth|stock|garnish|salad|soup|crumble|streusel|batter|brine|pickles?|vinaigrette|aioli|compote|custard|ganache|meringue|mousse|pur[eé]e|dip|paste|base|assembly|serving|glazing|stuffing|gravy|reduction|jam|curd|jelly|preserve|confit|ragu|rag[uù]|stew|curry|cake|tart|pie)\b",
    re.I,
)
_YIELD_RESET_RE = re.compile(r"^(?:MAKES|SERVES|YIELD)\b", re.I)
_GENERIC_ING_HDR_SKIP = frozenset({
    "salt", "water", "pepper", "oil", "olive oil", "vegetable oil", "sugar",
    "butter", "unsalted butter", "cream", "heavy cream", "milk", "eggs", "flour", "ice",
})


def _is_dedup_block_boundary(s: str) -> tuple[bool, str]:
    if not s:
        return False, ""
    if _SUBSECTION_HDR_RE.match(s):
        return True, re.sub(r"^#{1,4}\s+", "", s).strip().lower()
    if _YIELD_RESET_RE.match(s):
        return True, f"__yield__{s.strip().lower()}"
    if not s.startswith("#") and 4 <= len(s) <= 48 and not re.search(r"\d", s) and s.isupper() and len(s.split()) >= 2:
        return True, s.strip().lower()
    return False, ""


def _is_dedup_line_boundary(s: str) -> tuple[bool, str]:
    is_b, hkey = _is_dedup_block_boundary(s)
    if is_b:
        return True, ("" if hkey.startswith("__yield__") else hkey)
    if not s:
        return False, ""
    if len(s) >= 65 and (s.endswith((".", "!", "?")) or ". " in s) and not re.match(r"^\s*(?:[-*•]\s*)?(?:\d+|[¼½¾⅓⅔⅛⅜⅝⅞])", s):
        return True, ""
    low = s.strip().lower()
    if low in _GENERIC_ING_HDR_SKIP:
        return False, ""
    if not s.startswith("#") and 4 <= len(s) <= 48 and not re.search(r"\d", s) and "(" not in s and "," not in s and not s.endswith((".", ";")):
        if (s.isupper() and len(s.split()) <= 6) or (_BARE_SEC_WORD_RE.search(s) and s[0].isupper() and len(s.split()) <= 7):
            return True, low
    return False, ""


def dedup_ocr_duplicate_lines(norm_text: str) -> str:
    """Remove upstream OCR duplicate ingredient lines (same-section NFKC duplicates) and
    repeated >=3-line contiguous blocks, without stripping distinct subcomponent ingredients."""
    if not norm_text:
        return norm_text
    lines = norm_text.splitlines()
    non_empty = [(idx, _norm_dedup_key(ln), ln.strip()) for idx, ln in enumerate(lines) if ln.strip()]
    sec_tags: list[str] = []
    cur_sec = ""
    for _idx, _nk, raw_s in non_empty:
        is_b, hkey = _is_dedup_block_boundary(raw_s)
        if is_b:
            cur_sec = hkey
        sec_tags.append(cur_sec)

    drop_idxs: set[int] = set()
    seen_blocks: dict[tuple[str, str, str], set[str]] = {}
    pos = 0
    while pos <= len(non_empty) - 3:
        key3 = (non_empty[pos][1], non_empty[pos + 1][1], non_empty[pos + 2][1])
        if all(len(x) >= 4 for x in key3) and key3 in seen_blocks:
            end = pos + 3
            while end < len(non_empty):
                prev_k3 = (non_empty[end - 2][1], non_empty[end - 1][1], non_empty[end][1])
                if prev_k3 in seen_blocks:
                    end += 1
                else:
                    break
            run_len = end - pos
            if sec_tags[pos] in seen_blocks[key3] or run_len >= 6:
                for p_i in range(pos, end):
                    drop_idxs.add(non_empty[p_i][0])
                pos = end
                continue
        if all(len(x) >= 4 for x in key3):
            seen_blocks.setdefault(key3, set()).add(sec_tags[pos])
        pos += 1

    out_lines: list[str] = []
    seen_in_section: dict[str, int] = {}
    recent_bare_hdrs: set[str] = set()
    ne_idx = 0
    for idx, ln in enumerate(lines):
        if idx in drop_idxs:
            continue
        s = ln.strip()
        if s:
            ne_idx += 1
        is_b, hkey = _is_dedup_line_boundary(s)
        if is_b:
            if not hkey or hkey not in recent_bare_hdrs:
                seen_in_section.clear()
                if hkey:
                    recent_bare_hdrs.add(hkey)
            out_lines.append(ln)
            continue
        if s and not s.startswith("#") and len(s) <= 40 and not re.search(r"\d", s):
            recent_bare_hdrs.add(s.lower())
        nk = _norm_dedup_key(ln)
        if len(nk) >= 12 and _ING_QTY_DUP_RE.search(s):
            next_s = lines[idx + 1].strip() if (idx + 1 < len(lines) and (idx + 1) not in drop_idxs) else ""
            is_cont = bool(
                next_s
                and next_s[0].islower()
                and not re.match(r"^\s*(?:[-*•]\s*)?(?:\d+|[¼½¾⅓⅔⅛⅜⅝⅞])", next_s)
                and not _is_dedup_line_boundary(next_s)[0]
                and len(next_s.split()) <= 6
                and not s.endswith((".", "!", "?"))
            )
            dkey = f"{nk}\n{_norm_dedup_key(next_s)}" if is_cont else nk
            if dkey in seen_in_section and (ne_idx - seen_in_section[dkey]) <= 2:
                continue
            seen_in_section[dkey] = ne_idx
        out_lines.append(ln)
    return "\n".join(out_lines)


_STEP_NON_VERB_UNITS = r"(?:cups?|tbsp|tsp|tablespoons?|teaspoons?|oz|ounces?|lb|lbs|pounds?|g|grams?|kg|ml|l|liters?|litres?|quarts?|pints?|cloves?|sticks?|cans?|packages?|slices?|heads?|bunches?|large|medium|small|whole|fresh|dried|inch|inches|cm|mm|x|by)\b"
_UNPUNCT_STEP_RE = re.compile(
    rf"^([^\S\n]*)(\d{{1,2}})([^\S\n]+)(?!{_STEP_NON_VERB_UNITS})([A-Z][a-z\-]+,?(?:[^\S\n]+\S+){{5,}})",
    re.M,
)
_FOOTNOTE_MARKER_RE = re.compile(r"[^\S\n]*\[\*\d+\]")
_SEE_PAGE_SLASH_RE = re.compile(r"\bsee\s+pages?\s+\d+\s*/\s*\d+", re.I)
_MIDLINE_FUSED_STEP_RE = re.compile(
    r"^([^\S\n]*(?:\d+(?:[.,/]\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞])[^\S\n]*(?:[gG]|[kK][gG]|[mM][lL]|[lL]|[oO][zZ]|[lL][bB][sS]?|[cC]ups?|[tT]bsp\.?|[tT]sp\.?|[tT]ablespoons?|[tT]easpoons?)\b(?:[^\S\n]+[A-Za-z][A-Za-z\-'’,]*){1,6}(?:[^\S\n]*\|)?)[^\S\n]+([1-9]\d?\.[^\S\n]+[A-Z][a-z]{2,}(?:[^\S\n]+\S+){3,})",
    re.M,
)
_MIDLINE_STEP_BAD_PREV_RE = re.compile(
    r"\b(?:gas|mark|other|of|to|for|about|around|or|and|at|in|by|step|part|page|no|serves|makes|yields)\s*$",
    re.I,
)


_NUTRITION_HDR_RE = re.compile(r"^\s*nutrition(?:al)?\s+(?:information|facts|analysis|per\s+serving)\b", re.I)
_NUTRITION_STAT_LINE_RE = re.compile(
    r"(?:\||\bcal(?:ories)?\b).*\b(?:potassium|phosphorus|calcium|vitamin\s+[a-z0-9]+|cholesterol|sodium|carbohydrates?|dietary\s+fiber)\b"
    r"|\b(?:potassium|phosphorus|calcium|vitamin\s+[a-z0-9]+|cholesterol|sodium)\b.*\|"
    r"|\b\d+\s*k?cal\b.*\|.*\b\d+\s*g\s+(?:fat|protein)\b"
    r"|\bcalories\s+\d+\b.*\|"
    r"|\bprotein\s+\d+\s*g\b.*\|.*\bsodium\s+\d+\s*mg\b"
    r"|\bsugars?\s+\d+\s*g\b.*\|\s*(?:total\s+)?fat\s+\d+\s*g\b",
    re.I,
)
_NUTRITION_CONT_RE = re.compile(
    r"\b(?:mg|mcg|re|iu|cal|kcal|potassium|phosphorus|calcium|vitamin|sodium|cholesterol|fiber|carb)\b",
    re.I,
)


def strip_nutrition_footer_lines(text: str) -> str:
    """Strip printed nutrition-facts headers and pipe-delimited mineral/vitamin footer lines."""
    if not text:
        return text
    out: list[str] = []
    skip_cont = 0
    for ln in text.splitlines():
        s = ln.strip()
        if _NUTRITION_HDR_RE.match(s) or _NUTRITION_STAT_LINE_RE.search(s):
            skip_cont = 2
            continue
        if skip_cont > 0 and s and (
            _NUTRITION_SINGLE_ITEM_RE.match(s)
            or (_NUTRITION_CONT_RE.search(s) and ("|" in s or re.match(r"^(?:vitamin|\d+\s*(?:mg|g|cal|re))\b", s, re.I)))
        ):
            skip_cont -= 1
            continue
        skip_cont = 0
        out.append(ln)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def normalize_step_and_footnote_markers(text: str) -> str:
    """Punctuate unpunctuated numbered step lines (`1 To render...` -> `1. To render...`),
    split fused mid-line numbered steps, and strip bracketed footnote markers (`[*2]`) and
    OCR-slashed page refs (`see page 2/4`) before quantity-guard validation."""
    if not text:
        return text
    out = _SEE_PAGE_SLASH_RE.sub("", _FOOTNOTE_MARKER_RE.sub("", text))
    out = _UNPUNCT_STEP_RE.sub(r"\1\2.\3\4", out)
    out = _MIDLINE_FUSED_STEP_RE.sub(
        lambda m: m.group(0) if _MIDLINE_STEP_BAD_PREV_RE.search(m.group(1)) else f"{m.group(1)}\n{m.group(2)}",
        out,
    )
    return strip_nutrition_footer_lines(out)


_BARE_NUM_RE = re.compile(r"^(?:\d+(?:\.\d+)?|\d*\s*[¼½¾⅓⅔⅛⅜⅝⅞]|\d+\s*/\s*\d+)$")
_UNIT_LEAD_RE = re.compile(r"^(?:tablespoons?|teaspoons?|tbsp\.?|tsp\.?|cups?|ounces?|oz\.?|pounds?|lbs?\.?|grams?|sticks?)\b", re.I)
_JOIN_WORD_RE = re.compile(r"^(?:plus|minus|about|scant)$", re.I)
_WT_ONLY_RE = re.compile(
    r"^(?:(?:about\s+)?\d+(?:\.\d+)?\s*grams?\b(?:\s*\([^)]*\))?(?:\s+OR\s+(?:about\s+)?\d+(?:\.\d+)?\s*grams?\b(?:\s*\([^)]*\))?)?)$",
    re.I,
)
_VOL_ONLY_RE = re.compile(
    r"^(?:(?:about\s+|scant\s+)?(?:\d+(?:\.\d+)?|\d*\s*[¼½¾⅓⅔⅛⅜⅝⅞]|\d+\s*/\s*\d+)\s*(?:cups?|tablespoons?|teaspoons?|tbsp\.?|tsp\.?|sticks?|ml|fl\.?\s*oz|oz|ounces?|pounds?|lbs?\.?|pinch(?:es)?|drops?|dash(?:es)?)\b|(?:a\s+)?(?:large\s+|small\s+)?pinch\b|(?:a\s+few\s+)?drops?\b|to\s+taste\b|coarsely\s+chopped\b|finely\s+chopped\b|See\s+[A-Z])",
    re.I,
)
_EGG_SUB_RE = re.compile(r"^\d+(?:\s*\(to\s*\d+(?:\s+egg)?\))?\s+(?:large\s+)?(?:egg\s+)?(?:yolks?|whites?)\b", re.I)
_TABLE_STOP_RE = re.compile(
    r"^(?:##|Special\b|Preheat\b|Plan\s+Ahead\b|Serve\b|Store\b|Method\b|Pointers\b|Additions\b|Have\s+ready\b|Makes\b|Baking\s+Time\b|BATTER:|WHOLE\s+EGG|EGG\s+|Total\s+Batter|\*\s|[•*\-]\s+(?:Bake|Let|Cool|Use|See|If|An)\b)",
    re.I,
)


def _is_table_boundary(s: str) -> bool:
    if not s:
        return True
    if _TABLE_STOP_RE.match(s):
        return True
    if s.endswith(":"):
        return True
    if len(s) >= 8 and s.isupper() and s != "OR":
        return True
    if re.search(r"[°˚]F/[0-9]+[°˚]C\)", s):
        return True
    return False


def _collapse_shredded_table_lines(lines: list[str]) -> list[str]:
    p1: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        cur = lines[i].strip()
        while cur and cur.count("(") > cur.count(")") and len(cur) < 100 and i + 1 < n:
            nxt = lines[i + 1].strip()
            if not nxt or len(nxt) > 75 or nxt.startswith("##"):
                break
            cur = f"{cur} {nxt}"
            i += 1
        p1.append(cur)
        i += 1

    out: list[str] = []
    i, n = 0, len(p1)
    while i < n:
        cur = p1[i]
        if not cur or _is_table_boundary(cur):
            out.append(cur)
            i += 1
            continue
        while i + 1 < n:
            nxt = p1[i + 1]
            if not nxt or _is_table_boundary(nxt):
                break
            join_it = False
            if _BARE_NUM_RE.match(cur) and (_UNIT_LEAD_RE.match(nxt) or nxt.startswith("(to")):
                join_it = True
            elif re.search(r"\b(?:plus|minus|about|scant)\s+(?:\d+(?:\.\d+)?|\d*\s*[¼½¾⅓⅔⅛⅜⅝⅞]|\d+/\d+)$", cur, re.I) and _UNIT_LEAD_RE.match(nxt):
                join_it = True
            elif (_VOL_ONLY_RE.match(cur) or _WT_ONLY_RE.match(cur)) and _JOIN_WORD_RE.match(nxt):
                join_it = True
            elif re.search(r"\b(?:plus|minus|about|scant)$", cur, re.I) and len(nxt) < 55:
                join_it = True
            elif (_VOL_ONLY_RE.match(cur) or _WT_ONLY_RE.match(cur)) and re.match(r"^\([^)]+\)(?:,\s*\w+)?$", nxt) and len(nxt) <= 55:
                join_it = True
            elif _VOL_ONLY_RE.match(cur) and re.match(r"^(?:plus|minus)\s+(?:\d|[¼½¾⅓⅔⅛⅜⅝⅞])", nxt, re.I):
                join_it = True
            elif nxt == "OR" and len(cur) < 65 and not cur.endswith("."):
                join_it = True
            elif cur.endswith(" OR") and len(nxt) < 65:
                join_it = True
            if join_it:
                cur = f"{cur} {nxt}"
                i += 1
            else:
                break
        out.append(cur)
        i += 1
    return out


def reunite_stacked_gram_tables(text: str) -> str:
    """Reunite 3-row vertical `<ingredient>\\n<N grams>\\n<volume>` tables and shredded
    vertical measure fragments into single horizontal lines."""
    if not text:
        return text
    raw_lines = text.splitlines()
    wt_hits = sum(
        1 for ln in raw_lines
        if re.match(r"^(?:about\s+)?\d+(?:\.\d+)?\s*grams?\b(?:\s*\([^)]*\)|\s*\([^)]*|\s+OR)?\s*$", ln.strip(), re.I)
    )
    if wt_hits < 2:
        return text
    lines = _collapse_shredded_table_lines(raw_lines)
    pair_hits = 0
    for idx, ln in enumerate(lines):
        if _WT_ONLY_RE.match(ln):
            nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
            if _VOL_ONLY_RE.match(nxt) or _WT_ONLY_RE.match(nxt):
                pair_hits += 1
    if pair_hits < 2:
        return text

    n = len(lines)
    out: list[str] = []
    i = 0
    while i < n:
        s = lines[i]
        if (
            i + 5 < n
            and _EGG_SUB_RE.match(lines[i])
            and _EGG_SUB_RE.match(lines[i + 1])
            and _WT_ONLY_RE.match(lines[i + 2])
            and _WT_ONLY_RE.match(lines[i + 3])
            and _VOL_ONLY_RE.match(lines[i + 4])
            and _VOL_ONLY_RE.match(lines[i + 5])
        ):
            out.append(f"{lines[i]} — {lines[i+2]} / {lines[i+4]}")
            out.append(f"{lines[i+1]} — {lines[i+3]} / {lines[i+5]}")
            i += 6
            continue
        wt_pos = -1
        if not _is_table_boundary(s) and not _WT_ONLY_RE.match(s) and not _VOL_ONLY_RE.match(s) and len(s) <= 65 and not s.endswith("."):
            for k in range(i + 1, min(n, i + 6)):
                if _WT_ONLY_RE.match(lines[k]):
                    wt_pos = k
                    break
                if _is_table_boundary(lines[k]) or _VOL_ONLY_RE.match(lines[k]) or len(lines[k]) > 65 or lines[k].endswith("."):
                    break
        if wt_pos != -1:
            if not (wt_pos >= i + 2 and _EGG_SUB_RE.match(lines[wt_pos - 2]) and _EGG_SUB_RE.match(lines[wt_pos - 1])):
                food = " ".join(lines[i:wt_pos])
                wt = lines[wt_pos]
                if wt_pos + 1 < n and _VOL_ONLY_RE.match(lines[wt_pos + 1]):
                    out.append(f"{food} — {wt} / {lines[wt_pos + 1]}")
                    i = wt_pos + 2
                    continue
                else:
                    out.append(f"{food} — {wt}")
                    i = wt_pos + 1
                    continue
        in_table_ctx = bool(out and " — " in out[-1])
        if in_table_ctx and not _is_table_boundary(s) and not _WT_ONLY_RE.match(s) and not _VOL_ONLY_RE.match(s) and len(s) <= 55 and not s.endswith("."):
            vol_pos = -1
            for k in range(i + 1, min(n, i + 4)):
                if _VOL_ONLY_RE.match(lines[k]):
                    vol_pos = k
                    break
                if _is_table_boundary(lines[k]) or _WT_ONLY_RE.match(lines[k]) or len(lines[k]) > 55 or lines[k].endswith("."):
                    break
            if vol_pos != -1:
                food = " ".join(lines[i:vol_pos])
                out.append(f"{food} — {lines[vol_pos]}")
                i = vol_pos + 1
                continue
        out.append(s)
        i += 1
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def find_missing_qty_unit_pairs(source_body: str, obj: dict) -> list[str]:
    """Return missing `(qty, unit)` pairs from ingredient-led source lines not present in `obj`."""
    norm_src = normalize_step_and_footnote_markers(
        dedup_ocr_duplicate_lines(reunite_stacked_gram_tables(normalize_broken_pdf_fractions(source_body or "")))
    )
    src_pairs: dict[tuple[str, str], int] = {}
    long_ing_pairs: set[tuple[str, str]] = set()
    for raw_ln in norm_src.splitlines():
        if _EQUIP_SIZE_LINE_RE.search(raw_ln):
            continue
        wc = len(raw_ln.split())
        if wc <= 12 and _ING_LEAD_PAIR_RE.match(raw_ln):
            for pair, cnt in extract_qty_unit_pairs(raw_ln).items():
                src_pairs[pair] = src_pairs.get(pair, 0) + cnt
        elif (
            13 <= wc <= 20
            and re.match(r"^\s*(?:[-*•]\s*)?(?:\d+|[¼½¾⅓⅔⅛⅜⅝⅞])", raw_ln)
            and not re.search(r"[.!?][)\"”’]?\s+[A-Z]", raw_ln)
            and not re.match(r"^\s*\d+\s+[A-Z]['’]", raw_ln)
        ):
            for pair in extract_qty_unit_pairs(raw_ln):
                long_ing_pairs.add(pair)
    if not src_pairs and not long_ing_pairs:
        return []
    out_parts = [str(obj.get("headnote") or ""), str(obj.get("yield_raw") or "")]
    for grp in obj.get("ingredient_groups") or []:
        if isinstance(grp, dict):
            if grp.get("group"):
                out_parts.append(str(grp["group"]))
            out_parts.extend(str(it) for it in (grp.get("items") or []))
    for st in obj.get("method_steps") or []:
        out_parts.append(str(st.get("text") if isinstance(st, dict) else st))
    out_parts.extend(str(e) for e in (obj.get("equipment") or []))
    got_pairs = extract_qty_unit_pairs(normalize_broken_pdf_fractions("\n".join(out_parts)))
    miss = [f"{q}{u}" for (q, u), v in src_pairs.items() if got_pairs.get((q, u), 0) < v]
    for (q, u) in sorted(long_ing_pairs):
        if got_pairs.get((q, u), 0) < 1:
            tok = f"{q}{u}"
            if tok not in miss:
                miss.append(tok)
    return miss
