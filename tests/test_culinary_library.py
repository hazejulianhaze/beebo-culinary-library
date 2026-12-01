from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

from engine.guardrails import (
    apply_stitch_repair,
    apply_title_taxonomy_guardrails,
    clean_ocr_text,
    propose_span_stitch,
    validate_and_normalize_omni,
    verify_omni_quantities,
)
from engine.prompts import ALL_VALID_TAGS, COOKING_STYLES, DISH_TYPES, MAIN_INGREDIENTS
from ingest_book import ingest_book


def test_canonical_57_tag_bank():
    assert len(DISH_TYPES) == 32
    assert len(MAIN_INGREDIENTS) == 17
    assert len(COOKING_STYLES) == 8
    assert len(ALL_VALID_TAGS) == 57


def test_clean_ocr_and_quantity_guard():
    cleaned = clean_ocr_text("1 / 2 cup \ufb02our and \ufb01ne salt (cid:12)")
    assert cleaned == "1/2 cup flour and fine salt"

    src_md = "# Biscuits\n\n## Ingredients\n\n- 2 cups flour\n- 1/2 teaspoon salt\n- 1 1/2 cups milk\n\n## Method\n\n1. Mix and bake 12 minutes."
    good_omni = {
        "canonical_title": "Biscuits",
        "ingredient_groups": [{"group": None, "items": ["2 cups flour", "1/2 teaspoon salt", "1 1/2 cups milk"]}],
        "method_steps": [{"group": None, "step": 1, "text": "Mix and bake 12 minutes."}],
    }
    ok, norm, reason = validate_and_normalize_omni(good_omni, source_markdown=src_md)
    assert ok and reason == "ok" and norm is not None

    bad_omni = {
        "canonical_title": "Biscuits",
        "ingredient_groups": [{"group": None, "items": ["3 cups flour", "1/2 teaspoon salt"]}],
        "method_steps": [{"group": None, "step": 1, "text": "Mix and bake 12 minutes."}],
    }
    ok_bad, reason_bad = verify_omni_quantities(src_md, bad_omni)
    assert not ok_bad
    assert "hallucinated_quantity:3" in reason_bad


def test_title_taxonomy_guardrails():
    chai = apply_title_taxonomy_guardrails({"main_ingredients": ["cheese-dairy"], "dish_type": ["soup"]}, "Masala Chai Tea")
    assert "drink" in chai["dish_type"]
    assert "soup" not in chai["dish_type"]

    sauce = apply_title_taxonomy_guardrails({"dish_type": ["bread", "pizza-flatbread"]}, "Quick Neapolitan Pizza Sauce")
    assert chai and sauce["dish_type"] == ["sauce-gravy"]

    eclair = apply_title_taxonomy_guardrails({"dish_type": ["cake"]}, "Chocolate Éclair")
    assert "pastry-tart" in eclair["dish_type"] and "cake" not in eclair["dish_type"]

    vegan_chili = apply_title_taxonomy_guardrails(
        {"main_ingredients": ["beef"], "dish_type": ["stew"]},
        "Vegan Black Bean Chili",
    )
    assert vegan_chili["main_ingredients"] == ["legume"]


def test_opening_and_mid_span_stitch():
    card_md = (
        "# Herb Omelet\n\nPages: 5\n\n"
        "## Ingredients\n\n"
        "- 1 tablespoon butter\n"
        "- 1 pinch salt\n\n"
        "## Method\n\n1. Beat and cook.\n"
    )
    raw_ocr = ["Herb Omelet\n3 large eggs\n1 tablespoon butter\n1 pinch salt\nBeat and cook."]
    rep = propose_span_stitch(card_md, raw_ocr)
    assert rep is not None
    repaired = apply_stitch_repair(card_md, rep)
    assert "## Ingredients\n- 3 large eggs" in repaired or "## Ingredients\n\n- 3 large eggs" in repaired


def test_empty_boot_optional_demo_and_one_click_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("BEEBO_LIBRARY_DATA", str(data_dir))

    import importlib
    import server as srv_mod
    importlib.reload(srv_mod)

    httpd = srv_mod.create_server("127.0.0.1", 0)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    try:
        # 1. Fresh install starts completely empty (0 books, 0 dummy cards)
        with urllib.request.urlopen(f"{base}/api/bootstrap", timeout=5) as r:
            boot0 = json.loads(r.read().decode("utf-8"))
        assert boot0["total_recipes"] == 0
        assert boot0["books"] == []

        # 2. Explicitly load optional demo book
        req_demo = urllib.request.Request(f"{base}/api/demo/load", data=b"{}", method="POST")
        with urllib.request.urlopen(req_demo, timeout=5) as r:
            demo_res = json.loads(r.read().decode("utf-8"))
        assert demo_res["ok"] is True
        assert demo_res["stats"]["recipes"] == 5

        with urllib.request.urlopen(f"{base}/api/recipes?q=chowder", timeout=5) as r:
            found = json.loads(r.read().decode("utf-8"))["recipes"]
        assert len(found) == 1

        with urllib.request.urlopen(f"{base}/api/recipe?key={found[0]['card_key']}", timeout=5) as r:
            detail = json.loads(r.read().decode("utf-8"))
        assert detail["has_pdf"] is True
        assert detail["share_card"]["drafted_by"] == "omni_fast_cpu"
        assert detail["share_card"]["servings"] == 6

        with urllib.request.urlopen(f"{base}/api/page-image?book=boston-cooking-school-1896&page=21", timeout=5) as r:
            png = r.read()
            assert r.headers.get("Content-Type") == "image/png"
            assert png.startswith(b"\x89PNG")

        # 3. One-click book delete returns shelf back to 0 recipes
        req_del = urllib.request.Request(
            f"{base}/api/book/delete",
            data=json.dumps({"book_stem": "boston-cooking-school-1896"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_del, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True

        with urllib.request.urlopen(f"{base}/api/bootstrap", timeout=5) as r:
            boot_after = json.loads(r.read().decode("utf-8"))
        assert boot_after["total_recipes"] == 0

        # 4. Offline heuristic ingest of a plain Markdown recipe file
        sample_ms = tmp_path / "skillet-cornbread.md"
        sample_ms.write_text(
            "# Skillet Cornbread\n\n1 cup cornmeal\n1 cup flour\n1 cup buttermilk\n2 tablespoons melted butter\n\nWhisk together and bake 22 minutes in a hot cast-iron skillet.\n",
            encoding="utf-8",
        )
        ing_res = ingest_book(
            sample_ms,
            book_title="Campfire Notes",
            vault_dir=data_dir / "vault",
            db_path=data_dir / "library.db",
            use_llm=False,
        )
        assert ing_res["cards_emitted"] == 1
        assert ing_res["library_totals"]["recipes"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_zero_personal_or_private_path_leaks():
    forbidden = (
        "/mnt/beebo-data",
        "/home/jhaze",
        "chi-spacca",
        "eleven-madison-park",
        "julianhayesfriend",
    )
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT).parts
        if any(p in (".git", "data", "__pycache__", ".pytest_cache", "tests") for p in rel):
            continue
        txt = path.read_text(encoding="utf-8", errors="ignore")
        for pat in forbidden:
            assert pat not in txt, f"Found forbidden personal string {pat!r} in {path}"
