from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import sys
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.guardrails import (
    apply_stitch_repair,
    apply_title_taxonomy_guardrails,
    are_distinct_sibling_variations,
    clean_ocr_text,
    detect_duplicate_bodies,
    propose_span_stitch,
    repair_corrupted_fractions,
    scan_corrupted_fractions,
    trim_blank_pages_from_markdown,
    validate_and_normalize_omni,
    verify_omni_quantities,
)
from engine.prompts import ALL_VALID_TAGS, COOKING_STYLES, DISH_TYPES, MAIN_INGREDIENTS
from engine.pdf_guard import extract_two_column_pdf_page, has_pymupdf
from ingest_book import ingest_book


def test_canonical_57_tag_bank():
    assert len(DISH_TYPES) == 32
    assert len(MAIN_INGREDIENTS) == 17
    assert len(COOKING_STYLES) == 8
    assert len(ALL_VALID_TAGS) == 57


def test_clean_ocr_fractions_stutters_and_quantity_guard():
    cleaned = clean_ocr_text("1 / 2 cup \ufb02our and \ufb01ne salt (cid:12) _____ _____ _____")
    assert cleaned == "1/2 cup flour and fine salt"

    repaired_metric = repair_corrupted_fractions("Yeast 14g (% oz)\nBittersweet chocolate (70% cocoa)")
    assert "(1/2 oz)" in repaired_metric
    assert "70% cocoa" in repaired_metric
    assert scan_corrupted_fractions(repaired_metric) == []

    flagged = scan_corrupted_fractions("Cut dough into squares % inch thick.")
    assert len(flagged) == 1 and flagged[0]["unit"] == "inch"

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
    assert sauce["dish_type"] == ["sauce-gravy"]

    eclair = apply_title_taxonomy_guardrails({"dish_type": ["cake"]}, "Chocolate Éclair")
    assert "pastry-tart" in eclair["dish_type"] and "cake" not in eclair["dish_type"]

    curry_pie = apply_title_taxonomy_guardrails({"dish_type": ["curry"], "main_ingredients": ["poultry"]}, "Red Curry Chicken & Vegetable Pies")
    assert "pastry-tart" in curry_pie["dish_type"] and "curry" not in curry_pie["dish_type"]

    courgette = apply_title_taxonomy_guardrails({"dish_type": ["pasta-noodle"], "main_ingredients": ["grain-starch"]}, "Courgette 'Spaghetti' with Tomato Sauce")
    assert "pasta-noodle" not in courgette["dish_type"]
    assert "vegetable" in courgette["main_ingredients"]

    sorbet = apply_title_taxonomy_guardrails({"dish_type": ["dessert"], "main_ingredients": ["vegetable"]}, "Heirloom Tomato Sorbet")
    assert "frozen-dessert" in sorbet["dish_type"]
    assert "fruit" in sorbet["main_ingredients"] and "vegetable" not in sorbet["main_ingredients"]

    vegan_chili = apply_title_taxonomy_guardrails(
        {"main_ingredients": ["beef"], "dish_type": ["stew"]},
        "Vegan Black Bean Chili",
    )
    assert vegan_chili["main_ingredients"] == ["legume"]


def test_opening_and_mid_span_stitch_and_blank_trim():
    card_md = (
        "# Herb Omelet\n\nPages: 4-5\n\n"
        "## Ingredients\n\n"
        "- 1 tablespoon butter\n"
        "- 1 pinch salt\n\n"
        "## Method\n\n1. Beat and cook.\n"
    )
    trimmed_md, kept = trim_blank_pages_from_markdown(card_md, [4, 5], {4})
    assert kept == [5]
    assert "Pages: 5" in trimmed_md

    raw_ocr = ["Herb Omelet\n3 large eggs\n1 tablespoon butter\n1 pinch salt\nBeat and cook."]
    rep = propose_span_stitch(trimmed_md, raw_ocr)
    assert rep is not None
    repaired = apply_stitch_repair(trimmed_md, rep)
    assert "## Ingredients\n- 3 large eggs" in repaired or "## Ingredients\n\n- 3 large eggs" in repaired


def test_sibling_variations_exempt_from_duplicate_body():
    shared_steps = (
        "Whisk the base custard gently over simmering water until thickened and glossy.\n"
        "Strain through a fine-mesh sieve into a chilled bowl set over an ice bath.\n"
        "Cover the surface directly with parchment and chill thoroughly for four hours.\n"
        "Churn in an ice cream maker according to manufacturer instructions until firm.\n"
        "Transfer to a lidded container and ripen in the freezer for two hours before serving.\n"
    )
    vanilla = {
        "filename": "010-vanilla-bean-gelato.md",
        "page": 10,
        "title": "Vanilla Bean Gelato",
        "content": (
            "# Vanilla Bean Gelato\n\n"
            "- 2 cups whole milk\n- 1 cup heavy cream\n- 1 vanilla bean, split\n- 2 teaspoons vanilla extract\n\n"
            + shared_steps
            + "Scrape the vanilla pod seeds cleanly into the warm milk infusion.\n"
        ),
    }
    pistachio = {
        "filename": "011-roasted-pistachio-gelato.md",
        "page": 11,
        "title": "Roasted Pistachio Gelato",
        "content": (
            "# Roasted Pistachio Gelato\n\n"
            "- 2 cups whole milk\n- 1 cup heavy cream\n- 3/4 cup roasted unsalted pistachios\n- 1/2 teaspoon almond extract\n\n"
            + shared_steps
            + "Blend the warm milk with roasted pistachios until completely smooth.\n"
        ),
    }
    assert are_distinct_sibling_variations(vanilla, pistachio) is True
    assert detect_duplicate_bodies([vanilla, pistachio]) == {}

    exact_clone = dict(vanilla, filename="012-vanilla-bean-gelato-copy.md", page=12)
    dups = detect_duplicate_bodies([vanilla, exact_clone])
    assert "010-vanilla-bean-gelato.md" in dups and "012-vanilla-bean-gelato-copy.md" in dups


def test_empty_boot_demo_set_aside_and_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
        chowder_key = found[0]["card_key"]

        # 3. Reversible Set-Aside hides card without deleting `.md` on disk, then restores cleanly
        req_hide = urllib.request.Request(
            f"{base}/api/second-look/action",
            data=json.dumps({"action": "set_aside", "card_key": chowder_key}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_hide, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True
        with urllib.request.urlopen(f"{base}/api/bootstrap", timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["total_recipes"] == 4

        req_unhide = urllib.request.Request(
            f"{base}/api/second-look/action",
            data=json.dumps({"action": "restore_set_aside", "card_key": chowder_key}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_unhide, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True
        with urllib.request.urlopen(f"{base}/api/bootstrap", timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["total_recipes"] == 5

        with urllib.request.urlopen(f"{base}/api/recipe?key={chowder_key}", timeout=5) as r:
            detail = json.loads(r.read().decode("utf-8"))
        assert detail["has_pdf"] is True
        assert detail["share_card"]["drafted_by"] == "omni_fast_cpu"
        assert detail["share_card"]["servings"] == 6

        with urllib.request.urlopen(f"{base}/api/page-image?book=boston-cooking-school-1896&page=21", timeout=5) as r:
            png = r.read()
            assert r.headers.get("Content-Type") == "image/png"
            assert png.startswith(b"\x89PNG")

        # 4. One-click book delete returns shelf back to 0 recipes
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

        # 5. Offline heuristic ingest of a plain Markdown recipe file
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


def test_extract_two_column_pdf_page(tmp_path: Path):
    if not has_pymupdf():
        pytest.skip("PyMuPDF not installed")
    import pymupdf
    pdf_p = tmp_path / "two_col.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=400)
    page.insert_text((40, 60), "Left Recipe\n1 cup flour")
    page.insert_text((340, 60), "Right Recipe\n2 cups sugar")
    doc.save(str(pdf_p))
    doc.close()

    res = extract_two_column_pdf_page(pdf_p, 1)
    assert res is not None
    left_txt, right_txt = res
    assert "Left Recipe" in left_txt and "Right Recipe" not in left_txt
    assert "Right Recipe" in right_txt and "Left Recipe" not in right_txt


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


def test_omni_compiler_options_and_time_reconciliation():
    from engine.omni_compiler import choose_omni_options, reconcile_omni_dietary_flags, reconcile_omni_times

    assert choose_omni_options("x" * 1000) == (4096, 180)
    assert choose_omni_options("x" * 6000) == (8192, 240)
    assert choose_omni_options("x" * 10000) == (12288, 360)

    obj = {
        "cook_minutes": 1,
        "passive_minutes": None,
        "method_steps": [
            {"group": None, "step": 1, "text": "Microwave butter for 1 minute."},
            {"group": None, "step": 2, "text": "Bake at 175C for 14 minutes."},
        ],
    }
    out = reconcile_omni_times(obj)
    assert out["cook_minutes"] == 14
    assert reconcile_omni_times({"cook_minutes": 5, "passive_minutes": None, "method_steps": [{"text": "Sauté 5 minutes, then simmer for 60 minutes."}]})["cook_minutes"] == 65
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Bake for 15–18 minutes."}]})["cook_minutes"] == 18
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Simmer for an hour."}]})["cook_minutes"] == 60
    assert reconcile_omni_times({"cook_minutes": 25, "passive_minutes": None, "method_steps": [{"text": "Roast 15 minutes."}, {"text": "Bake 25 minutes."}, {"text": "Bake another 10 minutes."}]})["cook_minutes"] == 50
    assert reconcile_omni_times({"cook_minutes": 20, "passive_minutes": None, "method_steps": [{"text": "Let cool and sit for approximately 20 minutes."}]})["passive_minutes"] == 20
    assert reconcile_omni_times({"cook_minutes": 20, "passive_minutes": None, "method_steps": [{"text": "Will keep overnight in the fridge."}]})["passive_minutes"] is None
    assert reconcile_omni_times({"cook_minutes": 20, "passive_minutes": None, "method_steps": [{"text": "Simmer for 8–10 hours."}]})["cook_minutes"] == 600
    assert reconcile_omni_times({"cook_minutes": 20, "passive_minutes": None, "method_steps": [{"text": "Let sit for 10 to 20 minutes."}]})["passive_minutes"] == 20
    assert reconcile_omni_times({"cook_minutes": 1440, "passive_minutes": 1440, "method_steps": [{"text": "Bake 30 minutes. Chill 24 hours."}]})["cook_minutes"] == 30
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Place over a medium-high heat for 15 minutes. Cook for 1 hour and 45 minutes."}]})["cook_minutes"] == 120
    assert reconcile_omni_dietary_flags({"dietary_flags": {"dairy_free": True, "gluten_free": True, "nut_free": True, "spicy": False, "vegan": True, "vegetarian": True}, "ingredient_groups": [{"group": None, "items": ["2 cups sauce demi-glace"]}]})["dietary_flags"]["vegetarian"] is False
    assert reconcile_omni_dietary_flags({"dietary_flags": {"dairy_free": True, "gluten_free": True, "nut_free": True, "spicy": False, "vegan": True, "vegetarian": True}, "ingredient_groups": [{"group": None, "items": ["1 cup mushroom demi-glace"]}]})["dietary_flags"]["vegetarian"] is True
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Laisser mijoter 18 à 20 minutes."}]})["cook_minutes"] == 20
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Place in the fridge for 12 hours."}]})["passive_minutes"] == 720
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Leave to set completely for a couple of hours."}]})["passive_minutes"] == 120
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Broil for 5 to 7 minutes per side. Blanch for 3 minutes."}]})["cook_minutes"] == 17
    from engine.omni_compiler import reconcile_omni_servings
    assert reconcile_omni_servings({"yield_raw": "MAKES ENOUGH FOR 150 G FISH", "servings_min": None, "servings_max": None})["servings_min"] is None

    from engine.omni_compiler import find_missing_qty_unit_pairs, normalize_broken_pdf_fractions
    assert normalize_broken_pdf_fractions("1 .1 lb (500 g) beef") == "1.1 lb (500 g) beef"
    assert find_missing_qty_unit_pairs(
        "1/4 teaspoon turmeric 2 duck eggs, hard-boiled, cut into slices (optional)\nCook.",
        {"ingredient_groups": [{"group": None, "items": ["2 duck eggs"]}], "method_steps": [{"text": "Cook."}]},
    ) == ["1/4tsp"]
    assert reconcile_omni_times({"cook_minutes": 7, "passive_minutes": None, "method_steps": [{"text": "Boil for 1 hour, then continue simmering for 20 minutes."}]})["cook_minutes"] == 80
    assert reconcile_omni_times({"cook_minutes": 6, "passive_minutes": None, "method_steps": [{"text": "Add Parmesan rinds, if using, and simmer for 45 minutes."}]})["cook_minutes"] == 45
    assert reconcile_omni_times({"cook_minutes": 10, "passive_minutes": None, "method_steps": [{"text": "Bake for 10 minutes, stir, and bake 10 minutes more."}]})["cook_minutes"] == 20

    from engine.omni_compiler import normalize_broken_pdf_fractions
    assert normalize_broken_pdf_fractions("1⁄\n## Ingredients\n2 cup butter") == "## Ingredients\n1/2 cup butter"
    assert normalize_broken_pdf_fractions("63⁄4 cups sugar") == "6 3/4 cups sugar"
    assert normalize_broken_pdf_fractions("3⁄\n1⁄\n1⁄\n## Ingredients\n4 cup almonds\n2 cup peppers\n4 cup oil") == "## Ingredients\n3/4 cup almonds\n1/2 cup peppers\n1/4 cup oil"
    assert normalize_broken_pdf_fractions("1⁄ teaspoon red pepper flakes\n4\n1⁄ cup fresh mint\n2") == "1/4 teaspoon red pepper flakes\n1/2 cup fresh mint"
    assert normalize_broken_pdf_fractions("3⁄ cup (100 g) plus 1⁄ cup (65 g) flour\n4\n2") == "3/4 cup (100 g) plus 1/2 cup (65 g) flour"
    assert normalize_broken_pdf_fractions("1⁄ bunch (11⁄ ounces/43 g) parsley\n2\n2") == "1/2 bunch (1 1/2 ounces/43 g) parsley"
    assert "1/1" not in normalize_broken_pdf_fractions("1⁄ cup herbs\n\n1. Make the bean spread")
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Prove at room temperature for 30–60 minutes."}]})["passive_minutes"] == 60
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Pour into molds and let set in the refrigerator for at least 3 hours."}]})["passive_minutes"] == 180
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Roast for 2½ hours."}]})["cook_minutes"] == 150
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Slowcook it for 4 ½ hours."}]})["cook_minutes"] == 270
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Simmer for 1 to 1½ hours."}]})["cook_minutes"] == 90
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Cook for a minute."}]})["cook_minutes"] == 1
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Rest for ½ hour."}]})["passive_minutes"] == 30
    assert reconcile_omni_times({
        "cook_minutes": None,
        "passive_minutes": None,
        "ingredient_groups": [{"group": None, "items": ["1½ cups chickpeas, soaked overnight"]}],
        "method_steps": [{"text": "Simmer 45 minutes."}],
    })["passive_minutes"] == 480
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Bake for 1 to 1/4 hours."}]})["cook_minutes"] == 60
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Cook for 2/4 hours."}]})["cook_minutes"] == 240
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Set a timer for 14 minutes."}]})["cook_minutes"] == 14
    assert reconcile_omni_times({"cook_minutes": 10, "passive_minutes": None, "method_steps": [{"text": "Boil 10 minutes. Char for 5 minutes."}]})["cook_minutes"] == 15
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "MAKE AHEAD The dip can be refrigerated overnight."}]})["passive_minutes"] is None
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Cover and let it ferment for 24 to 36 hours."}]})["passive_minutes"] == 2160

    from engine.omni_compiler import reconcile_omni_servings
    assert reconcile_omni_servings({"yield_raw": "FOR 8–10", "servings_min": None, "servings_max": None})["servings_min"] == 8
    assert reconcile_omni_servings({"yield_raw": "Makes 24 cookies", "servings_min": None, "servings_max": None})["servings_min"] is None


def test_layout_zippers_and_leading_zero_normalization():
    from engine.omni_compiler import (
        detect_repeat_yield_split_points,
        normalize_numeric_token_counts,
        reunite_detached_amounts_column,
    )

    assert normalize_numeric_token_counts({"02": 1, "00": 2, "100": 1}) == {"2": 1, "100": 1}

    raw_col = "## Content\nDish\nIngredients:\nItem A..\nItem B..\nItem C..\nMethod:\n1. Cook.\n\nAmounts:\n10 g\n20 g\n30 g\n"
    fixed, chg = reunite_detached_amounts_column(raw_col)
    assert chg is True and "10 g Item A" in fixed and "Amounts:" not in fixed

    raw_fused = (
        "# First Drink\n\n## Content\nfirst drink\n\n"
        "MAKES ENOUGH SYRUP FOR 8 COCKTAILS\n"
        "3 oz honey\n2 tbsp water\n"
        "Simmer honey and water until thin, then shake with rum and lime juice and serve over ice.\n\n"
        "second drink\n"
        "MAKES ENOUGH SYRUP FOR 8 COCKTAILS\n"
        "1/4 cup juice\n2 oz vodka\n"
        "Simmer juice with sugar until thick, then shake with vodka and strain into a chilled glass.\n"
    )
    parts = detect_repeat_yield_split_points(raw_fused)
    assert parts is not None and len(parts) == 2 and parts[1][0] == "Second Drink"


def test_ingest_book_wires_zipper_and_splitter_offline(tmp_path):
    from ingest_book import ingest_book

    src = tmp_path / "sample.md"
    src.write_text(
        "# Graphic Dish\n\nIngredients:\nItem A..\nItem B..\nItem C..\nMethod:\n1. Cook.\n\n"
        "Amounts:\n10 g\n20 g\n30 g\n",
        encoding="utf-8",
    )
    res = ingest_book(src, vault_dir=tmp_path / "vault", db_path=tmp_path / "lib.db", use_llm=False)
    assert res["cards_emitted"] == 1
    md_files = list((tmp_path / "vault" / "sample" / "recipes").glob("*.md"))
    assert len(md_files) == 1
    txt = md_files[0].read_text(encoding="utf-8")
    assert "10 g Item A" in txt and "Amounts:" not in txt


def test_omni_alias_and_dietary_reconciliation():
    from engine.omni_compiler import (
        normalize_omni_aliases,
        reconcile_omni_dietary_flags,
        validate_structure_card_omni_payload,
    )

    base = {
        "canonical_title": "Test Dish",
        "shelf_summary": "A test dish.",
        "headnote": None,
        "yield_raw": "Serves 4",
        "servings_min": 4,
        "servings_max": 4,
        "prep_minutes": 10,
        "cook_minutes": 20,
        "passive_minutes": None,
        "dietary_flags": {
            "dairy_free": True,
            "gluten_free": True,
            "nut_free": True,
            "spicy": False,
            "vegan": True,
            "vegetarian": True,
        },
        "subcomponents": [],
        "ingredient_groups": [{"group": None, "items": []}],
        "method_steps": [{"group": None, "step": 1, "text": "Bake for 20 minutes."}],
        "equipment": [],
    }
    norm = normalize_omni_aliases({**base, "hands_off_time": "1 hour proving", "total_time": "2 hours"})
    assert norm["passive_minutes"] is None
    assert "hands_off_time" not in norm and "total_time" not in norm
    assert validate_structure_card_omni_payload(norm)[0] is True

    norm_int = normalize_omni_aliases({**base, "hands_off_time": 90, "elapsed_minutes": 216000, "storage": "5 days in the refrigerator"})
    assert norm_int["passive_minutes"] == 90 and "elapsed_minutes" not in norm_int and "storage" not in norm_int
    norm_set = normalize_omni_aliases({**base, "setting_time": 180, "storage_notes": "Keep chilled"})
    assert norm_set["passive_minutes"] == 180 and "storage_notes" not in norm_set
    norm_wait = normalize_omni_aliases({**base, "wait_time": "2-3 weeks"})
    assert "wait_time" not in norm_wait and norm_wait["passive_minutes"] is None
    norm_ferm = normalize_omni_aliases({**base, "fermentation_minutes": 1440})
    assert norm_ferm["passive_minutes"] == 1440 and "fermentation_minutes" not in norm_ferm

    nut_dish = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["1 cup peanut oil"]}],
    })
    assert nut_dish["dietary_flags"]["nut_free"] is False

    shells_dish = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["12 oz jumbo shells"]}],
    })
    assert shells_dish["dietary_flags"]["gluten_free"] is False

    beans_dish = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["2 cans cannelloni beans"]}],
    })
    assert beans_dish["dietary_flags"]["gluten_free"] is True

    fish_dish = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["250g smoked haddock", "280ml single cream"]}],
    })
    assert fish_dish["dietary_flags"]["vegetarian"] is False
    assert fish_dish["dietary_flags"]["dairy_free"] is False
    assert fish_dish["dietary_flags"]["vegan"] is False

    exempt_dish = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["1/4 tsp cream of tartar", "1 head butter lettuce", "10 White Rabbit candies", "2 tbsp tamari", "1 tbsp gluten-free soy sauce"]}],
    })
    assert exempt_dish["dietary_flags"]["vegetarian"] is True
    assert exempt_dish["dietary_flags"]["dairy_free"] is True
    assert exempt_dish["dietary_flags"]["vegan"] is True
    assert exempt_dish["dietary_flags"]["gluten_free"] is True

    gel_gluten = reconcile_omni_dietary_flags({
        **base,
        "dietary_flags": dict(base["dietary_flags"]),
        "ingredient_groups": [{"group": None, "items": ["3 × 2g gelatine sheets", "300g couscous", "30 ml soy sauce"]}],
    })
    assert gel_gluten["dietary_flags"]["vegetarian"] is False
    assert gel_gluten["dietary_flags"]["gluten_free"] is False

    from engine.omni_compiler import find_missing_qty_unit_pairs
    src_masked = "½ yellow onion\n½ cinnamon stick\n½ cup diced apple\n1 teaspoon baking soda\nCook 10 min."
    assert find_missing_qty_unit_pairs(
        src_masked,
        {**base, "ingredient_groups": [{"group": None, "items": ["½ yellow onion", "½ cinnamon stick", "⅓ cup diced apple", "1 teaspoon baking soda"]}]},
    ) == ["1/2cup"]
    assert find_missing_qty_unit_pairs(
        src_masked,
        {**base, "ingredient_groups": [{"group": None, "items": ["½ yellow onion", "½ cinnamon stick", "½ cup diced apple", "1 bay leaf"]}]},
    ) == ["1tsp"]
    assert find_missing_qty_unit_pairs(
        "1 cup heavy cream\n1 pint jar or airtight container\nChill 10 min.",
        {**base, "ingredient_groups": [{"group": None, "items": ["1 cup heavy cream"]}], "equipment": ["jar"]},
    ) == []
    assert find_missing_qty_unit_pairs(
        src_masked,
        {**base, "ingredient_groups": [{"group": None, "items": ["½ yellow onion", "½ cinnamon stick", "½ cup diced apple", "1 teaspoon baking soda"]}]},
    ) == []
    assert find_missing_qty_unit_pairs(
        "See page 335\n½ cup fresh berries\nSERVES 4\n¼ cup oil",
        {**base, "ingredient_groups": [{"group": None, "items": ["½ cup fresh berries", "¼ cup oil"]}]},
    ) == []
    assert find_missing_qty_unit_pairs(
        "3 Tbsp ﬂaky sea salt\n## Ingredients\n3 Tbsp flaky sea salt\n1 cup tomatoes",
        {**base, "ingredient_groups": [{"group": None, "items": ["3 Tbsp flaky sea salt", "1 cup tomatoes"]}]},
    ) == []
    assert find_missing_qty_unit_pairs(
        "195 grams (1½ cups) flour\n195 grams (1 1/2 cups) flour\nCaramel\n120 grams (½ cup) cream\n### Caramel\n120 grams (1/2 cup) cream",
        {**base, "ingredient_groups": [{"group": None, "items": ["195 grams (1½ cups) flour", "120 grams (½ cup) cream"]}]},
    ) == []
    assert normalize_omni_aliases({"prep_minutes": None, "proc_minutes": 15}) == {"prep_minutes": 15}
    assert reconcile_omni_dietary_flags(
        {
            "dietary_flags": {"dairy_free": True, "gluten_free": True, "nut_free": True, "spicy": False, "vegan": True, "vegetarian": True},
            "ingredient_groups": [{"group": None, "items": ["½ lb chestnut mushrooms"]}],
        }
    )["dietary_flags"]["nut_free"] is True
    from engine.omni_compiler import dedup_ocr_duplicate_lines
    assert dedup_ocr_duplicate_lines("1 egg\n6 C. water\n2 t. cornstarch\n1 egg\n6 C. water\n2 t. cornstarch") == "1 egg\n6 C. water\n2 t. cornstarch"
    assert dedup_ocr_duplicate_lines("Herb Rub\n2 tbsp kosher salt\nCitrus Rub\nMAKES 1 CUP\n2 tbsp kosher salt") == "Herb Rub\n2 tbsp kosher salt\nCitrus Rub\nMAKES 1 CUP\n2 tbsp kosher salt"
    from engine.omni_compiler import reconcile_omni_ingredient_groups
    assert reconcile_omni_ingredient_groups(
        {**base, "ingredient_groups": [{"group": None, "items": ["1 tsp salt", "1 tsp salt"]}]},
        "1 tsp salt",
    )["ingredient_groups"][0]["items"] == ["1 tsp salt"]

    from engine.omni_compiler import normalize_broken_pdf_fractions, normalize_step_and_footnote_markers, reconcile_omni_times
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Faites revenir 5 minutes. Faites cuire 10 minutes. Enfournez 20 minutes."}]})["cook_minutes"] == 35
    assert reconcile_omni_dietary_flags(
        {"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["400 g de macaronis"]}]}
    )["dietary_flags"]["gluten_free"] is False
    assert reconcile_omni_dietary_flags(
        {"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["50 g de nouilles de riz blanc"]}]}
    )["dietary_flags"]["gluten_free"] is True
    assert "2/4" not in normalize_step_and_footnote_markers("10g butter (see page 2/4)")

    wrapped = "2 Tbsp [20 g] minced\ncapers\n2 Tbsp [20 g] minced\ncornichons\n2 Tbsp [20 g] minced\nshallots"
    assert dedup_ocr_duplicate_lines(wrapped) == wrapped
    assert normalize_broken_pdf_fractions("Simmer for 11/2 hours.") == "Simmer for 1 1/2 hours."
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Bake for 21/2 hours."}]})["cook_minutes"] == 150
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Bake one pan at a time in the preheated oven. They will need around 10-15 minutes each."}]})["cook_minutes"] == 15
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Preheat the oven. This will take 20 minutes."}]})["cook_minutes"] is None
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Leave to bubble away for 30 minutes."}]})["cook_minutes"] == 30
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["150g button mushrooms (chestnut if possible)"]}]})["dietary_flags"]["nut_free"] is True
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["roasted chestnut"]}]})["dietary_flags"]["nut_free"] is False
    clamped = reconcile_omni_times({"cook_minutes": 1440, "passive_minutes": 480, "method_steps": [{"text": "Grill for 10 minutes. Soak for 24 hours."}]})
    assert clamped["cook_minutes"] == 10 and clamped["passive_minutes"] == 1440
    assert reconcile_omni_times({"cook_minutes": None, "passive_minutes": None, "method_steps": [{"text": "Cover and sweat for 10 minutes."}]})["cook_minutes"] == 10

    from engine.omni_compiler import reunite_stacked_gram_tables
    stacked_src = (
        "4 (to 6) yolks\n4 whites\n80 grams\n120 grams\n⅓ cup (79 ml)\n½ cup (118 ml)\n"
        "baking powder\n22.5 grams\n1\ntablespoon\nplus\n2\nteaspoons\n"
        "fine sea salt\n¼ teaspoon\n"
    )
    reunited = reunite_stacked_gram_tables(stacked_src)
    assert "4 (to 6) yolks — 80 grams / ⅓ cup (79 ml)" in reunited
    assert "baking powder — 22.5 grams / 1 tablespoon plus 2 teaspoons" in reunited
    assert "fine sea salt — ¼ teaspoon" in reunited
    qty_first = "75 g (2½ oz)\nbutter\n1 kg (2 lb 4 oz)\nonions\n"
    assert reunite_stacked_gram_tables(qty_first) == qty_first
    assert (
        normalize_step_and_footnote_markers("42g  Cocoa butter 2. Gradually add the rest of the solid ingredients.")
        == "42g  Cocoa butter\n2. Gradually add the rest of the solid ingredients."
    )
    assert (
        normalize_step_and_footnote_markers("1 Preheat the oven to 140°C/275°F/gas 1. Trim the ox cheek of fat.")
        == "1. Preheat the oven to 140°C/275°F/gas 1. Trim the ox cheek of fat."
    )
    assert normalize_broken_pdf_fractions("4¹/₄ cups cold water") == "4 1/4 cups cold water"
    assert normalize_broken_pdf_fractions("40G (1 ³/₈ OZ)") == "40G (1 3/8 OZ)"
    two_row = "4 large egg whites\n120 grams\n½ cup (118 ml)\nsuperfine sugar\n112 grams\n½ cup plus 1 tablespoon\n"
    assert "4 large egg whites — 120 grams / ½ cup (118 ml)" in reunite_stacked_gram_tables(two_row)
    p_brine = reconcile_omni_times({"prep_minutes": 1440, "cook_minutes": 120, "passive_minutes": 480, "method_steps": []})
    assert p_brine["prep_minutes"] is None and p_brine["passive_minutes"] == 1440
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["6 cups caldo de pollo"]}]})["dietary_flags"]["vegetarian"] is False
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["1.5 l bouillon de volaille"]}]})["dietary_flags"]["vegan"] is False
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["4 tomates cœur-de-bœuf"]}]})["dietary_flags"]["vegetarian"] is True
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["1/4 t beurre de pomme", "1/2 cup leche de tigre"]}]})["dietary_flags"]["dairy_free"] is True
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["25 cl lait concentré sucré"]}]})["dietary_flags"]["dairy_free"] is False
    assert reconcile_omni_ingredient_groups({**base, "ingredient_groups": [{"group": None, "items": ["MAKES 12", "PREPARATION: 30 MINUTES", "LEVEL: EASY"]}]}, "")["ingredient_groups"][0]["items"] == []
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["1 cup water instead of chicken stock"]}]})["dietary_flags"]["vegetarian"] is True
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["2 tbsp vegetable oil in place of clarified butter"]}]})["dietary_flags"]["dairy_free"] is True
    assert reconcile_omni_dietary_flags({"dietary_flags": dict(base["dietary_flags"]), "ingredient_groups": [{"group": None, "items": ["1 tbsp sunflower seeds rather than walnuts"]}]})["dietary_flags"]["nut_free"] is True
    assert reconcile_omni_times({"passive_minutes": None, "method_steps": [{"text": "Brine for 8 hours in the refrigerator."}]})["passive_minutes"] == 480
    assert reconcile_omni_times({"passive_minutes": None, "method_steps": [{"text": "Remove the steaks from the refrigerator and let them sit for about 30 minutes."}]})["passive_minutes"] == 30
    assert reconcile_omni_times({"passive_minutes": None, "method_steps": [{"text": "Cover and let the rice sit for 20 minutes."}]})["passive_minutes"] == 20
    assert "69mg potassium" not in normalize_step_and_footnote_markers("1 cup flour\nnutrition information per serving1 slice, 61g\n69mg potassium | 9RE vitamin A")
    assert reconcile_omni_ingredient_groups({**base, "ingredient_groups": [{"group": None, "items": ["1 cup flour", "Calories 518 | Total carbohydrate 43 g"]}, {"group": "Nutrition Information", "items": ["74mg potassium | 49RE vitamin A"]}]}, "")["ingredient_groups"] == [{"group": None, "items": ["1 cup flour"]}]


def test_omni_compiler_wrapup_polish():
    from engine.omni_compiler import (
        dedup_ocr_duplicate_lines,
        reconcile_omni_ingredient_groups,
        reconcile_omni_servings,
        reconcile_omni_times,
    )

    spaced = (
        "1 tbsp (15 ml) olive oil\n"
        "1 large onion, diced finely\n"
        "1 lb ground beef\n"
        "1 tsp ground cumin\n"
        "1 tbsp (15 ml) olive oil\n"
        "2 tbsp butter"
    )
    assert dedup_ocr_duplicate_lines(spaced).count("1 tbsp (15 ml) olive oil") == 2
    assert dedup_ocr_duplicate_lines("1 T. cinnamon\n1 T. cinnamon") == "1 T. cinnamon"

    assert reconcile_omni_servings({"yield_raw": "Serves 2 greedy people, or 4", "servings_min": None, "servings_max": None})["servings_min"] == 2
    assert reconcile_omni_servings({"yield_raw": "FOR 1 GOOD-SIZED TERRINE", "servings_min": None, "servings_max": None})["servings_min"] is None

    cleaned = reconcile_omni_ingredient_groups(
        {
            "ingredient_groups": [
                {"group": "Main", "items": ["5g sodium nitrite", "103mg potassium"]},
                {"group": "Nutrition per serving", "items": ["Calories 478 | Total carbohydrate 88 g"]},
            ]
        },
        source_body="5g sodium nitrite",
    )
    assert [g["group"] for g in cleaned["ingredient_groups"]] == ["Main"]
    assert cleaned["ingredient_groups"][0]["items"] == ["5g sodium nitrite"]

    t = reconcile_omni_times(
        {
            "cook_minutes": 15,
            "passive_minutes": None,
            "method_steps": [
                {"text": "Sear for 15 minutes."},
                {"text": "Transfer to the oven for 45 minutes."},
                {"text": "Set pie in the fridge until chilled, at least 6 hours."},
            ],
        },
        "",
    )
    assert t["cook_minutes"] == 60 and t["passive_minutes"] == 360


def test_one_ingredient_disjoint_siblings_distinct():
    from engine.guardrails import are_distinct_sibling_variations

    shared = (
        "Preheat the oven to 200C and place the bones in a roasting pan.\n"
        "Roast until deep golden brown, about 40 minutes.\n"
        "Simmer gently for 4 hours, strain and reduce.\n"
    )
    a = {"title": "Pork Glaze", "content": f"4 kg pork bones\nPlace the pork bones in a single layer in a roasting pan.\n{shared}"}
    b = {"title": "Veal Glaze", "content": f"4 kg veal bones\nStore the veal glaze in sealed containers for up to 1 week.\n{shared}"}
    assert are_distinct_sibling_variations(a, b) is True

    dup = {"title": "Pork Glaze Copy", "content": f"4 kg pork bones\n{shared}"}
    assert are_distinct_sibling_variations(a, dup) is False


def test_verify_cross_card_distinct_deterministic_and_llm_head_tail():
    from engine.guardrails import verify_cross_card_distinct

    c_zero_a = {"title": "Pickled Dates", "pages": [10], "content": "1 cup dates\n1 cup vinegar\nSimmer dates."}
    c_zero_b = {"title": "Pickled Mustard", "pages": [11], "content": "1 cup mustard seeds\n1 cup verjus\nBoil seeds."}
    ok0, r0 = verify_cross_card_distinct(c_zero_a, c_zero_b, chat_fn=None)
    assert ok0 is True and r0.startswith("verified_distinct_sibling:")

    c_high = {"title": "Pickled Dates Copy", "pages": [12], "content": "1 cup dates\n1 cup vinegar\nSimmer dates."}
    ok_h, r_h = verify_cross_card_distinct(c_zero_a, c_high, chat_fn=None)
    assert ok_h is False and r_h.startswith("high_overlap_or_swallowed")

    head = [f"1 tbsp ingredient {i}" for i in range(1, 41)]
    tail = [f"Step {i}: bake and finish." for i in range(1, 16)]
    long_a = {"title": "Long Fruit Tart", "pages": [20], "content": "1 cup water\n" + "\n".join(head + tail)}
    short_b = {"title": "Short Herb Tart", "pages": [22], "content": "1 cup water\n2 tbsp herbs\nBake."}

    captured = {}

    def _chat_ok(sys_p, usr_p, model=None):
        captured["usr_p"] = usr_p
        return {"same_or_merged": False, "reason": "Distinct tart recipes."}

    ok_llm, _ = verify_cross_card_distinct(long_a, short_b, chat_fn=_chat_ok)
    assert ok_llm is True
    assert "1 tbsp ingredient 1" in captured["usr_p"]
    assert "Step 15: bake and finish." in captured["usr_p"]
    assert "\n...\n" in captured["usr_p"]

    ok_same, r_same = verify_cross_card_distinct(
        long_a, short_b, chat_fn=lambda *a, **kw: {"same_or_merged": True, "reason": "Same."}
    )
    assert ok_same is False and r_same == "pair_check_not_distinct"

    def _boom(*a, **kw):
        raise RuntimeError("offline")

    ok_err, r_err = verify_cross_card_distinct(long_a, short_b, chat_fn=_boom)
    assert ok_err is False and r_err == "pair_check_error:RuntimeError"
