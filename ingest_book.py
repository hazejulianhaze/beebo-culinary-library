#!/usr/bin/env python3
"""Standalone 5-Pass Cookbook Ingest Pipeline for Beebo: Culinary Library."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any, Callable

from engine.chef_client import chat_json, detect_best_model, unload_model
from engine.guardrails import (
    apply_title_taxonomy_guardrails,
    clean_ocr_text,
    validate_and_normalize_omni,
)
from engine.library_db import rebuild_library_db, slugify, sweep_second_look
from engine.pdf_guard import convert_epub_to_safe_pdf, extract_pdf_pages_and_audit_ink
from engine.prompts import (
    build_categorize_batch_messages,
    build_omni_card_messages,
    build_segment_window_messages,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_VAULT = BASE_DIR / "data" / "vault"
DEFAULT_DB = BASE_DIR / "data" / "library.db"


def _heuristic_segment_pages(pages: list[tuple[int, str]]) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    for pg, txt in pages:
        lines = [ln.strip() for ln in (txt or "").splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        first = re.sub(r"^#+\s*", "", lines[0]).strip()
        has_ing_cue = any(re.search(r"\b(cup|tsp|tbsp|tablespoon|teaspoon|oz|lb|gram|g|ml|pinch|ingredients)\b", ln, re.I) for ln in lines)
        if has_ing_cue and 3 <= len(first) <= 85 and not re.search(r"\b(contents|index|introduction|copyright)\b", first, re.I):
            spans.append({"title": first.title() if first.isupper() else first, "start_page": pg, "end_page": pg})
        elif spans and spans[-1]["end_page"] == pg - 1:
            spans[-1]["end_page"] = pg
    return spans


def _format_markdown_card(title: str, raw_text: str, start_pg: int, end_pg: int, tags: list[str]) -> str:
    lines = [ln.strip() for ln in clean_ocr_text(raw_text).splitlines() if ln.strip()]
    if lines and lines[0].lower().lstrip("# ").strip() == title.lower().strip():
        lines = lines[1:]

    has_sections = any(ln.startswith("## ") for ln in lines)
    if has_sections:
        body = "\n".join(lines)
    else:
        ing: list[str] = []
        steps: list[str] = []
        head: list[str] = []
        in_steps = False
        for ln in lines:
            if re.match(r"^(?:ingredients?|for\s+the\s+.+:)\s*$", ln, re.I):
                continue
            if re.match(r"^(?:method|directions?|instructions?|preparation)\s*:?\s*$", ln, re.I):
                in_steps = True
                continue
            is_ing = bool(re.match(
                r"^(?:[-*•]\s*)?(?:\d+(?:\s+\d+/\d+|/\d+|\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞]|a\s+pinch|pinch\s+of|salt\b)",
                ln,
                re.I,
            )) and len(ln) < 100 and not ln.endswith(".")
            if is_ing and not in_steps:
                ing.append(ln if ln.startswith(("-", "*")) else f"- {ln}")
            elif ing or in_steps:
                in_steps = True
                steps.append(ln)
            else:
                head.append(ln)

        parts: list[str] = []
        if head:
            parts.append("\n".join(head))
        if ing:
            parts.append("## Ingredients\n\n" + "\n".join(ing))
        if steps:
            numbered = [f"{i}. {re.sub(r'^\\d+[.)]\\s*', '', s)}" for i, s in enumerate(steps, 1)]
            parts.append("## Method\n\n" + "\n".join(numbered))
        body = "\n".join(parts) if parts else "\n".join(lines)

    pg_label = f"{start_pg}" if start_pg == end_pg else f"{start_pg}-{end_pg}"
    tag_line = " ".join(f"#{t}" for t in tags if t)
    out = f"# {title}\n\nPages: {pg_label}\n\n{body.strip()}\n"
    if tag_line:
        out += f"\n{tag_line}\n"
    return out


def ingest_book(
    source_path: Path,
    *,
    book_title: str | None = None,
    vault_dir: Path = DEFAULT_VAULT,
    db_path: Path = DEFAULT_DB,
    model: str | None = None,
    use_llm: bool = True,
    progress_cb: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    def _emit(step: int, phase: str, detail: str) -> None:
        if progress_cb:
            progress_cb(step, phase, detail)

    src = Path(source_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source file not found: {src}")

    stem = slugify(book_title or src.stem)
    btitle = (book_title or src.stem.replace("-", " ").replace("_", " ").title()).strip()
    book_dir = vault_dir / stem
    work_dir = book_dir / "_work"
    ocr_dir = work_dir / "ocr"
    rec_dir = book_dir / "recipes"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    rec_dir.mkdir(parents=True, exist_ok=True)

    active_model = detect_best_model(model) if use_llm else ""

    try:
        _emit(1, "Pass 1/5 — Pre-Flight & OCR", f"Reading {src.name} and checking visual ink...")
        ext = src.suffix.lower()
        blank_pages: list[int] = []
        pages: list[tuple[int, str]] = []

        if ext == ".epub":
            pdf_target = book_dir / f"{stem}.pdf"
            convert_epub_to_safe_pdf(src, pdf_target)
            ink_res = extract_pdf_pages_and_audit_ink(pdf_target)
            blank_pages = ink_res["blank_text_pages"]
            pages = [(p["page"], p["text"]) for p in ink_res["pages"]]
        elif ext == ".pdf":
            pdf_target = book_dir / f"{stem}.pdf"
            if src.resolve() != pdf_target.resolve():
                shutil.copy2(src, pdf_target)
            ink_res = extract_pdf_pages_and_audit_ink(pdf_target)
            blank_pages = ink_res["blank_text_pages"]
            pages = [(p["page"], p["text"]) for p in ink_res["pages"]]
        else:
            raw_txt = clean_ocr_text(src.read_text(encoding="utf-8", errors="replace"))
            raw_chunks = re.split(r"\n(?=#\s+|\f|===\s*PAGE\b)", raw_txt)
            pages = [(idx, chunk.strip()) for idx, chunk in enumerate(raw_chunks, 1) if chunk.strip()]

        for pg, txt in pages:
            (ocr_dir / f"page_{pg:03d}.txt").write_text(txt + "\n", encoding="utf-8")

        _emit(2, "Pass 2/5 — Windowed Segmentation", f"Mapping recipe boundaries across {len(pages)} pages...")
        spans: list[dict[str, Any]] = []
        if use_llm and active_model and pages:
            win_size, stride = 6, 5
            seen_starts: set[tuple[int, str]] = set()
            for idx in range(0, len(pages), stride):
                window = pages[idx : idx + win_size]
                sys_p, usr_p = build_segment_window_messages(btitle, window)
                res = chat_json(sys_p, usr_p, model=active_model)
                for r in (res or {}).get("recipes") or []:
                    try:
                        t = str(r.get("canonical_title") or r.get("title") or "").strip()
                        sp = int(r.get("start_page") or window[0][0])
                        ep = max(sp, int(r.get("end_page") or sp))
                        key = (sp, t.lower())
                        if t and key not in seen_starts:
                            seen_starts.add(key)
                            spans.append({"title": t, "start_page": sp, "end_page": ep})
                    except Exception:
                        continue
        if not spans:
            spans = _heuristic_segment_pages(pages)

        _emit(3, "Pass 3/5 — 57-Tag Categorizer", f"Assembling and tagging {len(spans)} recipe cards...")
        page_map = dict(pages)
        assembled: list[dict[str, Any]] = []
        for idx, sp_info in enumerate(spans, 1):
            sp, ep = sp_info["start_page"], sp_info["end_page"]
            body_txt = "\n\n".join(page_map.get(p, "") for p in range(sp, ep + 1)).strip()
            if not body_txt:
                continue
            assembled.append({
                "id": f"{idx:03d}",
                "title": sp_info["title"],
                "start_page": sp,
                "end_page": ep,
                "body": body_txt,
            })

        tag_lookup: dict[str, dict[str, Any]] = {}
        if use_llm and active_model and assembled:
            for i in range(0, len(assembled), 10):
                batch = assembled[i : i + 10]
                sys_p, usr_p = build_categorize_batch_messages(batch)
                res = chat_json(sys_p, usr_p, model=active_model)
                for item in (res or {}).get("results") or (res or {}).get("items") or []:
                    if isinstance(item, dict) and item.get("id"):
                        tag_lookup[str(item["id"])] = item

        written_cards: list[tuple[str, str, str]] = []
        for rec in assembled:
            raw_cat = tag_lookup.get(rec["id"]) or {}
            clean_t = str(raw_cat.get("clean_title") or rec["title"]).strip() or rec["title"]
            guarded = apply_title_taxonomy_guardrails(raw_cat, clean_t)
            flat_tags = list(dict.fromkeys([
                *guarded["dish_type"],
                *guarded["main_ingredients"],
                *guarded["cooking_style"],
            ]))
            fname = f"{rec['start_page']:03d}-{slugify(clean_t)}.md"
            md_text = _format_markdown_card(clean_t, rec["body"], rec["start_page"], rec["end_page"], flat_tags)
            (rec_dir / fname).write_text(md_text, encoding="utf-8")
            written_cards.append((fname, clean_t, md_text))

        _emit(4, "Pass 4/5 — 14-Key Omni + Quantity Guard", f"Compiling structured JSON for {len(written_cards)} cards...")
        omni_cards: dict[str, Any] = {}
        if use_llm and active_model:
            for fname, title, md_text in written_cards:
                sys_p, usr_p = build_omni_card_messages(md_text)
                cand = chat_json(sys_p, usr_p, model=active_model)
                ok, norm_o, _ = validate_and_normalize_omni(
                    cand,
                    source_markdown=md_text,
                    fallback_title=title,
                )
                if ok and norm_o:
                    omni_cards[fname] = {
                        "body_sha": hashlib.sha256(md_text.encode("utf-8")).hexdigest(),
                        "omni": norm_o,
                    }

        (work_dir / "omni_cards.json").write_text(
            json.dumps({"book": stem, "model": active_model or "heuristic", "cards": omni_cards}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        (work_dir / "page_ledger.json").write_text(
            json.dumps({
                "book": stem,
                "book_title": btitle,
                "page_count": len(pages),
                "blank_text_pages": blank_pages,
                "recipes_emitted": len(written_cards),
                "omni_compiled": len(omni_cards),
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        _emit(5, "Pass 5/5 — Audit & Library Sync", "Running Second Look sweep, syncing FTS5 & dish clusters, and unloading VRAM...")
        sweep_second_look(vault_dir)
        sync_stats = rebuild_library_db(vault_dir, db_path)
        return {
            "book_stem": stem,
            "book_title": btitle,
            "pages_read": len(pages),
            "cards_emitted": len(written_cards),
            "omni_compiled": len(omni_cards),
            "blank_text_pages": blank_pages,
            "model_used": active_model or "offline-heuristic",
            "library_totals": sync_stats,
        }
    finally:
        if use_llm and active_model:
            unload_model(active_model)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ingest a PDF, EPUB, or Markdown cookbook into Beebo: Culinary Library.")
    ap.add_argument("source", type=Path, help="Path to .pdf, .epub, or .md/.txt file")
    ap.add_argument("--title", default=None, help="Optional display title override")
    ap.add_argument("--model", default=None, help="Ollama model (default: auto-detect chef-gemma or 8GB fallback)")
    ap.add_argument("--offline", action="store_true", help="Use deterministic heuristic parser without Ollama")
    args = ap.parse_args(argv)

    res = ingest_book(
        args.source,
        book_title=args.title,
        model=args.model,
        use_llm=not args.offline,
        progress_cb=lambda _step, phase, msg: print(f"[{phase}] {msg}", flush=True),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
