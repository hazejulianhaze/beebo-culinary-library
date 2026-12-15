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
    apply_stitch_repair,
    apply_title_taxonomy_guardrails,
    clean_ocr_text,
    trim_blank_pages_from_markdown,
    validate_and_normalize_omni,
    verify_cross_card_distinct,
)
from engine.library_db import parse_recipe_markdown, rebuild_library_db, slugify, sweep_second_look
from engine.omni_compiler import (
    OMNI_SCHEMA_VERSION,
    choose_omni_options,
    detect_repeat_yield_split_points,
    normalize_omni_aliases,
    reconcile_omni_dietary_flags,
    reconcile_omni_times,
    reunite_detached_amounts_column,
)
from engine.pdf_guard import convert_epub_to_safe_pdf, extract_pdf_pages_and_audit_ink
from engine.prompts import (
    build_categorize_batch_messages,
    build_omni_card_messages,
    build_second_look_judge_messages,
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
        visually_blank: set[int] = set()
        pages: list[tuple[int, str]] = []

        if ext == ".epub":
            pdf_target = book_dir / f"{stem}.pdf"
            convert_epub_to_safe_pdf(src, pdf_target)
            ink_res = extract_pdf_pages_and_audit_ink(pdf_target, work_dir=work_dir)
            blank_pages = ink_res["blank_text_pages"]
            visually_blank = set(ink_res.get("visually_blank_pages") or [])
            pages = [(p["page"], p["text"]) for p in ink_res["pages"]]
        elif ext == ".pdf":
            pdf_target = book_dir / f"{stem}.pdf"
            if src.resolve() != pdf_target.resolve():
                shutil.copy2(src, pdf_target)
            ink_res = extract_pdf_pages_and_audit_ink(pdf_target, work_dir=work_dir)
            blank_pages = ink_res["blank_text_pages"]
            visually_blank = set(ink_res.get("visually_blank_pages") or [])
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
            span_pages = [p for p in range(sp, ep + 1) if p not in visually_blank] or [sp]
            body_txt = "\n\n".join(page_map.get(p, "") for p in span_pages).strip()
            if not body_txt:
                continue
            body_txt, _ = reunite_detached_amounts_column(body_txt)
            split_parts = detect_repeat_yield_split_points(body_txt)
            if split_parts:
                for s_idx, (sub_t, sub_b) in enumerate(split_parts, 1):
                    assembled.append({
                        "id": f"{idx:03d}_{s_idx}",
                        "title": sub_t or sp_info["title"],
                        "start_page": span_pages[0],
                        "end_page": span_pages[-1],
                        "pages": span_pages,
                        "body": sub_b,
                    })
            else:
                assembled.append({
                    "id": f"{idx:03d}",
                    "title": sp_info["title"],
                    "start_page": span_pages[0],
                    "end_page": span_pages[-1],
                    "pages": span_pages,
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
            if visually_blank:
                md_text, _ = trim_blank_pages_from_markdown(md_text, rec["pages"], visually_blank)
            (rec_dir / fname).write_text(md_text, encoding="utf-8")
            written_cards.append((fname, clean_t, md_text))

        _emit(4, "Pass 4/5 — 14-Key Omni + Quantity Guard", f"Compiling structured JSON for {len(written_cards)} cards...")
        omni_cards: dict[str, Any] = {}
        failed_cards: dict[str, str] = {}
        if use_llm and active_model:
            bucketed_cards = sorted(written_cards, key=lambda item: (choose_omni_options(item[2])[0], item[0]))
            for fname, title, md_text in bucketed_cards:
                _ctx, to_s = choose_omni_options(md_text)
                sys_p, usr_p = build_omni_card_messages(md_text)
                cand = normalize_omni_aliases(chat_json(sys_p, usr_p, model=active_model, keep_alive="15m", timeout=float(to_s)))
                ok, norm_o, reason = validate_and_normalize_omni(
                    cand,
                    source_markdown=md_text,
                    fallback_title=title,
                )
                if ok and norm_o:
                    norm_o = reconcile_omni_dietary_flags(reconcile_omni_times(norm_o, md_text))
                    omni_cards[fname] = {
                        "body_sha": hashlib.sha256(md_text.encode("utf-8")).hexdigest(),
                        "schema_version": OMNI_SCHEMA_VERSION,
                        "omni": norm_o,
                    }
                else:
                    failed_cards[fname] = reason

        (work_dir / "omni_cards.json").write_text(
            json.dumps(
                {
                    "book": stem,
                    "model": active_model or "heuristic",
                    "schema_version": OMNI_SCHEMA_VERSION,
                    "failed_cards": failed_cards,
                    "cards": omni_cards,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (work_dir / "page_ledger.json").write_text(
            json.dumps({
                "book": stem,
                "book_title": btitle,
                "page_count": len(pages),
                "blank_text_pages": blank_pages,
                "visually_blank_pages": sorted(visually_blank),
                "recipes_emitted": len(written_cards),
                "omni_compiled": len(omni_cards),
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        _emit(5, "Pass 5/5 — Second Look Auto-Polish & Library Sync", "Applying verified Second Look repairs, syncing FTS5, and unloading VRAM...")
        sl_doc = sweep_second_look(vault_dir)
        auto_repairs = 0
        book_flags = (sl_doc.get("books", {}).get(stem, {}).get("flags") or [])
        for f in book_flags:
            sr = f.get("synthesized_repair")
            md_p = rec_dir / str(f.get("file") or "")
            if isinstance(sr, dict) and md_p.is_file():
                orig_t = md_p.read_text(encoding="utf-8")
                fixed_t = apply_stitch_repair(orig_t, sr)
                if fixed_t != orig_t:
                    md_p.write_text(fixed_t, encoding="utf-8")
                    auto_repairs += 1

        if auto_repairs:
            sl_doc = sweep_second_look(vault_dir)
            book_flags = (sl_doc.get("books", {}).get(stem, {}).get("flags") or [])

        # When running with Ollama enabled, judge any remaining open flags on this newly ingested book and auto-retire confirmed false positives
        if use_llm and active_model and book_flags:
            dirty_sl = False
            for f in book_flags:
                if f.get("dismissed"):
                    continue
                md_p = rec_dir / str(f.get("file") or "")
                if not md_p.is_file():
                    continue
                sys_p, usr_p = build_second_look_judge_messages(
                    md_p.read_text(encoding="utf-8"),
                    f.get("checks") or [],
                    f.get("ocr_excerpt") or "",
                )
                jres = chat_json(sys_p, usr_p, model=active_model) or {}
                verdict = str(jres.get("verdict") or "needs_fixing").lower()
                if verdict not in ("fine", "needs_fixing"):
                    verdict = "needs_fixing"
                reason_str = str(jres.get("reason") or "")
                if verdict == "fine":
                    dup_notes = [
                        str(c.get("note") or "")
                        for c in (f.get("checks") or [])
                        if c.get("code") == "duplicate-body"
                    ]
                    if dup_notes:
                        m_part = re.search(r"with\s+([^\s]+\.md)\s+nearby", dup_notes[0])
                        partner_p = (rec_dir / m_part.group(1)) if m_part else None
                        if partner_p is not None and partner_p.is_file():
                            host_c = parse_recipe_markdown(md_p, stem)
                            partner_c = parse_recipe_markdown(partner_p, stem)
                            is_distinct, pair_reason = verify_cross_card_distinct(
                                host_c, partner_c, chat_fn=chat_json, model=active_model
                            )
                            if is_distinct:
                                reason_str = f"{reason_str} ({pair_reason})".strip()
                            else:
                                verdict = "needs_fixing"
                                reason_str = "Cross-card duplicate check could not prove distinct recipes."
                        else:
                            verdict = "needs_fixing"
                            reason_str = "Cross-card duplicate check could not prove distinct recipes."
                f["judge_verdict"] = verdict
                f["judge_reason"] = reason_str
                if verdict == "fine":
                    f["dismissed"] = True
                    f["resolved_via"] = "chef_gemma_fine"
                dirty_sl = True
            if dirty_sl:
                (vault_dir / "proofread.json").write_text(
                    json.dumps(sl_doc, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

        sync_stats = rebuild_library_db(vault_dir, db_path)
        return {
            "book_stem": stem,
            "book_title": btitle,
            "pages_read": len(pages),
            "cards_emitted": len(written_cards),
            "omni_compiled": len(omni_cards),
            "auto_repairs_applied": auto_repairs,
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
        progress_cb=lambda s, p, d: print(f"[{s}/5] {p} — {d}", flush=True),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
