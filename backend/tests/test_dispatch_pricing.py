"""Tests de l'attribution du chauffeur et du tarif configurable (A-09).

Lancer depuis backend/ :  python -m pytest tests/test_dispatch_pricing.py
Aucun test ne modifie un fichier du dépôt : les variantes de configuration sont écrites dans un dossier temporaire.
"""

from __future__ import annotations

import ast
import dataclasses
import itertools
import json
import shutil
from pathlib import Path

import pytest

from app.core import pricing
from app.core.dispatch import DEMO_DRIVERS, Assignment, Driver, NoDriverAvailable, assign_driver
from app.core.pricing import CONFIG_DIR, PriceEstimate, PricingError, estimate_price, load_pricing
from app.geo.replay import haversine_m
from app.protocol import Place

TN_FILE = CONFIG_DIR / "pricing_tn.json"
DEMO_START = (36.8065, 10.1815)


# ------------------------------------------------------------------ attribution


def drv(id: str, lat: float, lon: float, label: bool = True) -> Driver:
    return Driver(id, f"Nom {id}", "Voiture", f"PL-{id}", (lat, lon), label)


# Passager en (0, 0) ; à latitude constante, 0.01° ≈ 1,1 km : l'ordre de proximité est évident.
ORIGIN = (0.0, 0.0)


def test_nearest_labelled_driver_is_chosen():
    fleet = [drv("far", 0.03, 0), drv("near", 0.01, 0), drv("mid", 0.02, 0)]
    assert assign_driver(ORIGIN, fleet).driver.id == "near"


def test_unlabelled_driver_is_ignored_even_if_closer():
    fleet = [drv("closest_no_label", 0.001, 0, label=False), drv("labelled", 0.05, 0)]
    assert assign_driver(ORIGIN, fleet).driver.id == "labelled"


def test_demo_fleet_closest_driver_has_no_label_and_is_skipped():
    nearest_any = min(DEMO_DRIVERS, key=lambda d: haversine_m(DEMO_START, d.position))
    assert nearest_any.assistance_label is False
    chosen = assign_driver(DEMO_START).driver
    assert chosen.assistance_label is True
    assert chosen.id == "d2"


def test_excluded_driver_is_skipped():
    fleet = [drv("near", 0.01, 0), drv("far", 0.03, 0)]
    assert assign_driver(ORIGIN, fleet, exclude=["near"]).driver.id == "far"


def test_exclude_accepts_any_iterable_and_unknown_ids():
    fleet = [drv("a", 0.01, 0), drv("b", 0.02, 0)]
    assert assign_driver(ORIGIN, fleet, exclude=iter(["zzz", "a"])).driver.id == "b"


def test_no_labelled_driver_raises():
    with pytest.raises(NoDriverAvailable):
        assign_driver(ORIGIN, [drv("a", 0.01, 0, label=False)])


def test_all_excluded_raises():
    with pytest.raises(NoDriverAvailable):
        assign_driver(ORIGIN, [drv("a", 0.01, 0)], exclude=["a"])


def test_empty_fleet_raises():
    with pytest.raises(NoDriverAvailable):
        assign_driver(ORIGIN, [])


def test_no_driver_available_is_not_none_return():
    # L'absence de chauffeur doit être bruyante : une exception, jamais un None ignorable.
    try:
        result = assign_driver(ORIGIN, [])
    except NoDriverAvailable:
        return
    pytest.fail(f"aurait dû lever, a retourné {result!r}")


def test_returned_distance_is_exact_haversine():
    d = drv("a", 0.01, 0.02)
    a = assign_driver(ORIGIN, [d])
    assert isinstance(a, Assignment)
    assert a.distance_m == pytest.approx(haversine_m(ORIGIN, d.position))
    assert 1_000 < a.distance_m < 3_000


def test_tie_broken_by_id_whatever_the_order():
    # Deux chauffeurs exactement à la même distance (symétriques autour du passager).
    a, b = drv("a", 0.01, 0), drv("b", -0.01, 0)
    for order in itertools.permutations([a, b]):
        assert assign_driver(ORIGIN, list(order)).driver.id == "a"


def test_tie_with_identical_ids_does_not_crash():
    twin1, twin2 = drv("x", 0.01, 0), drv("x", 0.01, 0)
    assert assign_driver(ORIGIN, [twin1, twin2]).driver.id == "x"


def test_input_list_is_not_modified():
    fleet = [drv("b", 0.02, 0), drv("a", 0.01, 0)]
    snapshot = list(fleet)
    assign_driver(ORIGIN, fleet, exclude=["a"])
    assert fleet == snapshot


def test_accepts_generator_as_fleet():
    assert assign_driver(ORIGIN, (d for d in [drv("a", 0.01, 0)])).driver.id == "a"


def test_accepts_place_from_the_contract():
    fleet = [drv("a", 0.01, 0), drv("b", 0.5, 0.5)]
    assert assign_driver(Place(lat=0.0, lon=0.0, label="Maison"), fleet).driver.id == "a"


def test_position_is_taken_into_account():
    fleet = [drv("west", 0.0, -0.05), drv("east", 0.0, 0.05)]
    assert assign_driver((0.0, 0.049), fleet).driver.id == "east"
    assert assign_driver((0.0, -0.049), fleet).driver.id == "west"


@pytest.mark.parametrize(
    "bad",
    [
        (91.0, 0.0),
        (-91.0, 0.0),
        (0.0, 181.0),
        (0.0, -181.0),
        (float("nan"), 0.0),
        (0.0, float("inf")),
        (True, 0.0),
        ("36.8", 10.1),
        (1.0,),
        (1.0, 2.0, 3.0),
        None,
        "36.8,10.1",
    ],
)
def test_invalid_passenger_position_rejected(bad):
    with pytest.raises(ValueError):
        assign_driver(bad, [drv("a", 0.01, 0)])  # type: ignore[arg-type]


def test_boundary_positions_accepted():
    assert assign_driver((90.0, 180.0), [drv("a", 89.0, 179.0)]).driver.id == "a"
    assert assign_driver((-90.0, -180.0), [drv("a", -89.0, -179.0)]).driver.id == "a"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"id": ""},
        {"id": "   "},
        {"name": ""},
        {"car": ""},
        {"plate": ""},
        {"id": 3},
        {"position": (95.0, 0.0)},
        {"position": (0.0, 200.0)},
        {"position": (float("nan"), 0.0)},
        {"assistance_label": "oui"},
        {"assistance_label": 1},
    ],
)
def test_invalid_driver_rejected(kwargs):
    base = {"id": "a", "name": "N", "car": "C", "plate": "P", "position": (1.0, 1.0), "assistance_label": True}
    with pytest.raises(ValueError):
        Driver(**{**base, **kwargs})


def test_driver_is_frozen():
    d = drv("a", 0.0, 0.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        d.assistance_label = False  # type: ignore[misc]


def test_demo_fleet_is_well_formed():
    ids = [d.id for d in DEMO_DRIVERS]
    assert len(ids) == len(set(ids))
    assert any(d.assistance_label for d in DEMO_DRIVERS) and any(not d.assistance_label for d in DEMO_DRIVERS)
    assert all("démo" in d.name for d in DEMO_DRIVERS)  # impossible de les confondre avec de vraies personnes


def test_replacement_scenario_gives_next_driver():
    # Panne du chauffeur retenu : on l'exclut et on obtient le suivant, jamais le même.
    first = assign_driver(DEMO_START).driver
    second = assign_driver(DEMO_START, exclude=[first.id]).driver
    third = assign_driver(DEMO_START, exclude=[first.id, second.id]).driver
    assert len({first.id, second.id, third.id}) == 3


# ------------------------------------------------------------------ tarif : helpers


def write_cfg(directory: Path, pays: str = "tn", **overrides) -> Path:
    cfg = json.loads(TN_FILE.read_text(encoding="utf-8"))
    cfg.update(overrides)
    cfg = {k: v for k, v in cfg.items() if v is not None}
    path = directory / f"pricing_{pays}.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


@pytest.fixture
def cfg_dir(tmp_path):
    write_cfg(tmp_path)
    return tmp_path


def price(distance=0.0, duree=0.0, pays="tn", directory=None) -> PriceEstimate:
    return estimate_price(distance, duree, pays, config_dir=directory)


# ------------------------------------------------------------------ tarif : formule


def test_price_follows_formula_with_real_file_values():
    cfg = load_pricing("tn")
    est = estimate_price(5, 10, "tn")
    assert est.price == cfg.pickup_fee + cfg.price_per_km * 5 + cfg.price_per_minute * 10


def test_exact_integer_examples(tmp_path):
    write_cfg(tmp_path, pickup_fee=1000, price_per_km=700, price_per_minute=100)
    assert price(0, 0, directory=tmp_path).price == 1000
    assert price(3, 0, directory=tmp_path).price == 3100
    assert price(0, 7, directory=tmp_path).price == 1700
    assert price(3, 7, directory=tmp_path).price == 3800


def test_price_is_int_not_float(cfg_dir):
    est = price(2.5, 3.5, directory=cfg_dir)
    assert type(est.price) is int
    assert type(est.assistance_premium) is int
    assert type(est.price_millimes) is int


def test_decimal_exactness_no_float_drift(tmp_path):
    # 0,1 + 0,2 ≠ 0,3 en flottant ; ici 10 millimes/km × 0,3 km doit faire exactement 3.
    write_cfg(tmp_path, pickup_fee=0, price_per_km=10, price_per_minute=0)
    assert price(0.3, 0, directory=tmp_path).price == 3
    write_cfg(tmp_path, pickup_fee=0, price_per_km=1000, price_per_minute=0)
    assert price(1.1, 0, directory=tmp_path).price == 1100  # 1.1 * 1000 = 1100.0000000000002 en flottant


@pytest.mark.parametrize(
    ("distance", "expected"),
    [(0.0004, 0), (0.0005, 1), (0.0006, 1), (0.0014, 1), (0.0015, 2), (0.0025, 3)],
)
def test_rounding_is_half_up_once_on_total(tmp_path, distance, expected):
    write_cfg(tmp_path, pickup_fee=0, price_per_km=1000, price_per_minute=0)
    assert price(distance, 0, directory=tmp_path).price == expected


@pytest.mark.parametrize(("distance", "expected"), [(0.0045, 5), (0.0055, 6), (0.0095, 10), (0.0195, 20)])
def test_float_inputs_are_read_as_their_decimal_text(tmp_path, distance, expected):
    # Decimal(0.0045) vaut 0,00449999… (représentation binaire) et donnerait 4 ; l'utilisateur a écrit 0,0045 -> 5.
    write_cfg(tmp_path, pickup_fee=0, price_per_km=1000, price_per_minute=0)
    assert price(distance, 0, directory=tmp_path).price == expected


def test_rounding_applies_to_total_not_to_each_term(tmp_path):
    # 0,4 + 0,4 = 0,8 -> 1 (arrondi sur le total) ; arrondir chaque terme donnerait 0 + 0 = 0.
    write_cfg(tmp_path, pickup_fee=0, price_per_km=1000, price_per_minute=1000)
    assert price(0.0004, 0.0004, directory=tmp_path).price == 1


def test_integer_and_float_inputs_agree(cfg_dir):
    assert price(5, 10, directory=cfg_dir) == price(5.0, 10.0, directory=cfg_dir)


def test_price_monotonic_in_distance_and_duration(cfg_dir):
    base = price(5, 10, directory=cfg_dir).price
    assert price(6, 10, directory=cfg_dir).price > base
    assert price(5, 11, directory=cfg_dir).price > base


def test_zero_trip_costs_only_pickup_fee(cfg_dir):
    assert price(0, 0, directory=cfg_dir).price == load_pricing("tn", cfg_dir).pickup_fee


# ------------------------------------------------------------------ tarif : suit la configuration


@pytest.mark.parametrize(
    ("key", "old", "new"),
    [("pickup_fee", 500, 900), ("price_per_km", 800, 1100), ("price_per_minute", 150, 400)],
)
def test_changing_a_value_in_the_file_changes_the_price(tmp_path, key, old, new):
    path = write_cfg(tmp_path)
    before = estimate_price(4, 9, "tn", config_dir=tmp_path).price
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg[key] == old
    cfg[key] = new
    path.write_text(json.dumps(cfg), encoding="utf-8")  # même fichier, modifié : pas de cache
    after = estimate_price(4, 9, "tn", config_dir=tmp_path).price
    assert after != before
    delta = {"pickup_fee": 1, "price_per_km": 4, "price_per_minute": 9}[key]
    assert after - before == (new - old) * delta


def test_default_directory_is_the_real_config_file():
    assert CONFIG_DIR == Path(pricing.__file__).resolve().parents[2] / "config"
    assert TN_FILE.is_file()
    assert estimate_price(1, 1, "tn") == estimate_price(1, 1, "tn", config_dir=CONFIG_DIR)


def test_second_country_uses_its_own_file(tmp_path):
    write_cfg(tmp_path, "tn")
    write_cfg(tmp_path, "fr", country="FR", currency="EUR", pickup_fee=250, price_per_km=120, price_per_minute=40)
    tn = price(5, 10, "tn", tmp_path)
    fr = price(5, 10, "fr", tmp_path)
    assert (tn.price, tn.currency) != (fr.price, fr.currency)
    assert fr.price == 250 + 120 * 5 + 40 * 10
    assert fr.currency == "EUR"


def test_country_code_is_case_insensitive(cfg_dir):
    assert price(2, 3, "TN", cfg_dir) == price(2, 3, "tn", cfg_dir) == price(2, 3, "Tn", cfg_dir)


# ------------------------------------------------------------------ prime d'assistance


def test_premium_comes_from_config_in_its_own_field(tmp_path):
    write_cfg(tmp_path, assistance_premium=777)
    assert price(5, 10, directory=tmp_path).assistance_premium == 777


def test_premium_never_changes_the_price_paid(tmp_path):
    write_cfg(tmp_path, assistance_premium=0)
    without = price(5, 10, directory=tmp_path)
    write_cfg(tmp_path, assistance_premium=99_999)
    with_big = price(5, 10, directory=tmp_path)
    assert with_big.price == without.price
    assert with_big.assistance_premium != without.assistance_premium


def test_premium_is_not_included_in_price_for_real_file():
    cfg = load_pricing("tn")
    assert cfg.assistance_premium > 0
    est = estimate_price(5, 10, "tn")
    assert est.price == cfg.pickup_fee + cfg.price_per_km * 5 + cfg.price_per_minute * 10
    assert est.price != est.price + est.assistance_premium


def test_premium_is_also_independent_of_distance(cfg_dir):
    assert price(1, 1, directory=cfg_dir).assistance_premium == price(50, 90, directory=cfg_dir).assistance_premium


# ------------------------------------------------------------------ signalement « à confirmer »


def test_tunisia_file_is_flagged_unconfirmed():
    raw = json.loads(TN_FILE.read_text(encoding="utf-8"))
    assert raw["confirmed"] is False
    assert "CONFIRMER" in raw["notes"].upper()
    assert estimate_price(1, 1, "tn").confirmed is False


def test_confirmed_flag_is_propagated(tmp_path):
    write_cfg(tmp_path, confirmed=True)
    assert price(1, 1, directory=tmp_path).confirmed is True
    write_cfg(tmp_path, confirmed=False)
    assert price(1, 1, directory=tmp_path).confirmed is False


def test_price_millimes_only_for_tnd(tmp_path):
    write_cfg(tmp_path)
    assert price(1, 1, directory=tmp_path).price_millimes == price(1, 1, directory=tmp_path).price
    write_cfg(tmp_path, "fr", country="FR", currency="EUR")
    with pytest.raises(PricingError):
        _ = price(1, 1, "fr", tmp_path).price_millimes


def test_estimate_is_frozen(cfg_dir):
    est = price(1, 1, directory=cfg_dir)
    with pytest.raises(dataclasses.FrozenInstanceError):
        est.price = 0  # type: ignore[misc]


# ------------------------------------------------------------------ tarif : erreurs


@pytest.mark.parametrize("pays", ["xx", "zz"])
def test_unknown_country_has_no_hidden_default(cfg_dir, pays):
    with pytest.raises(PricingError):
        price(1, 1, pays, cfg_dir)


@pytest.mark.parametrize("pays", ["../tn", "..", "t", "tnn", "", "t/", "tn\n", " tn", "t.", "1a", None, 12])
def test_invalid_country_code_rejected(cfg_dir, pays):
    with pytest.raises(PricingError):
        price(1, 1, pays, cfg_dir)  # type: ignore[arg-type]


def test_path_traversal_cannot_reach_other_files(tmp_path):
    inner = tmp_path / "inner"
    inner.mkdir()
    write_cfg(tmp_path, "ab")  # fichier valide HORS du dossier de config
    with pytest.raises(PricingError):
        price(1, 1, "../ab", inner)  # type: ignore[arg-type]


@pytest.mark.parametrize("pays", ["..", "a.", ".a", "a_", "a-", "a/", "/a"])
def test_country_guard_holds_even_if_a_matching_file_exists(tmp_path, pays):
    # Le fichier existe ET sa clé country concorde : seul le contrôle du code pays doit l'arrêter.
    cfg = json.loads(TN_FILE.read_text(encoding="utf-8"))
    cfg["country"] = pays
    target = tmp_path / f"pricing_{pays}.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(cfg), encoding="utf-8")
    except OSError:
        pytest.skip("nom de fichier impossible sur ce système")
    with pytest.raises(PricingError, match="code pays"):
        price(1, 1, pays, tmp_path)


def test_country_guard_blocks_embedded_traversal(tmp_path):
    # « x/../ab » contient un code valide (« ab ») : une recherche non ancrée le laisserait passer.
    inner = tmp_path / "inner"
    (inner / "pricing_x").mkdir(parents=True)
    cfg = json.loads(TN_FILE.read_text(encoding="utf-8"))
    cfg["country"] = "x/../ab"
    (inner / "ab.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(PricingError, match="code pays"):
        price(1, 1, "x/../ab", inner)


def test_country_in_file_must_match_requested_country(tmp_path):
    shutil.copy(TN_FILE, tmp_path / "pricing_fr.json")  # le fichier dit « TN »
    with pytest.raises(PricingError):
        price(1, 1, "fr", tmp_path)


@pytest.mark.parametrize("key", ["country", "currency", "pickup_fee", "price_per_km", "price_per_minute", "assistance_premium", "confirmed"])
def test_missing_key_rejected(tmp_path, key):
    cfg = json.loads(TN_FILE.read_text(encoding="utf-8"))
    del cfg[key]
    (tmp_path / "pricing_tn.json").write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(PricingError, match=key):
        price(1, 1, directory=tmp_path)


def test_optional_keys_may_be_absent(tmp_path):
    cfg = json.loads(TN_FILE.read_text(encoding="utf-8"))
    del cfg["source"], cfg["notes"]
    (tmp_path / "pricing_tn.json").write_text(json.dumps(cfg), encoding="utf-8")
    assert price(1, 1, directory=tmp_path).price > 0


def test_unknown_key_rejected_typo_protection(tmp_path):
    write_cfg(tmp_path, price_per_kilometre=5)
    with pytest.raises(PricingError, match="price_per_kilometre"):
        price(1, 1, directory=tmp_path)


@pytest.mark.parametrize("key", ["pickup_fee", "price_per_km", "price_per_minute", "assistance_premium"])
@pytest.mark.parametrize("bad", [-1, 1.5, 800.0, "800", True, None, [1]])
def test_invalid_amount_rejected(tmp_path, key, bad):
    path = write_cfg(tmp_path)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg[key] = bad
    path.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(PricingError, match=key):
        price(1, 1, directory=tmp_path)


def test_zero_amounts_are_allowed(tmp_path):
    write_cfg(tmp_path, pickup_fee=0, price_per_km=0, price_per_minute=0, assistance_premium=0)
    est = price(5, 5, directory=tmp_path)
    assert (est.price, est.assistance_premium) == (0, 0)


@pytest.mark.parametrize("bad", ["tnd", "TN", "TNDD", "", 5])
def test_invalid_currency_rejected(tmp_path, bad):
    write_cfg(tmp_path, currency=bad)
    with pytest.raises(PricingError):
        price(1, 1, directory=tmp_path)


@pytest.mark.parametrize("bad", ["false", 0, 1, None])
def test_confirmed_must_be_boolean(tmp_path, bad):
    path = write_cfg(tmp_path)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["confirmed"] = bad
    path.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(PricingError, match="confirmed"):
        price(1, 1, directory=tmp_path)


@pytest.mark.parametrize("key", ["source", "notes"])
def test_optional_text_must_be_text(tmp_path, key):
    write_cfg(tmp_path, **{key: 12})
    with pytest.raises(PricingError, match=key):
        price(1, 1, directory=tmp_path)


@pytest.mark.parametrize("content", ["", "{", "[]", "null", '"tn"', "42"])
def test_broken_or_non_object_file_rejected(tmp_path, content):
    (tmp_path / "pricing_tn.json").write_text(content, encoding="utf-8")
    with pytest.raises(PricingError):
        price(1, 1, directory=tmp_path)


def test_directory_instead_of_file_is_a_pricing_error(tmp_path):
    (tmp_path / "pricing_tn.json").mkdir()
    with pytest.raises(PricingError):
        price(1, 1, directory=tmp_path)


def test_pricing_error_is_a_value_error():
    assert issubclass(PricingError, ValueError)


@pytest.mark.parametrize("bad", [-1, -0.001, float("nan"), float("inf"), float("-inf"), True, "5", None])
def test_invalid_distance_rejected(cfg_dir, bad):
    with pytest.raises(ValueError, match="distance_km"):
        price(bad, 1, directory=cfg_dir)


@pytest.mark.parametrize("bad", [-1, -0.001, float("nan"), float("inf"), float("-inf"), True, "5", None])
def test_invalid_duration_rejected(cfg_dir, bad):
    with pytest.raises(ValueError, match="duree_min"):
        price(1, bad, directory=cfg_dir)


def test_invalid_input_is_checked_before_config_is_read(tmp_path):
    # Même sans fichier de configuration, une entrée invalide donne une ValueError « entrée », pas PricingError.
    with pytest.raises(ValueError, match="distance_km") as exc:
        price(-1, 1, "tn", tmp_path)
    assert not isinstance(exc.value, PricingError)


# ------------------------------------------------------------------ aucune règle codée en dur


def _numeric_constants(source_path: Path) -> list[tuple[int, object]]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    ]


def test_pricing_source_has_no_business_number():
    # Seules les valeurs structurelles 0/1/2 sont tolérées (comparaison à zéro, Decimal(1), parents[2]) ;
    # aucun montant, taux ou seuil ne doit être écrit dans le code.
    offenders = [(line, value) for line, value in _numeric_constants(Path(pricing.__file__)) if value not in (0, 1, 2)]
    assert offenders == []


def test_dispatch_source_has_no_selection_threshold():
    import app.core.dispatch as dispatch

    # Dans les fonctions (donc hors coordonnées de la flotte de démo, qui sont de la donnée) : pas de distance
    # maximale ni de poids caché, seules les bornes géographiques (90°/180°) et 0/1/2 structurels existent.
    tree = ast.parse(Path(dispatch.__file__).read_text(encoding="utf-8"))
    values = {
        node.value
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.ClassDef))
        for node in ast.walk(fn)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    }
    assert values <= {0, 1, 2}  # LAT_LIMIT / LON_LIMIT sont des constantes nommées de module, hors fonctions


def test_pricing_module_defines_no_tariff_constant():
    for name in vars(pricing):
        assert not any(word in name.upper() for word in ("PRICE_PER", "PICKUP", "TARIFF", "RATE")) or name in {
            "load_pricing",
            "estimate_price",
            "PricingConfig",
            "PriceEstimate",
            "PricingError",
        } or name.startswith("_")
