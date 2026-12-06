"""Verification suite for CS 499 Grazioso Salvare project.

Covers:
1. Original baseline preservation & credential hygiene
2. Environment-based configuration
3. CRUD methods & return types
4. Query, document, update, and date validation (NoSQL injection protection)
5. Dual-type AAC datetime filtering (BSON datetime + ISO/AAC strings)
6. ESR compound indexing & explain("executionStats") parsing
7. Server-side aggregation pipelines ($match, $group, $sort, $limit, $facet)
8. Standalone dashboard import, layout/HTTP 200, callbacks, and error states
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import mongomock
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import animal_shelter
from animal_shelter import (
    RESCUE_CRITERIA,
    AnimalShelter,
    ValidationError,
    build_rescue_query,
)
import dashboard


# Sample AAC-like fixtures (mixed native datetime + string datetime formats)

def _sample_aac_records() -> list[dict]:
    return [
        # Water rescue candidate (native BSON datetime, inside 2019-04..2019-07)
        {
            "animal_id": "A700001",
            "name": "Bella",
            "animal_type": "Dog",
            "breed": "Labrador Retriever Mix",
            "color": "Yellow",
            "sex_upon_outcome": "Intact Female",
            "age_upon_outcome_in_weeks": 52.0,
            "outcome_type": "Adoption",
            "datetime": datetime(2019, 4, 15, 10, 30, 0),
            "location_lat": 30.2672,
            "location_long": -97.7431,
        },
        # Water rescue candidate (AAC space-separated string, inside range)
        {
            "animal_id": "A700002",
            "name": "Splash",
            "animal_type": "Dog",
            "breed": "Chesapeake Bay Retriever",
            "color": "Brown",
            "sex_upon_outcome": "Intact Female",
            "age_upon_outcome_in_weeks": 80.0,
            "outcome_type": "Transfer",
            "datetime": "2019-05-10 14:15:00",
            "location_lat": 30.30,
            "location_long": -97.70,
        },
        # Water rescue candidate (ISO-T string, outside 2019-04..2019-07 range)
        {
            "animal_id": "A700003",
            "name": "River",
            "animal_type": "Dog",
            "breed": "Newfoundland",
            "color": "Black",
            "sex_upon_outcome": "Intact Female",
            "age_upon_outcome_in_weeks": 104.0,
            "outcome_type": "Adoption",
            "datetime": "2020-01-20T09:00:00",
            "location_lat": 30.40,
            "location_long": -97.65,
        },
        # Mountain rescue candidate (ISO-T string, inside range)
        {
            "animal_id": "A700004",
            "name": "Rex",
            "animal_type": "Dog",
            "breed": "German Shepherd",
            "color": "Black/Tan",
            "sex_upon_outcome": "Intact Male",
            "age_upon_outcome_in_weeks": 100.0,
            "outcome_type": "Adoption",
            "datetime": "2019-06-15T14:30:00",
            "location_lat": 30.50,
            "location_long": -97.60,
        },
        # Disaster tracking only (Bloodhound, age 220 > 156 so not Mountain)
        {
            "animal_id": "A700005",
            "name": "Tracker",
            "animal_type": "Dog",
            "breed": "Bloodhound",
            "color": "Red/Black",
            "sex_upon_outcome": "Intact Male",
            "age_upon_outcome_in_weeks": 220.0,
            "outcome_type": "Return to Owner",
            "datetime": "2019-04-11 09:00:00",
            "location_lat": 30.60,
            "location_long": -97.55,
        },
        # Non-matching cat record (mixed string date)
        {
            "animal_id": "A700006",
            "name": "Whiskers",
            "animal_type": "Cat",
            "breed": "Domestic Shorthair Mix",
            "color": "Tabby",
            "sex_upon_outcome": "Neutered Male",
            "age_upon_outcome_in_weeks": 40.0,
            "outcome_type": "Adoption",
            "datetime": datetime(2019, 6, 1, 12, 0, 0),
            "location_lat": None,
            "location_long": None,
        },
    ]


@pytest.fixture
def mock_shelter() -> AnimalShelter:
    client = mongomock.MongoClient()
    shelter = AnimalShelter(
        db_name="aac",
        collection_name="animals",
        client=client,
    )
    shelter.collection.insert_many(_sample_aac_records())
    return shelter


@pytest.fixture
def empty_shelter() -> AnimalShelter:
    client = mongomock.MongoClient()
    return AnimalShelter(db_name="aac", collection_name="animals", client=client)


# Baseline preservation & credential hygiene

def test_original_baseline_preserved() -> None:
    original_dir = PROJECT_ROOT / "original"
    expected_files = [
        "animal_shelter.py",
        "ProjectTwoDashboard.ipynb",
        "Grazioso Salvare Logo.png",
        "README.md",
    ]
    assert original_dir.is_dir()
    for name in expected_files:
        assert (original_dir / name).is_file(), f"Missing original/{name}"
    assert (PROJECT_ROOT / "Grazioso Salvare Logo.png").is_file()


def test_no_hardcoded_credentials() -> None:
    for filename in ("animal_shelter.py", "dashboard.py", ".env.example"):
        content = (PROJECT_ROOT / filename).read_text(encoding="utf-8")
        assert "SNHUpassword" not in content
        assert "aacuser" not in content


# Environment-based configuration

def test_env_var_configuration_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONGO_HOST", "db.example.local")
    monkeypatch.setenv("MONGO_PORT", "27018")
    monkeypatch.setenv("MONGO_DB", "aac_custom")
    monkeypatch.setenv("MONGO_COLLECTION", "rescue_dogs")
    monkeypatch.delenv("MONGO_URI", raising=False)
    monkeypatch.delenv("MONGO_USER", raising=False)
    monkeypatch.delenv("MONGO_PASS", raising=False)

    captured_kwargs: dict = {}

    class DummyClient:
        def __init__(self, *args, **kwargs):
            captured_kwargs["args"] = args
            captured_kwargs["kwargs"] = kwargs

        def __getitem__(self, name):
            return { "rescue_dogs": f"collection:{name}" }

        def close(self):
            pass

    monkeypatch.setattr(animal_shelter, "MongoClient", DummyClient)
    shelter = AnimalShelter()
    assert captured_kwargs["kwargs"]["host"] == "db.example.local"
    assert captured_kwargs["kwargs"]["port"] == 27018
    assert shelter.collection == "collection:aac_custom"


def test_env_uri_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONGO_URI", "mongodb://localhost:27099/aac_uri")
    captured: dict = {}

    class DummyClient:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

        def __getitem__(self, name):
            return {"animals": f"db:{name}"}

        def close(self):
            pass

    monkeypatch.setattr(animal_shelter, "MongoClient", DummyClient)
    shelter = AnimalShelter(db_name="aac_uri")
    assert captured["args"] == ("mongodb://localhost:27099/aac_uri",)
    assert shelter.collection == "db:aac_uri"


# CRUD operations

def test_crud_round_trip(empty_shelter: AnimalShelter) -> None:
    doc = {
        "animal_id": "A999001",
        "name": "Scout",
        "animal_type": "Dog",
        "breed": "Labrador Retriever Mix",
        "sex_upon_outcome": "Intact Female",
        "age_upon_outcome_in_weeks": 40.0,
    }
    assert empty_shelter.create(doc) is True
    assert empty_shelter.create(None) is False

    found = empty_shelter.read({"animal_id": "A999001"})
    assert isinstance(found, list)
    assert len(found) == 1
    assert found[0]["name"] == "Scout"

    modified = empty_shelter.update(
        {"animal_id": "A999001"}, {"outcome_type": "Adoption"}
    )
    assert modified == 1
    assert empty_shelter.read({"animal_id": "A999001"})[0]["outcome_type"] == "Adoption"

    deleted = empty_shelter.delete({"animal_id": "A999001"})
    assert deleted == 1
    assert empty_shelter.read({"animal_id": "A999001"}) == []
    assert empty_shelter.delete(None) == 0


# Input & query validation

@pytest.mark.parametrize(
    "bad_query",
    [
        {"$where": "this.age > 10"},
        {"$function": {"body": "function(){return true;}", "args": [], "lang": "js"}},
        {"$out": "stolen"},
        {"$merge": {"into": "stolen"}},
        {"$and": [{"animal_type": "Dog"}, {"$where": "sleep(100)"}]},
        {"$or": [{"breed": {"$ne": "Cat"}}, {"$expr": {"$eq": [1, 1]}}]},
        "not-a-dict",
        ["not", "a", "dict"],
    ],
)
def test_validation_rejects_unsafe_queries(
    mock_shelter: AnimalShelter, bad_query
) -> None:
    with pytest.raises(ValidationError):
        mock_shelter.read(bad_query)


def test_validation_rejects_unsafe_payloads_and_empty_writes(
    mock_shelter: AnimalShelter,
) -> None:
    with pytest.raises(ValidationError):
        mock_shelter.create({"$set": {"admin": True}})

    with pytest.raises(ValidationError):
        mock_shelter.update({"animal_id": "A700001"}, {"$unset": {"breed": ""}})

    with pytest.raises(ValidationError):
        mock_shelter.update({"animal_id": "A700001"}, {"_id": "new_id"})

    with pytest.raises(ValidationError):
        mock_shelter.update({}, {"name": "Blocked"})

    with pytest.raises(ValidationError):
        mock_shelter.delete({})

    with pytest.raises(ValidationError):
        build_rescue_query("invalid_category")

    with pytest.raises(ValidationError):
        build_rescue_query("water", start_date="2020-05-10", end_date="2020-01-01")

    with pytest.raises(ValidationError):
        build_rescue_query("water", start_date="not-a-date")

    with pytest.raises(ValidationError):
        mock_shelter.get_top_breeds(limit=0)


# Mixed AAC datetime filtering (BSON Date + string timestamps)

def test_mixed_aac_datetime_filtering(mock_shelter: AnimalShelter) -> None:
    # 2019-04-01 through 2019-06-30 should include:
    # - A700001 (Water, BSON datetime 2019-04-15)
    # - A700002 (Water, string "2019-05-10 14:15:00")
    # - A700004 (Mountain, string "2019-06-15T14:30:00")
    # - A700005 (Disaster, string "2019-04-11 09:00:00")
    # - A700006 (Cat, BSON datetime 2019-06-01)
    # and exclude A700003 (Water, "2020-01-20T09:00:00")
    water_q = build_rescue_query(
        "water", start_date="2019-04-01", end_date="2019-06-30"
    )
    water_rows = mock_shelter.read(water_q)
    ids = {r["animal_id"] for r in water_rows}
    assert ids == {"A700001", "A700002"}

    counts = mock_shelter.get_rescue_category_counts(
        start_date="2019-04-01", end_date="2019-06-30"
    )
    assert counts == {"total": 5, "water": 2, "mountain": 1, "disaster": 2}

    top_water = mock_shelter.get_top_breeds(
        rescue_type="water", start_date="2019-04-01", end_date="2019-06-30"
    )
    assert len(top_water) == 2
    assert {b["breed"] for b in top_water} == {
        "Labrador Retriever Mix",
        "Chesapeake Bay Retriever",
    }

    summary = mock_shelter.get_rescue_summary(
        rescue_type="water", start_date="2019-04-01", end_date="2019-06-30"
    )
    assert summary["overview"]["total_count"] == 2
    assert summary["overview"]["distinct_breed_count"] == 2


# Indexing & explain("executionStats")

def test_ensure_indexes_idempotent(mock_shelter: AnimalShelter) -> None:
    first = mock_shelter.ensure_indexes()
    second = mock_shelter.ensure_indexes()
    expected = {
        "idx_rescue_esr",
        "idx_rescue_datetime",
        "idx_datetime_breed",
        "idx_animal_id",
    }
    assert set(first) == expected
    assert set(second) == expected

    info = mock_shelter.collection.index_information()
    for name in expected:
        assert name in info
    assert info["idx_animal_id"].get("unique", False) is False


def test_explain_query_ixscan_vs_collscan(mock_shelter: AnimalShelter) -> None:
    ixscan_payload = {
        "queryPlanner": {
            "winningPlan": {
                "stage": "FETCH",
                "inputStage": {
                    "stage": "IXSCAN",
                    "indexName": "idx_rescue_esr",
                },
            }
        },
        "executionStats": {
            "executionTimeMillis": 2,
            "totalDocsExamined": 2,
            "totalKeysExamined": 2,
            "nReturned": 2,
        },
    }
    collscan_payload = {
        "queryPlanner": {
            "winningPlan": {
                "stage": "COLLSCAN",
            }
        },
        "executionStats": {
            "executionTimeMillis": 14,
            "totalDocsExamined": 10000,
            "totalKeysExamined": 0,
            "nReturned": 2,
        },
    }

    mock_shelter.database = MagicMock()
    mock_shelter.database.command.return_value = ixscan_payload
    plan_ix = mock_shelter.explain_query(RESCUE_CRITERIA["water"])
    assert plan_ix["winning_stage"] == "FETCH"
    assert plan_ix["index_used"] == "idx_rescue_esr"
    assert plan_ix["is_collection_scan"] is False
    assert plan_ix["total_docs_examined"] == 2
    assert plan_ix["n_returned"] == 2

    mock_shelter.database.command.return_value = collscan_payload
    plan_coll = mock_shelter.explain_query({"color": "Yellow"})
    assert plan_coll["winning_stage"] == "COLLSCAN"
    assert plan_coll["index_used"] is None
    assert plan_coll["is_collection_scan"] is True
    assert plan_coll["total_docs_examined"] == 10000


# Aggregation pipelines (populated & empty)

def test_aggregations_populated_and_empty(
    mock_shelter: AnimalShelter, empty_shelter: AnimalShelter
) -> None:
    all_counts = mock_shelter.get_rescue_category_counts()
    assert all_counts == {"total": 6, "water": 3, "mountain": 1, "disaster": 2}

    bounds = mock_shelter.get_date_bounds()
    assert bounds == {"min_date": "2019-04-11", "max_date": "2020-01-20"}

    empty_counts = empty_shelter.get_rescue_category_counts()
    assert empty_counts == {"total": 0, "water": 0, "mountain": 0, "disaster": 0}
    assert empty_shelter.get_top_breeds() == []
    empty_summary = empty_shelter.get_rescue_summary()
    assert empty_summary["overview"]["total_count"] == 0
    assert empty_summary["top_breeds"] == []
    assert empty_shelter.get_date_bounds() == {"min_date": None, "max_date": None}


# Standalone dashboard app & callbacks

def test_dashboard_creates_and_serves_http_200(mock_shelter: AnimalShelter) -> None:
    assert dashboard.load_logo_base64().startswith("data:image/png;base64,")
    app = dashboard.create_app(shelter=mock_shelter)
    client = app.server.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Grazioso Salvare" in resp.data


def test_dashboard_filters_empty_bounds_and_offline_states(
    mock_shelter: AnimalShelter, empty_shelter: AnimalShelter
) -> None:
    # All 4 rescue filters execute cleanly
    for filter_key in ("water", "mountain", "disaster", "reset"):
        rows, sel, kpis, fig_top, fig_pie, fig_out, banner, badge = (
            dashboard.refresh_dashboard_state(
                shelter=mock_shelter,
                filter_type=filter_key,
                start_date=None,
                end_date=None,
                top_n=10,
            )
        )
        assert isinstance(rows, list)
        assert len(rows) > 0
        assert sel == [0]
        assert len(kpis) == 6
        assert len(fig_top.data) >= 1
        assert len(fig_pie.data) >= 1
        assert len(fig_out.data) >= 1
        assert "MongoDB Connected" in str(badge)

    # Map callback handles valid row, out-of-bounds selected_rows, None coords, empty data
    map_ok = dashboard.build_map_component(rows, [0])
    assert len(map_ok) == 1
    map_oob = dashboard.build_map_component(rows, [999])
    assert len(map_oob) == 1
    map_none_coords = dashboard.build_map_component(
        [{"name": "Whiskers", "breed": "Cat", "location_lat": None, "location_long": float("nan")}],
        [0],
    )
    assert len(map_none_coords) == 1
    map_empty = dashboard.build_map_component([], [])
    assert "Select or filter rescue candidates" in str(map_empty[0])

    # Empty collection state
    rows_e, sel_e, _, _, _, _, banner_e, _ = dashboard.refresh_dashboard_state(
        shelter=empty_shelter,
        filter_type="water",
        start_date=None,
        end_date=None,
        top_n=5,
    )
    assert rows_e == []
    assert sel_e == []
    assert "No animal records match" in str(banner_e)

    # Invalid date range state
    rows_bad, sel_bad, _, _, _, _, banner_bad, _ = dashboard.refresh_dashboard_state(
        shelter=mock_shelter,
        filter_type="water",
        start_date="2020-05-01",
        end_date="2020-01-01",
        top_n=5,
    )
    assert rows_bad == []
    assert sel_bad == []
    assert "Invalid filter input" in str(banner_bad)

    # Simulated DB offline state
    offline_shelter = AnimalShelter(client=mongomock.MongoClient())
    offline_shelter.check_connection = lambda: (False, "Connection refused")
    rows_off, sel_off, _, _, _, _, banner_off, badge_off = (
        dashboard.refresh_dashboard_state(
            shelter=offline_shelter,
            filter_type="reset",
            start_date=None,
            end_date=None,
            top_n=10,
        )
    )
    assert rows_off == []
    assert sel_off == []
    assert "Unable to connect to MongoDB" in str(banner_off)
    assert "Database Unavailable" in str(badge_off)


def test_dashboard_css_theme_spotlight_and_telemetry(
    mock_shelter: AnimalShelter,
) -> None:
    css_path = PROJECT_ROOT / "assets" / "styles.css"
    assert css_path.is_file()

    app = dashboard.create_app(shelter=mock_shelter)
    client = app.server.test_client()
    css_resp = client.get("/assets/styles.css")
    assert css_resp.status_code == 200
    assert b"--brand-crimson" in css_resp.data

    # Light & Dark themes render figures and context markers cleanly
    for theme in ("light", "dark"):
        rows, sel, kpis, fig_top, fig_pie, fig_out, _, _ = (
            dashboard.refresh_dashboard_state(
                shelter=mock_shelter,
                filter_type="water",
                start_date=None,
                end_date=None,
                top_n=5,
                theme=theme,
            )
        )
        assert len(kpis) == 6
        assert fig_top.layout.paper_bgcolor == "rgba(0,0,0,0)"
        assert fig_pie.layout.paper_bgcolor == "rgba(0,0,0,0)"
        assert fig_out.layout.paper_bgcolor == "rgba(0,0,0,0)"

        map_children = dashboard.build_map_component(rows, sel, theme=theme)
        assert len(map_children) == 1

    # Candidate spotlight handles valid, out-of-bounds, and empty states
    spotlight_ok = dashboard.build_candidate_spotlight(rows, [0])
    assert "Bella" in str(spotlight_ok) or "Splash" in str(spotlight_ok)
    spotlight_oob = dashboard.build_candidate_spotlight(rows, [999])
    assert "ID:" in str(spotlight_oob)
    spotlight_empty = dashboard.build_candidate_spotlight([], [])
    assert "No Candidate Selected" in str(spotlight_empty)

    # Query-plan diagnostics panel handles IXSCAN, COLLSCAN, and offline states
    mock_shelter.database = MagicMock()
    mock_shelter.database.command.return_value = {
        "queryPlanner": {
            "winningPlan": {
                "stage": "FETCH",
                "inputStage": {
                    "stage": "IXSCAN",
                    "indexName": "idx_rescue_esr",
                },
            }
        },
        "executionStats": {
            "executionTimeMillis": 1,
            "totalDocsExamined": 3,
            "totalKeysExamined": 3,
            "nReturned": 3,
        },
    }
    panel_online = dashboard.build_query_plan_panel(
        mock_shelter, RESCUE_CRITERIA["water"], True, "water"
    )
    assert "IXSCAN" in str(panel_online)
    assert "idx_rescue_esr" in str(panel_online)

    panel_offline = dashboard.build_query_plan_panel(
        mock_shelter, {}, False, "reset"
    )
    assert "unavailable while MongoDB is offline" in str(panel_offline)
