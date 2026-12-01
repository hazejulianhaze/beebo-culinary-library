"""SQLite FTS5 index, Dish Family cluster graph, `< 1 ms` CPU Share Card drafter,
optional demo loader/remover, and Second Look sidecar manager."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .guardrails import (
    apply_stitch_repair,
    apply_title_taxonomy_guardrails,
    propose_span_stitch,
    validate_and_normalize_omni,
)
from .prompts import COOKING_STYLES, DISH_TYPES, MAIN_INGREDIENTS

STOP_CLUSTER_WORDS = {
    "a", "an", "and", "the", "with", "in", "on", "of", "for", "to", "my",
    "old", "fashioned", "classic", "best", "easy", "quick", "simple", "style",
    "homemade", "recipe", "new", "england", "boston", "french",
}


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:64] or "recipe"


def canonical_cluster_name(title: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if w not in STOP_CLUSTER_WORDS]
    if not words:
        words = re.findall(r"[a-z0-9]+", (title or "").lower())
    core = " ".join(words[:3]) if words else "misc dish"
    return core.title()


def parse_recipe_markdown(md_path: Path, book_stem: str) -> dict[str, Any]:
    raw = md_path.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    title = md_path.stem
    page = 1
    pages: list[int] = []
    tags: list[str] = []

    for ln in lines:
        s = ln.strip()
        if s.startswith("# ") and title == md_path.stem:
            title = s[2:].strip()
        m_pg = re.search(r"(?:Pages?|Source\s+Pages?)\s*:\s*([\d,\s\-]+)", s, re.I)
        if m_pg:
            nums = [int(x) for x in re.findall(r"\d+", m_pg.group(1))]
            if nums:
                pages = sorted(set(nums))
                page = pages[0]
        if re.match(r"^(?:#[a-z0-9_-]+\s*)+$", s, re.I):
            tags.extend(t.lower() for t in re.findall(r"#([a-z0-9_-]+)", s, re.I))

    if not pages:
        m_num = re.match(r"^(\d{1,4})-", md_path.name)
        if m_num:
            page = int(m_num.group(1))
            pages = [page]

    return {
        "book_stem": book_stem,
        "filename": md_path.name,
        "file_path": str(md_path),
        "title": title,
        "page": page,
        "pages": pages or [1],
        "tags": list(dict.fromkeys(tags)),
        "content": raw,
        "md5": hashlib.md5(raw.encode("utf-8")).hexdigest(),
    }


def load_sample_book(vault_dir: Path, sample_dir: Path) -> int:
    """Explicitly copy the optional public-domain 1896 demo book on user request."""
    vault_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    if sample_dir.is_dir():
        for src_book in sorted(sample_dir.iterdir()):
            if src_book.is_dir() and not src_book.name.startswith("."):
                dst_book = vault_dir / src_book.name
                if dst_book.exists():
                    shutil.rmtree(dst_book)
                shutil.copytree(src_book, dst_book)
                copied += 1
    return copied


def delete_book_from_vault(vault_dir: Path, book_stem: str) -> bool:
    """Delete a book directory from `vault_dir` cleanly."""
    if not book_stem or "/" in book_stem or ".." in book_stem or book_stem.startswith((".", "_")):
        return False
    target = (vault_dir / book_stem).resolve()
    if target.parent != vault_dir.resolve() or not target.is_dir():
        return False
    shutil.rmtree(target)
    return True


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS books (
            stem TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            recipe_count INTEGER NOT NULL DEFAULT 0,
            omni_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS recipes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_key TEXT UNIQUE NOT NULL,
            book_stem TEXT NOT NULL,
            book_title TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_path TEXT NOT NULL,
            title TEXT NOT NULL,
            page INTEGER NOT NULL DEFAULT 1,
            pages_json TEXT NOT NULL DEFAULT '[1]',
            cluster_name TEXT NOT NULL DEFAULT '',
            dish_types_json TEXT NOT NULL DEFAULT '[]',
            main_ingredients_json TEXT NOT NULL DEFAULT '[]',
            cooking_styles_json TEXT NOT NULL DEFAULT '[]',
            dietary_flags_json TEXT NOT NULL DEFAULT '[]',
            tags_csv TEXT NOT NULL DEFAULT '',
            prep_time_min INTEGER,
            cook_time_min INTEGER,
            passive_time_min INTEGER,
            total_time_min INTEGER,
            servings INTEGER,
            yield_text TEXT NOT NULL DEFAULT '',
            headnote TEXT NOT NULL DEFAULT '',
            equipment_json TEXT NOT NULL DEFAULT '[]',
            structured_json TEXT,
            content TEXT NOT NULL,
            is_favorite INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS favorites (
            card_key TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS recipes_fts USING fts5(
            card_key UNINDEXED,
            title,
            book_title,
            tags_csv,
            headnote,
            content
        );
        """
    )


def _human_book_title(book_dir: Path) -> str:
    ledger = book_dir / "_work" / "page_ledger.json"
    if ledger.is_file():
        try:
            doc = json.loads(ledger.read_text(encoding="utf-8"))
            if doc.get("book_title"):
                return str(doc["book_title"])
        except Exception:
            pass
    return book_dir.name.replace("-", " ").title()


def rebuild_library_db(vault_dir: Path, db_path: Path) -> dict[str, Any]:
    """Index every `<book>/recipes/*.md` + `_work/omni_cards.json` into SQLite + FTS5."""
    vault_dir.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        init_schema(conn)
        favs = {r["card_key"] for r in conn.execute("SELECT card_key FROM favorites").fetchall()}
        conn.execute("DELETE FROM recipes")
        conn.execute("DELETE FROM books")
        conn.execute("DELETE FROM recipes_fts")

        book_dirs = sorted(
            [d for d in vault_dir.iterdir() if d.is_dir() and not d.name.startswith(("_", ".")) and (d / "recipes").is_dir()],
            key=lambda p: p.name.lower(),
        )
        total_recipes = 0
        total_omni = 0
        clusters: set[str] = set()

        for bdir in book_dirs:
            stem = bdir.name
            btitle = _human_book_title(bdir)
            omni_map: dict[str, dict] = {}
            omni_path = bdir / "_work" / "omni_cards.json"
            if omni_path.is_file():
                try:
                    raw_o = json.loads(omni_path.read_text(encoding="utf-8"))
                    cards_d = raw_o.get("cards") if isinstance(raw_o, dict) and isinstance(raw_o.get("cards"), dict) else raw_o
                    if isinstance(cards_d, dict):
                        for fn, entry in cards_d.items():
                            payload = entry.get("omni") if isinstance(entry, dict) and isinstance(entry.get("omni"), dict) else entry
                            if isinstance(payload, dict):
                                omni_map[str(fn)] = payload
                except Exception:
                    pass

            md_files = sorted((bdir / "recipes").glob("*.md"))
            b_count = 0
            b_omni = 0

            for md in md_files:
                parsed = parse_recipe_markdown(md, stem)
                card_key = f"{stem}/{md.name}"
                guarded = apply_title_taxonomy_guardrails(
                    {
                        "dish_type": [t for t in parsed["tags"] if t in DISH_TYPES],
                        "main_ingredients": [t for t in parsed["tags"] if t in MAIN_INGREDIENTS],
                        "cooking_style": [t for t in parsed["tags"] if t in COOKING_STYLES],
                    },
                    parsed["title"],
                )
                dish_types = guarded["dish_type"]
                main_ings = guarded["main_ingredients"]
                cook_styles = guarded["cooking_style"]

                omni_raw = omni_map.get(md.name)
                omni_valid = None
                if omni_raw:
                    ok, norm_o, _ = validate_and_normalize_omni(
                        omni_raw,
                        source_markdown=parsed["content"],
                        fallback_title=parsed["title"],
                    )
                    if ok and norm_o:
                        omni_valid = norm_o

                if omni_valid:
                    b_omni += 1
                    total_omni += 1
                    prep_m = omni_valid["prep_minutes"]
                    cook_m = omni_valid["cook_minutes"]
                    passive_m = omni_valid["passive_minutes"]
                    total_m = (
                        (prep_m or 0) + (cook_m or 0) + (passive_m or 0)
                        if any(x is not None for x in (prep_m, cook_m, passive_m))
                        else None
                    )
                    servings = omni_valid["servings_min"]
                    yield_text = omni_valid["yield_raw"] or ""
                    headnote = omni_valid["headnote"] or omni_valid["shelf_summary"] or ""
                    equipment = omni_valid["equipment"]
                    dietary_flags = [
                        k.replace("_", "-")
                        for k, on in (omni_valid["dietary_flags"] or {}).items()
                        if on
                    ]
                    structured_str = json.dumps(omni_valid, ensure_ascii=False)
                else:
                    prep_m = cook_m = passive_m = total_m = servings = None
                    yield_text = ""
                    headnote = ""
                    equipment = []
                    dietary_flags = [
                        t for t in parsed["tags"]
                        if t in ("dairy-free", "gluten-free", "nut-free", "spicy", "vegan", "vegetarian")
                    ]
                    structured_str = None

                all_tags = list(dict.fromkeys([
                    *dish_types, *main_ings, *cook_styles, *dietary_flags,
                ]))
                tags_csv = ", ".join(t for t in all_tags if t)
                cname = canonical_cluster_name(parsed["title"])
                clusters.add(cname)

                conn.execute(
                    """
                    INSERT INTO recipes (
                        card_key, book_stem, book_title, filename, file_path, title,
                        page, pages_json, cluster_name, dish_types_json, main_ingredients_json,
                        cooking_styles_json, dietary_flags_json, tags_csv,
                        prep_time_min, cook_time_min, passive_time_min, total_time_min,
                        servings, yield_text, headnote, equipment_json, structured_json,
                        content, is_favorite
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        card_key, stem, btitle, md.name, str(md), parsed["title"],
                        parsed["page"], json.dumps(parsed["pages"]), cname,
                        json.dumps(dish_types), json.dumps(main_ings),
                        json.dumps(cook_styles), json.dumps(dietary_flags), tags_csv,
                        prep_m, cook_m, passive_m, total_m,
                        servings, yield_text, headnote, json.dumps(equipment),
                        structured_str, parsed["content"], 1 if card_key in favs else 0,
                    ),
                )
                conn.execute(
                    "INSERT INTO recipes_fts (card_key, title, book_title, tags_csv, headnote, content) VALUES (?, ?, ?, ?, ?, ?)",
                    (card_key, parsed["title"], btitle, tags_csv, headnote, parsed["content"]),
                )
                b_count += 1
                total_recipes += 1

            conn.execute(
                "INSERT INTO books (stem, title, recipe_count, omni_count) VALUES (?, ?, ?, ?)",
                (stem, btitle, b_count, b_omni),
            )

        conn.commit()
        return {
            "books": len(book_dirs),
            "recipes": total_recipes,
            "omni_cards": total_omni,
            "clusters": len(clusters),
        }
    finally:
        conn.close()


def draft_share_card_fast(row: dict[str, Any]) -> dict[str, Any]:
    """Draft a complete Share Card on CPU in `< 1 ms` (0 MB VRAM)."""
    sjson = row.get("structured_json")
    if sjson:
        try:
            omni = json.loads(sjson) if isinstance(sjson, str) else sjson
            ok, norm_o, _ = validate_and_normalize_omni(
                omni,
                source_markdown=row.get("content") or "",
                fallback_title=row.get("title") or "",
            )
            if ok and norm_o:
                return {
                    "title": norm_o["canonical_title"],
                    "headnote": norm_o["headnote"] or norm_o["shelf_summary"],
                    "yield_text": norm_o["yield_raw"] or "",
                    "servings": norm_o["servings_min"],
                    "prep_time_min": norm_o["prep_minutes"],
                    "cook_time_min": norm_o["cook_minutes"],
                    "passive_time_min": norm_o["passive_minutes"],
                    "equipment": norm_o["equipment"],
                    "ingredient_groups": [
                        {"heading": g.get("group") or "", "items": g.get("items") or []}
                        for g in norm_o["ingredient_groups"]
                    ],
                    "steps": [s["text"] for s in norm_o["method_steps"]],
                    "drafted_by": "omni_fast_cpu",
                }
        except Exception:
            pass

    lines = (row.get("content") or "").splitlines()
    ing: list[str] = []
    steps: list[str] = []
    headnote_parts: list[str] = []
    section = "head"
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("# ") or re.match(r"^(?:Pages?|Source):", s, re.I) or re.match(r"^(?:#[a-z0-9_-]+\s*)+$", s, re.I):
            continue
        if re.match(r"^##+\s*ingredients?\b", s, re.I):
            section = "ing"
            continue
        if re.match(r"^##+\s*(?:method|directions?|instructions?|steps?|preparation)\b", s, re.I):
            section = "steps"
            continue
        if section == "ing":
            ing.append(re.sub(r"^[-*•]\s*", "", s))
        elif section == "steps":
            steps.append(re.sub(r"^\d+[.)]\s*", "", s))
        else:
            headnote_parts.append(s)

    return {
        "title": row.get("title") or "Untitled Recipe",
        "headnote": " ".join(headnote_parts)[:360],
        "yield_text": row.get("yield_text") or "",
        "servings": row.get("servings"),
        "prep_time_min": row.get("prep_time_min"),
        "cook_time_min": row.get("cook_time_min"),
        "passive_time_min": row.get("passive_time_min"),
        "equipment": json.loads(row.get("equipment_json") or "[]"),
        "ingredient_groups": [{"heading": "", "items": ing}],
        "steps": steps,
        "drafted_by": "markdown_fallback_cpu",
    }


def sweep_second_look(vault_dir: Path) -> dict[str, Any]:
    vault_dir.mkdir(parents=True, exist_ok=True)
    sidecar_path = vault_dir / "proofread.json"
    prev_map: dict[str, dict] = {}
    if sidecar_path.is_file():
        try:
            prev_doc = json.loads(sidecar_path.read_text(encoding="utf-8"))
            for stem, b in (prev_doc.get("books") or {}).items():
                for f in (b.get("flags") or []):
                    prev_map[f"{stem}/{f.get('file')}"] = f
        except Exception:
            pass

    books_out: dict[str, Any] = {}
    for bdir in sorted(vault_dir.iterdir(), key=lambda p: p.name.lower()):
        if not bdir.is_dir() or bdir.name.startswith(("_", ".")) or not (bdir / "recipes").is_dir():
            continue
        stem = bdir.name
        ocr_dir = bdir / "_work" / "ocr"
        flags: list[dict[str, Any]] = []

        for md in sorted((bdir / "recipes").glob("*.md")):
            parsed = parse_recipe_markdown(md, stem)
            checks: list[dict[str, str]] = []
            raw = parsed["content"]
            ocr_pages = []
            for p in parsed["pages"]:
                op = ocr_dir / f"page_{p:03d}.txt"
                if op.is_file():
                    ocr_pages.append(op.read_text(encoding="utf-8", errors="replace"))

            if not re.search(r"^##+\s*ingredients?\b", raw, re.I | re.M):
                checks.append({"code": "missing-ingredients-heading", "note": "Card has no `## Ingredients` section."})
            if len(raw.split()) < 35:
                checks.append({"code": "short-card-body", "note": "Card body is unusually brief (< 35 words) — check for truncated scan."})
            if re.search(r"\b[1-7]\s+/\s+[2348]\b", raw):
                checks.append({"code": "split-ocr-fraction", "note": "Contains spaced fraction from OCR scan."})

            stitch = propose_span_stitch(raw, ocr_pages) if ocr_pages else None
            if stitch:
                checks.append({"code": "dropped-ingredient-line", "note": stitch["summary"]})

            if checks:
                key = f"{stem}/{md.name}"
                prev = prev_map.get(key) or {}
                same_md5 = prev.get("md5") == parsed["md5"]
                entry = {
                    "card_key": key,
                    "book_stem": stem,
                    "file": md.name,
                    "title": parsed["title"],
                    "pages": parsed["pages"],
                    "md5": parsed["md5"],
                    "checks": checks,
                    "dismissed": bool(prev.get("dismissed")) if same_md5 else False,
                    "judge_verdict": prev.get("judge_verdict") if same_md5 else ("needs_fixing" if stitch else "unjudged"),
                    "judge_reason": prev.get("judge_reason") if same_md5 else "",
                    "synthesized_repair": stitch,
                    "ocr_excerpt": "\n\n".join(ocr_pages)[:2400],
                }
                flags.append(entry)
        books_out[stem] = {"flags": flags}

    doc = {
        "version": 2,
        "swept_at": datetime.now(timezone.utc).isoformat(),
        "books": books_out,
    }
    tmp = sidecar_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(sidecar_path)
    return doc


def apply_second_look_repair(vault_dir: Path, card_key: str) -> bool:
    sidecar_path = vault_dir / "proofread.json"
    if not sidecar_path.is_file():
        return False
    doc = json.loads(sidecar_path.read_text(encoding="utf-8"))
    stem, filename = card_key.split("/", 1)
    md_path = vault_dir / stem / "recipes" / filename
    if not md_path.is_file():
        return False
    for f in (doc.get("books", {}).get(stem, {}).get("flags") or []):
        if f.get("file") == filename and f.get("synthesized_repair"):
            repaired = apply_stitch_repair(md_path.read_text(encoding="utf-8"), f["synthesized_repair"])
            md_path.write_text(repaired, encoding="utf-8")
            sweep_second_look(vault_dir)
            return True
    return False
