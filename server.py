#!/usr/bin/env python3
"""Beebo: Culinary Library — Zero-Dependency Local Server (`http://localhost:8770`).

Starts completely empty on a fresh install (never forces sample cards onto your shelf);
includes an optional 1-click public-domain demo loader and 1-click book removal.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from engine.chef_client import chat_json, detect_best_model, list_ollama_models, unload_model
from engine.library_db import (
    apply_second_look_repair,
    delete_book_from_vault,
    draft_share_card_fast,
    init_schema,
    load_hidden_cards,
    load_sample_book,
    rebuild_library_db,
    set_card_aside,
    slugify,
    sweep_second_look,
)
from engine.pdf_guard import has_pymupdf, pdf_page_count, render_pdf_page_png
from engine.prompts import build_second_look_judge_messages
from ingest_book import ingest_book

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SAMPLE_DIR = BASE_DIR / "sample_vault"
DATA_DIR = Path(os.environ.get("BEEBO_LIBRARY_DATA", str(BASE_DIR / "data")))
VAULT_DIR = DATA_DIR / "vault"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "library.db"
PORT = int(os.environ.get("BEEBO_LIBRARY_PORT", "8770"))
MAX_UPLOAD_BYTES = 250 * 1024 * 1024

INGEST_LOCK = threading.Lock()
INGEST_STATE: dict[str, Any] = {
    "running": False,
    "step": 0,
    "phase": "Idle",
    "detail": "Ready — drop a PDF, EPUB, or Markdown cookbook onto the Press.",
    "last_result": None,
    "error": None,
}


def bootstrap_storage() -> None:
    """Ensure empty `data/vault` + initialized SQLite schema (zero forced dummy cards)."""
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    if not DB_PATH.is_file():
        rebuild_library_db(VAULT_DIR, DB_PATH)
    if not (VAULT_DIR / "proofread.json").is_file():
        sweep_second_look(VAULT_DIR)


def _connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    return conn


def query_bootstrap() -> dict[str, Any]:
    conn = _connect_db()
    try:
        books = [dict(r) for r in conn.execute("SELECT stem, title, recipe_count, omni_count FROM books ORDER BY title").fetchall()]
        rows = conn.execute(
            "SELECT dish_types_json, main_ingredients_json, cooking_styles_json, dietary_flags_json, cluster_name, is_favorite FROM recipes"
        ).fetchall()
        facets: dict[str, dict[str, int]] = {
            "dish_type": {},
            "main_ingredients": {},
            "cooking_style": {},
            "dietary_flags": {},
        }
        clusters: dict[str, int] = {}
        fav_count = 0
        for r in rows:
            if r["is_favorite"]:
                fav_count += 1
            cn = r["cluster_name"]
            if cn:
                clusters[cn] = clusters.get(cn, 0) + 1
            for col, bucket in (
                ("dish_types_json", "dish_type"),
                ("main_ingredients_json", "main_ingredients"),
                ("cooking_styles_json", "cooking_style"),
                ("dietary_flags_json", "dietary_flags"),
            ):
                for val in json.loads(r[col] or "[]"):
                    if val:
                        facets[bucket][val] = facets[bucket].get(val, 0) + 1
    finally:
        conn.close()

    sl_open = sl_needs = 0
    sl_path = VAULT_DIR / "proofread.json"
    if sl_path.is_file():
        try:
            sdoc = json.loads(sl_path.read_text(encoding="utf-8"))
            for b in (sdoc.get("books") or {}).values():
                for f in (b.get("flags") or []):
                    if not f.get("dismissed"):
                        sl_open += 1
                        if f.get("judge_verdict") == "needs_fixing":
                            sl_needs += 1
        except Exception:
            pass

    models = list_ollama_models(timeout=1.2)
    return {
        "books": books,
        "demo_available": SAMPLE_DIR.is_dir(),
        "total_recipes": sum(b["recipe_count"] for b in books),
        "total_omni": sum(b["omni_count"] for b in books),
        "favorites_count": fav_count,
        "facets": {
            k: sorted(v.items(), key=lambda kv: (-kv[1], kv[0]))
            for k, v in facets.items()
        },
        "top_clusters": [
            {"name": k, "count": c}
            for k, c in sorted(clusters.items(), key=lambda kv: (-kv[1], kv[0]))[:30]
        ],
        "second_look": {"open": sl_open, "needs_fixing": sl_needs},
        "runtime": {
            "pymupdf_installed": has_pymupdf(),
            "ollama_online": bool(models),
            "ollama_models": models,
            "recommended_model": detect_best_model() if models else "chef-gemma",
        },
        "ingest": dict(INGEST_STATE),
    }


def search_recipes(params: dict[str, list[str]]) -> list[dict[str, Any]]:
    q = (params.get("q", [""])[0] or "").strip()
    book = (params.get("book", [""])[0] or "").strip()
    tag = (params.get("tag", [""])[0] or "").strip().lower()
    cluster = (params.get("cluster", [""])[0] or "").strip()
    fav_only = (params.get("fav", ["0"])[0] or "0") == "1"

    conn = _connect_db()
    try:
        where = ["1=1"]
        sql_args: list[Any] = []
        if q:
            fts_terms = [re.sub(r"[^a-zA-Z0-9_-]", "", w) for w in q.split() if re.sub(r"[^a-zA-Z0-9_-]", "", w)]
            if fts_terms:
                fts_q = " AND ".join(f'"{w}"*' for w in fts_terms)
                where.append("card_key IN (SELECT card_key FROM recipes_fts WHERE recipes_fts MATCH ?)")
                sql_args.append(fts_q)
        if book:
            where.append("book_stem = ?")
            sql_args.append(book)
        if cluster:
            where.append("cluster_name = ?")
            sql_args.append(cluster)
        if fav_only:
            where.append("is_favorite = 1")
        if tag:
            where.append("(',' || REPLACE(tags_csv, ' ', '') || ',') LIKE ?")
            sql_args.append(f"%,{tag},%")

        rows = conn.execute(
            f"""
            SELECT card_key, book_stem, book_title, filename, title, page,
                   cluster_name, tags_csv, prep_time_min, cook_time_min,
                   passive_time_min, total_time_min, servings, yield_text,
                   headnote, structured_json IS NOT NULL AS has_omni, is_favorite
            FROM recipes
            WHERE {' AND '.join(where)}
            ORDER BY is_favorite DESC, book_title ASC, page ASC, title ASC
            LIMIT 300
            """,
            sql_args,
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["tags"] = [t.strip() for t in (d.pop("tags_csv") or "").split(",") if t.strip()]
            d["has_omni"] = bool(d["has_omni"])
            d["is_favorite"] = bool(d["is_favorite"])
            out.append(d)
        return out
    finally:
        conn.close()


def find_book_pdf(book_stem: str) -> Path | None:
    if not book_stem or ".." in book_stem or "/" in book_stem:
        return None
    bdir = VAULT_DIR / book_stem
    if not bdir.is_dir():
        return None
    direct = bdir / f"{book_stem}.pdf"
    if direct.is_file():
        return direct
    cands = sorted(bdir.glob("*.pdf"))
    return cands[0] if cands else None


def get_recipe_detail(card_key: str) -> dict[str, Any] | None:
    conn = _connect_db()
    try:
        row = conn.execute("SELECT * FROM recipes WHERE card_key = ?", (card_key,)).fetchone()
        if not row:
            return None
        d = dict(row)
        share_card = draft_share_card_fast(d)
        variants = [
            dict(v)
            for v in conn.execute(
                """
                SELECT card_key, book_title, title, page, total_time_min
                FROM recipes
                WHERE cluster_name = ? AND card_key != ?
                ORDER BY book_title ASC, page ASC
                LIMIT 12
                """,
                (d["cluster_name"], card_key),
            ).fetchall()
        ]
        pdf_file = find_book_pdf(d["book_stem"])
        total_pdf_pages = pdf_page_count(pdf_file) if pdf_file else 0
        return {
            "card_key": d["card_key"],
            "book_stem": d["book_stem"],
            "book_title": d["book_title"],
            "filename": d["filename"],
            "title": d["title"],
            "page": d["page"],
            "pages": json.loads(d["pages_json"] or "[1]"),
            "has_pdf": pdf_file is not None,
            "can_render_page_png": bool(pdf_file is not None and has_pymupdf()),
            "pdf_page_count": total_pdf_pages,
            "cluster_name": d["cluster_name"],
            "is_favorite": bool(d["is_favorite"]),
            "has_omni": bool(d["structured_json"]),
            "markdown": d["content"],
            "share_card": share_card,
            "variants": variants,
        }
    finally:
        conn.close()


def toggle_favorite(card_key: str) -> bool:
    conn = _connect_db()
    try:
        exists = conn.execute("SELECT 1 FROM favorites WHERE card_key = ?", (card_key,)).fetchone()
        if exists:
            conn.execute("DELETE FROM favorites WHERE card_key = ?", (card_key,))
            new_state = False
        else:
            conn.execute(
                "INSERT INTO favorites (card_key, created_at) VALUES (?, ?)",
                (card_key, datetime.now(timezone.utc).isoformat()),
            )
            new_state = True
        conn.execute("UPDATE recipes SET is_favorite = ? WHERE card_key = ?", (1 if new_state else 0, card_key))
        conn.commit()
        return new_state
    finally:
        conn.close()


def start_background_ingest(file_path: Path, book_title: str | None, model: str | None, use_llm: bool) -> bool:
    with INGEST_LOCK:
        if INGEST_STATE["running"]:
            return False
        INGEST_STATE.update({
            "running": True,
            "step": 1,
            "phase": "Pass 1/5 — Starting",
            "detail": f"Queued {file_path.name}...",
            "last_result": None,
            "error": None,
        })

    def _worker() -> None:
        def _cb(step: int, phase: str, detail: str) -> None:
            with INGEST_LOCK:
                INGEST_STATE.update({"step": step, "phase": phase, "detail": detail})

        try:
            res = ingest_book(
                file_path,
                book_title=book_title,
                vault_dir=VAULT_DIR,
                db_path=DB_PATH,
                model=model,
                use_llm=use_llm,
                progress_cb=_cb,
            )
            with INGEST_LOCK:
                INGEST_STATE.update({
                    "running": False,
                    "step": 5,
                    "phase": "Complete — 0 MB Idle VRAM",
                    "detail": f"Indexed {res['cards_emitted']} recipes ({res['omni_compiled']} 14-key Omni) from {res['book_title']}.",
                    "last_result": res,
                    "error": None,
                })
        except Exception as exc:
            with INGEST_LOCK:
                INGEST_STATE.update({
                    "running": False,
                    "phase": "Ingest Error",
                    "detail": str(exc),
                    "error": str(exc),
                })

    threading.Thread(target=_worker, daemon=True).start()
    return True


class LibraryRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0 or length > 8 * 1024 * 1024:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        p = parsed.path
        params = parse_qs(parsed.query)

        if p in ("/", "/index.html"):
            return self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        if p == "/icon.svg":
            return self._send_file(STATIC_DIR / "icon.svg", "image/svg+xml")
        if p == "/manifest.json":
            return self._send_file(STATIC_DIR / "manifest.json", "application/manifest+json")
        if p == "/api/bootstrap":
            return self._send_json(query_bootstrap())
        if p == "/api/recipes":
            return self._send_json({"recipes": search_recipes(params)})
        if p == "/api/recipe":
            key = (params.get("key", [""])[0] or "").strip()
            detail = get_recipe_detail(key)
            if not detail:
                return self._send_json({"error": "Recipe not found"}, HTTPStatus.NOT_FOUND)
            return self._send_json(detail)
        if p == "/api/page-image":
            book = (params.get("book", [""])[0] or "").strip()
            page_num = int((params.get("page", ["1"])[0] or "1"))
            dpi = int((params.get("dpi", ["150"])[0] or "150"))
            pdf_file = find_book_pdf(book)
            if not pdf_file:
                return self.send_error(HTTPStatus.NOT_FOUND)
            rendered = render_pdf_page_png(pdf_file, page_num, dpi=dpi)
            if not rendered:
                return self.send_error(HTTPStatus.NOT_FOUND)
            png_bytes, total_pages = rendered
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.send_header("X-Total-Pages", str(total_pages))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(png_bytes)
            return
        if p == "/api/book-pdf":
            book = (params.get("book", [""])[0] or "").strip()
            pdf_file = find_book_pdf(book)
            if not pdf_file:
                return self.send_error(HTTPStatus.NOT_FOUND)
            return self._send_file(pdf_file, "application/pdf")
        if p == "/api/ingest/status":
            return self._send_json(dict(INGEST_STATE))
        if p == "/api/second-look":
            sl_path = VAULT_DIR / "proofread.json"
            if not sl_path.is_file():
                sweep_second_look(VAULT_DIR)
            doc = json.loads(sl_path.read_text(encoding="utf-8"))
            hidden = sorted(load_hidden_cards(VAULT_DIR))
            items = [
                f
                for b in (doc.get("books") or {}).values()
                for f in (b.get("flags") or [])
                if not f.get("dismissed") and f.get("card_key") not in hidden
            ]
            return self._send_json({"swept_at": doc.get("swept_at"), "items": items, "set_aside": hidden})

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        p = parsed.path

        if p == "/api/demo/load":
            copied = load_sample_book(VAULT_DIR, SAMPLE_DIR)
            sweep_second_look(VAULT_DIR)
            stats = rebuild_library_db(VAULT_DIR, DB_PATH)
            return self._send_json({"ok": True, "books_loaded": copied, "stats": stats})

        if p == "/api/book/delete":
            body = self._read_json_body()
            stem = str(body.get("book_stem") or "").strip()
            ok = delete_book_from_vault(VAULT_DIR, stem)
            if ok:
                sweep_second_look(VAULT_DIR)
                rebuild_library_db(VAULT_DIR, DB_PATH)
            return self._send_json({"ok": ok})

        if p == "/api/favorite":
            body = self._read_json_body()
            key = str(body.get("card_key") or "").strip()
            if not key:
                return self._send_json({"error": "Missing card_key"}, HTTPStatus.BAD_REQUEST)
            return self._send_json({"card_key": key, "is_favorite": toggle_favorite(key)})

        if p == "/api/upload-book":
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > MAX_UPLOAD_BYTES:
                return self._send_json({"error": "Invalid upload size"}, HTTPStatus.BAD_REQUEST)
            raw_name = self.headers.get("X-Filename") or "cookbook.md"
            ext = Path(raw_name).suffix.lower()
            if ext not in (".pdf", ".epub", ".md", ".txt"):
                return self._send_json({"error": "Supported formats: .pdf, .epub, .md, .txt"}, HTTPStatus.BAD_REQUEST)
            title = (self.headers.get("X-Book-Title") or "").strip() or None
            model = (self.headers.get("X-Model") or "").strip() or None
            offline = (self.headers.get("X-Offline") or "0") == "1"

            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            safe_stem = slugify(Path(raw_name).stem)
            dst = UPLOAD_DIR / f"{safe_stem}-{uuid.uuid4().hex[:6]}{ext}"
            dst.write_bytes(self.rfile.read(length))
            started = start_background_ingest(dst, title, model, use_llm=not offline)
            if not started:
                return self._send_json({"error": "Another book ingest is already running."}, HTTPStatus.CONFLICT)
            return self._send_json({"ok": True, "status": dict(INGEST_STATE)})

        if p == "/api/second-look/action":
            body = self._read_json_body()
            act = str(body.get("action") or "")
            card_key = str(body.get("card_key") or "").strip()
            if "/" not in card_key:
                return self._send_json({"error": "Invalid card_key"}, HTTPStatus.BAD_REQUEST)
            stem, fname = card_key.split("/", 1)
            if ".." in stem or ".." in fname:
                return self._send_json({"error": "Invalid path"}, HTTPStatus.BAD_REQUEST)

            if act == "apply_repair":
                ok = apply_second_look_repair(VAULT_DIR, card_key)
                if ok:
                    rebuild_library_db(VAULT_DIR, DB_PATH)
                return self._send_json({"ok": ok})

            if act == "dismiss":
                sl_path = VAULT_DIR / "proofread.json"
                doc = json.loads(sl_path.read_text(encoding="utf-8"))
                for f in (doc.get("books", {}).get(stem, {}).get("flags") or []):
                    if f.get("file") == fname:
                        f["dismissed"] = True
                        f["resolved_via"] = "dismissed_by_user"
                sl_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
                return self._send_json({"ok": True})

            if act in ("set_aside", "restore_set_aside"):
                ok = set_card_aside(VAULT_DIR, card_key, hidden=(act == "set_aside"))
                if ok:
                    sweep_second_look(VAULT_DIR)
                    rebuild_library_db(VAULT_DIR, DB_PATH)
                return self._send_json({"ok": ok})

            if act == "judge_llm":
                sl_path = VAULT_DIR / "proofread.json"
                doc = json.loads(sl_path.read_text(encoding="utf-8"))
                md_path = VAULT_DIR / stem / "recipes" / fname
                model = detect_best_model(str(body.get("model") or "") or None)
                verdict_out = None
                try:
                    for f in (doc.get("books", {}).get(stem, {}).get("flags") or []):
                        if f.get("file") == fname and md_path.is_file():
                            sys_p, usr_p = build_second_look_judge_messages(
                                md_path.read_text(encoding="utf-8"),
                                f.get("checks") or [],
                                f.get("ocr_excerpt") or "",
                            )
                            res = chat_json(sys_p, usr_p, model=model) or {}
                            v = str(res.get("verdict") or "needs_fixing").lower()
                            if v not in ("fine", "needs_fixing"):
                                v = "needs_fixing"
                            f["judge_verdict"] = v
                            f["judge_reason"] = str(res.get("reason") or "")
                            if v == "fine":
                                f["dismissed"] = True
                                f["resolved_via"] = "chef_gemma_fine"
                            verdict_out = {"verdict": v, "reason": f["judge_reason"], "dismissed": v == "fine"}
                    sl_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
                finally:
                    unload_model(model)
                return self._send_json({"ok": True, "judge": verdict_out})

            return self._send_json({"error": "Unknown action"}, HTTPStatus.BAD_REQUEST)

        self.send_error(HTTPStatus.NOT_FOUND)


def create_server(host: str = "127.0.0.1", port: int = PORT) -> ThreadingHTTPServer:
    bootstrap_storage()
    return ThreadingHTTPServer((host, port), LibraryRequestHandler)


def main() -> int:
    bootstrap_storage()
    host = os.environ.get("BEEBO_LIBRARY_HOST", "127.0.0.1")
    srv = ThreadingHTTPServer((host, PORT), LibraryRequestHandler)
    print(f"Beebo: Culinary Library running at http://{host}:{PORT}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down cleanly.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
