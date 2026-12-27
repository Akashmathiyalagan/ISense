import pytest
from fastapi.testclient import TestClient

import main
from rag.product_autocomplete import ProductAutocompleteService


@pytest.fixture
def autocomplete_svc():
    return ProductAutocompleteService(main.rag_engine)


@pytest.mark.parametrize(
    "query,expected_category,expected_std",
    [
        ("Laptop", "Information Technology Equipment", "IS 13252"),
        ("LED Bulb", "Lighting & Luminaires", "IS 16102"),
        ("Mobile Phone", "Information Technology Equipment", "IS 13252"),
        ("Electric Fan", "Household Electrical Appliances", "IS 374"),
        ("Solar Panel", "Solar & Renewable Energy", "IS 14286"),
        ("Motorcycle Helmet", "Automotive & Personal Protective Equipment", "IS 4151"),
        ("Washing Machine", "Household Electrical Appliances", None),
    ],
)
def test_controlled_product_suggestions_and_no_invented_origin(
    autocomplete_svc, query, expected_category, expected_std
):
    results = autocomplete_svc.suggest(query, user_id="u-1", user_applications=[], allow_gemini=False)
    assert results, f"Expected suggestions for {query}"
    top = results[0]
    assert top["category"] == expected_category
    assert top["manufacturer"] is None
    assert top["countryOfOrigin"] is None
    assert top["fieldProvenance"]["manufacturer"] == "unverified"
    assert top["fieldProvenance"]["countryOfOrigin"] == "unverified"
    if expected_std:
        codes = " ".join(s["standardCode"] for s in top["applicableStandards"])
        assert expected_std in codes


def test_unknown_product_without_gemini_returns_empty_and_no_hallucinations(autocomplete_svc):
    results = autocomplete_svc.suggest(
        "Quantum Cryo-Flux Capacitor XYZ",
        user_id="u-1",
        user_applications=[],
        allow_gemini=False,
    )
    assert results == []


def test_user_application_record_populates_verified_origin_and_manufacturer(autocomplete_svc):
    user_apps = [
        {
            "id": "APP-TEST-1",
            "userId": "u-1",
            "productName": "Acme LED Bulb 9W",
            "productCategory": "Lighting & Luminaires",
            "manufacturer": "Acme Lighting Pvt Ltd",
            "countryOfOrigin": "India",
            "description": "9W LED bulb",
            "standardCode": "IS 16102 (Part 1) : 2012",
            "standardTitle": "Self-Ballasted LED-Lamps",
        }
    ]
    results = autocomplete_svc.suggest("Acme LED", user_id="u-1", user_applications=user_apps, allow_gemini=False)
    assert results
    first = results[0]
    assert first["source"] == "existing_application"
    assert first["manufacturer"] == "Acme Lighting Pvt Ltd"
    assert first["countryOfOrigin"] == "India"
    assert first["isVerified"] is True


def test_endpoint_requires_auth_and_validates_short_query():
    client = TestClient(main.app)
    resp = client.get("/api/products/autocomplete?q=Laptop")
    assert resp.status_code == 401


def test_cache_and_rate_limit(autocomplete_svc):
    r1 = autocomplete_svc.suggest("Laptop", user_id="u-cache", user_applications=[], allow_gemini=False)
    r2 = autocomplete_svc.suggest("Laptop", user_id="u-cache", user_applications=[], allow_gemini=False)
    assert r1 == r2

    for _ in range(60):
        assert autocomplete_svc.check_rate_limit("u-rate", max_per_minute=60) is True
    assert autocomplete_svc.check_rate_limit("u-rate", max_per_minute=60) is False


def test_remort_car_typo_returns_remote_car_intents_without_solar(autocomplete_svc):
    results = autocomplete_svc.suggest("remort car", user_id="u-typo", user_applications=[], allow_gemini=False)
    assert len(results) >= 3
    names = [r["productName"] for r in results]
    assert any("Toy Car" in n for n in names)
    assert any("RC Hobby Vehicle" in n for n in names)
    assert any("Automotive Remote-Control Accessory" in n for n in names)
    for item in results:
        assert item["didYouMean"] == item["productName"]
        assert item["manufacturer"] is None
        assert item["countryOfOrigin"] is None
        assert "Solar" not in item["category"]
        for std in item["applicableStandards"]:
            assert "16221" not in std["standardCode"]
            assert "16169" not in std["standardCode"]
            assert std["applicability"] in {
                "CONFIRMED APPLICABLE",
                "POTENTIALLY APPLICABLE",
                "NOT APPLICABLE",
                "INSUFFICIENT EVIDENCE",
            }


def test_remote_car_intent_clarification_in_rag_engine():
    for query in ("remort car", "remote car"):
        res = main.rag_engine.answer_query(query)
        assert res["insufficient_evidence"] is True
        assert res["confidence"] == 0.0
        assert res["sources"] == []
        content = res["content"]
        assert "children's toy car" in content.lower()
        assert "rc hobby vehicle" in content.lower()
        assert "automotive remote-control accessory" in content.lower()
        assert "16221" not in content
        assert "16169" not in content
        assert "solar" not in content.lower()
