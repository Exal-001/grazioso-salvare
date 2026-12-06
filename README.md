# Grazioso Salvare Animal Shelter Dashboard

**CS 499 Databases Milestone** (upgraded from CS 340: Client and Server Development)  
**Author:** Shawn Zellner  
**Case Study:** [Grazioso Salvare on exal-001.github.io](https://exal-001.github.io/projects/grazioso-salvare/)  

## Overview

This project upgrades the original CS 340 Grazioso Salvare MongoDB and Plotly Dash application into a modular, secure, indexed, and aggregation-driven application for the CS 499 Databases milestone.

### Key Improvements Over the Original Baseline

1. **Preserved Original Files (`original/`):**
   - The original CS 340 submission files (`animal_shelter.py`, `ProjectTwoDashboard.ipynb`, `README.md`, and `Grazioso Salvare Logo.png`) remain untouched inside `original/` for comparison and submission.
2. **Environment-Based Configuration:**
   - Removed hardcoded credentials (`aacuser` / `SNHUpassword`) from dashboard code.
   - `AnimalShelter` reads `MONGO_URI`, `MONGO_HOST`, `MONGO_PORT`, `MONGO_DB`, `MONGO_COLLECTION`, `MONGO_USER`, `MONGO_PASS`, `MONGO_AUTH_SOURCE`, and `MONGO_TIMEOUT_MS` from environment variables or a local `.env` file, passing credentials as `MongoClient` keyword arguments and redacting passwords in error messages.
3. **Input & Query Validation (`ValidationError`):**
   - `validate_query()` checks filters against an allow-list of safe read operators (`$eq`, `$ne`, `$gt`, `$gte`, `$lt`, `$lte`, `$in`, `$nin`, `$and`, `$or`, `$nor`, `$not`, `$exists`, `$type`, `$regex`, `$options`), limits nesting depth (`MAX_QUERY_DEPTH = 6`) and regex length (`MAX_REGEX_LEN = 128`), and rejects `$where`, `$function`, `$accumulator`, `$eval`, `$expr`, `$out`, `$merge`, `$lookup`, and `$unionWith`.
   - `validate_document()` and `validate_update_payload()` block `$`-prefixed key smuggling and `_id` updates.
   - `update()` and `delete()` require a non-empty filter unless `allow_empty_query=True` is explicitly passed.
4. **ESR Compound Indexing & Query Plan Inspection:**
   - `ensure_indexes()` creates four named indexes following the Equality, Sort, Range (ESR) pattern:
     - `idx_rescue_esr`: `(animal_type, sex_upon_outcome, breed, age_upon_outcome_in_weeks)`
     - `idx_rescue_datetime`: `(animal_type, sex_upon_outcome, datetime DESC, breed)`
     - `idx_datetime_breed`: `(datetime DESC, breed)`
     - `idx_animal_id`: `(animal_id)` (non-unique, since Austin Animal Center records can contain multiple outcomes for the same `animal_id`)
   - `explain_query(query, verbosity="executionStats")` reports the winning plan stage (`IXSCAN` vs. `COLLSCAN`), index name, documents examined, keys examined, documents returned, and execution time.
5. **Server-Side Aggregation Pipelines:**
   - `get_top_breeds()` (`$match`, `$group`, `$sort`, `$limit`, `$project`)
   - `get_rescue_category_counts()` (`$match` and `$facet` across total, water, mountain, and disaster counts in one query)
   - `get_rescue_summary()` (`$match` and `$facet` returning summary stats, top breeds, outcome breakdown, sex breakdown, and animal-type breakdown)
   - `get_date_bounds()` (earliest and latest outcome dates across mixed Date/string records)
6. **Mixed AAC `datetime` Format Support:**
   - Depending on how Austin Animal Center CSV/JSON files are imported, `datetime` may be stored as native BSON `Date` objects or as strings (such as `"2019-04-11 09:00:00"` or `"2019-04-11T09:00:00Z"`).
   - `build_date_range_filter()` matches both native BSON `date` and ISO/AAC `string` representations so date-range `$match` filters do not silently return zero rows. When passing date strings to `AnimalShelter`, use `YYYY-MM-DD` or ISO-8601 format.
7. **Standalone Responsive Dashboard (`dashboard.py` & `assets/styles.css`):**
   - Replaces `JupyterDash` with a standalone `dash.Dash` app (`create_app()`) and external CSS (`assets/styles.css`) supporting Light/Dark themes and responsive layouts across desktop, tablet, and mobile viewports.
   - Pairs an interactive `DataTable` roster with a Candidate Dossier card, an OpenStreetMap Leaflet map (`dash_leaflet`), three aggregation-backed Plotly charts, date presets (`2018-2019` / `Clear Dates`), graceful offline/empty error banners, and a collapsible Database Diagnostics drawer (`explain_query`).

## Repository Structure

```text
CS-340-main/
├── animal_shelter.py          # PyMongo data access layer (validation, indexes, aggregations)
├── dashboard.py               # Standalone Plotly Dash application
├── assets/
│   └── styles.css             # Light/Dark CSS theme and responsive layout rules
├── Grazioso Salvare Logo.png  # Logo displayed in the dashboard header
├── .env.example               # Environment variable template (no real credentials)
├── .gitignore                 # Ignores .env, caches, virtualenvs
├── requirements.txt           # Python dependencies
├── README.md                  # Project documentation
├── LICENSE                    # Repository license
├── tests/
│   └── test_project.py        # Automated test suite
└── original/                  # Untouched CS 340 baseline files
    ├── animal_shelter.py
    ├── ProjectTwoDashboard.ipynb
    ├── Grazioso Salvare Logo.png
    └── README.md
```

## Setup & Running Locally

### 1. Install Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables

```bash
cp .env.example .env
```

Update `.env` if your MongoDB server uses a non-default host, port, or credentials (the default values target local MongoDB on `localhost:27017` using `aac.animals`).

### 3. Import the Austin Animal Center Dataset (Optional)

```bash
mongoimport --db aac --collection animals --type csv --headerline --file aac_shelter_outcomes.csv
```

### 4. Run the Dashboard

```bash
python3 dashboard.py
```

By default the app runs at `http://127.0.0.1:8050` (configurable via `DASH_HOST`, `DASH_PORT`, and `DASH_DEBUG` in `.env`).

## Verifying Indexes & Query Plans

```python
from animal_shelter import AnimalShelter, RESCUE_CRITERIA

shelter = AnimalShelter()
print("Indexes:", shelter.ensure_indexes())

plan = shelter.explain_query(RESCUE_CRITERIA["water"], verbosity="executionStats")
print("Winning stage:", plan["winning_stage"])
print("Index used:", plan["index_used"])
print("Collection scan?:", plan["is_collection_scan"])
print("Docs examined vs returned:", plan["total_docs_examined"], plan["n_returned"])
```

## Running Tests

Install `pytest` and `mongomock` (listed in `requirements.txt`), then run:

```bash
pytest -v tests/test_project.py
```

## Background & CS 340 Reflection

### Writing Maintainable and Adaptable Code
Writing code that is readable and maintainable requires a commitment to modularity and the separation of concerns. In the first stage of this project, I developed a Python CRUD module (`animal_shelter.py`) to handle all interactions with MongoDB using the PyMongo driver. Extending that module for CS 499 reinforced the value of keeping database logic isolated: adding query validation, ESR compound indexes, and aggregation pipelines in `AnimalShelter` supports both `dashboard.py` and standalone scripts without duplicating backend queries.

### My Approach as a Computer Scientist
Approaching a problem as a computer scientist means looking beyond immediate functionality to data integrity, security, and performance at scale. Moving `$match`, `$group`, `$facet`, `$sort`, and `$limit` work into MongoDB avoids pulling full collections into Python memory, while compound ESR indexes and `.explain("executionStats")` provide concrete proof that rescue queries use index scans (`IXSCAN`) instead of collection scans (`COLLSCAN`).

### Why Computer Science Matters
Computer scientists act as the bridge between raw, unorganized data and meaningful action. For a search-and-rescue training organization like Grazioso Salvare, reliable filtering, geolocation mapping, and breed/outcome summaries automate candidate screening so trainers can focus on preparing rescue dogs.

### Tools Used
- **Database:** MongoDB (NoSQL, ESR Compound Indexes, Aggregation Pipelines)
- **Backend / DAL:** Python 3, PyMongo, python-dotenv
- **Frontend:** Plotly Dash, Dash DataTable, Dash Leaflet, Plotly Graph Objects
- **Testing:** pytest, mongomock
