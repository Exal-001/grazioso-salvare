"""Grazioso Salvare Standalone Rescue Dog Dashboard.

Author: Shawn Zellner
Version: 3.0.0
Date: 2026-11-29
Purpose:
    Standalone Plotly Dash dashboard replacing the original JupyterDash
    notebook. Uses AnimalShelter for MongoDB queries, compound indexing, and
    aggregation charts, paired with an interactive Leaflet map and light/dark
    CSS styling.
"""

from __future__ import annotations

import base64
import math
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dash_leaflet as dl
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, ctx, dash_table, dcc, html

from animal_shelter import (
    RESCUE_LABELS,
    AnimalShelter,
    ValidationError,
    build_rescue_query,
)

# Default Austin, TX coordinates when a record lacks valid geolocation data
DEFAULT_LAT = 30.75
DEFAULT_LON = -97.48
TABLE_MAX_ROWS = 500
MAP_CONTEXT_LIMIT = 50

TABLE_COLUMNS: List[Dict[str, Any]] = [
    {"name": "ID", "id": "animal_id", "type": "text"},
    {"name": "Name", "id": "name", "type": "text"},
    {"name": "Breed", "id": "breed", "type": "text"},
    {"name": "Sex", "id": "sex_upon_outcome", "type": "text"},
    {
        "name": "Age (wks)",
        "id": "age_upon_outcome_in_weeks",
        "type": "numeric",
    },
    {"name": "Outcome", "id": "outcome_type", "type": "text"},
    {"name": "Date", "id": "datetime", "type": "text"},
]

TABLE_PROJECTION: Dict[str, int] = {
    "_id": 0,
    "animal_id": 1,
    "name": 1,
    "animal_type": 1,
    "breed": 1,
    "color": 1,
    "sex_upon_outcome": 1,
    "age_upon_outcome_in_weeks": 1,
    "outcome_type": 1,
    "datetime": 1,
    "location_lat": 1,
    "location_long": 1,
}

# Theme-aware chart color tokens (harmonized with assets/styles.css)
THEME_TOKENS: Dict[str, Dict[str, Any]] = {
    "light": {
        "ink": "#0f172a",
        "muted": "#475569",
        "grid": "#e2e8f0",
        "crimson": "#be123c",
        "navy": "#1e293b",
        "palette": [
            "#be123c",
            "#0369a1",
            "#047857",
            "#b45309",
            "#475569",
            "#7c3aed",
            "#0f766e",
            "#9f1239",
        ],
        "tile_url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "tile_attr": "&copy; OpenStreetMap contributors",
        "marker_dot": "#0369a1",
    },
    "dark": {
        "ink": "#f8fafc",
        "muted": "#cbd5e1",
        "grid": "#334155",
        "crimson": "#fb7185",
        "navy": "#38bdf8",
        "palette": [
            "#fb7185",
            "#38bdf8",
            "#34d399",
            "#fbbf24",
            "#94a3b8",
            "#a78bfa",
            "#2dd4bf",
            "#f43f5e",
        ],
        "tile_url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "tile_attr": "&copy; OpenStreetMap contributors",
        "marker_dot": "#38bdf8",
    },
}


def _theme_cfg(theme: Optional[str]) -> Dict[str, Any]:
    return THEME_TOKENS["dark"] if theme == "dark" else THEME_TOKENS["light"]


def load_logo_base64() -> str:
    """Load Grazioso Salvare Logo.png reliably from root or original/ fallback."""
    base_dir = Path(__file__).resolve().parent
    candidates = [
        base_dir / "Grazioso Salvare Logo.png",
        base_dir / "original" / "Grazioso Salvare Logo.png",
    ]
    for logo_path in candidates:
        if logo_path.is_file():
            try:
                encoded = base64.b64encode(logo_path.read_bytes()).decode("ascii")
                return f"data:image/png;base64,{encoded}"
            except OSError:
                continue
    return ""


def _parse_coord(value: Any, default: float) -> float:
    """Convert a coordinate value to a finite float or return the fallback."""
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return num


def _has_valid_coords(row: Dict[str, Any]) -> bool:
    """Return True if the row has finite latitude and longitude values."""
    lat = row.get("location_lat")
    lon = row.get("location_long")
    if lat is None or lon is None or isinstance(lat, bool) or isinstance(lon, bool):
        return False
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False
    return not (
        math.isnan(lat_f)
        or math.isinf(lat_f)
        or math.isnan(lon_f)
        or math.isinf(lon_f)
    )


def prepare_table_records(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalize MongoDB records so DataTable values are JSON-serializable."""
    cleaned: List[Dict[str, Any]] = []
    for doc in rows:
        record: Dict[str, Any] = {}
        for key, val in doc.items():
            if key == "_id":
                continue
            if isinstance(val, datetime):
                record[key] = val.strftime("%Y-%m-%d")
            elif isinstance(val, date):
                record[key] = val.isoformat()
            elif key == "datetime" and isinstance(val, str) and len(val) >= 10:
                record[key] = val[:10]
            elif isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
                record[key] = None
            elif isinstance(val, float) and key == "age_upon_outcome_in_weeks":
                record[key] = round(val, 1)
            else:
                record[key] = val
        cleaned.append(record)
    return cleaned


def build_empty_figure(
    title: str, message: str = "No data available", theme: str = "light"
) -> go.Figure:
    """Create a clean theme-aware placeholder Plotly figure."""
    cfg = _theme_cfg(theme)
    fig = go.Figure()
    fig.add_annotation(
        text=message,
        xref="paper",
        yref="paper",
        x=0.5,
        y=0.5,
        showarrow=False,
        font={"size": 14, "color": cfg["muted"]},
    )
    fig.update_layout(
        autosize=True,
        title={
            "text": title,
            "x": 0.02,
            "font": {"color": cfg["ink"], "size": 15},
        },
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": cfg["ink"]},
        xaxis={"visible": False},
        yaxis={"visible": False},
        margin={"l": 20, "r": 20, "t": 48, "b": 20},
        height=340,
    )
    return fig


def build_top_breeds_figure(
    top_breeds: List[Dict[str, Any]],
    rescue_type: str,
    theme: str = "light",
) -> go.Figure:
    """Build a horizontal bar chart of top breeds from aggregation results."""
    cfg = _theme_cfg(theme)
    label = RESCUE_LABELS.get(rescue_type, "Filter")
    title = f"Top Breeds · {label}"
    if not top_breeds:
        return build_empty_figure(
            title, "No breed records match the current filters.", theme=theme
        )

    ordered = list(reversed(top_breeds))
    breeds = [str(item.get("breed") or "Unknown") for item in ordered]
    counts = [int(item.get("count", 0)) for item in ordered]
    avg_ages = [
        f"{item['avg_age_weeks']} wks"
        if item.get("avg_age_weeks") is not None
        else "N/A"
        for item in ordered
    ]

    fig = go.Figure(
        data=[
            go.Bar(
                x=counts,
                y=breeds,
                orientation="h",
                marker={
                    "color": cfg["crimson"],
                    "line": {"width": 0},
                },
                text=[f" {c:,}" for c in counts],
                textposition="outside",
                cliponaxis=False,
                customdata=avg_ages,
                hovertemplate=(
                    "<b>%{y}</b><br>"
                    "Candidates: %{x:,}<br>"
                    "Avg Age: %{customdata}<extra></extra>"
                ),
            )
        ]
    )
    fig.update_layout(
        autosize=True,
        title={
            "text": title,
            "x": 0.02,
            "font": {"color": cfg["ink"], "size": 15},
        },
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": cfg["ink"]},
        xaxis={
            "title": "Candidate Count",
            "gridcolor": cfg["grid"],
            "zeroline": False,
        },
        yaxis={
            "title": "",
            "automargin": True,
        },
        margin={"l": 10, "r": 38, "t": 48, "b": 38},
        height=340,
    )
    return fig


def build_breed_pie_figure(
    top_breeds: List[Dict[str, Any]],
    rescue_type: str,
    theme: str = "light",
) -> go.Figure:
    """Build a modern donut chart showing proportional breed share."""
    cfg = _theme_cfg(theme)
    label = RESCUE_LABELS.get(rescue_type, "Filter")
    title = f"Breed Share · {label}"
    if not top_breeds:
        return build_empty_figure(
            title, "No breed distribution available.", theme=theme
        )

    labels = [str(item.get("breed") or "Unknown") for item in top_breeds]
    values = [int(item.get("count", 0)) for item in top_breeds]
    total_shown = sum(values)

    fig = go.Figure(
        data=[
            go.Pie(
                labels=labels,
                values=values,
                hole=0.56,
                marker={"colors": cfg["palette"]},
                textinfo="percent",
                textposition="inside",
                hovertemplate=(
                    "<b>%{label}</b><br>"
                    "Count: %{value:,} (%{percent})<extra></extra>"
                ),
            )
        ]
    )
    fig.add_annotation(
        text=f"<b>{total_shown:,}</b><br><span style='font-size:10px'>Candidates</span>",
        x=0.5,
        y=0.5,
        showarrow=False,
        font={"size": 13, "color": cfg["ink"]},
    )
    fig.update_layout(
        autosize=True,
        title={
            "text": title,
            "x": 0.02,
            "font": {"color": cfg["ink"], "size": 15},
        },
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": cfg["ink"]},
        margin={"l": 12, "r": 12, "t": 48, "b": 32},
        legend={
            "orientation": "h",
            "y": -0.18,
            "font": {"size": 11, "color": cfg["muted"]},
        },
        height=340,
    )
    return fig


def build_outcome_figure(
    outcomes: List[Dict[str, Any]],
    rescue_type: str,
    theme: str = "light",
) -> go.Figure:
    """Build a bar chart of outcome types from aggregation results."""
    cfg = _theme_cfg(theme)
    label = RESCUE_LABELS.get(rescue_type, "Filter")
    title = f"Outcomes · {label}"
    if not outcomes:
        return build_empty_figure(
            title, "No outcome records match the current filters.", theme=theme
        )

    names = [str(item.get("outcome_type") or "Unknown") for item in outcomes]
    counts = [int(item.get("count", 0)) for item in outcomes]
    fig = go.Figure(
        data=[
            go.Bar(
                x=names,
                y=counts,
                marker={"color": cfg["navy"]},
                text=[f"{c:,}" for c in counts],
                textposition="outside",
                cliponaxis=False,
                hovertemplate="<b>%{x}</b><br>Records: %{y:,}<extra></extra>",
            )
        ]
    )
    fig.update_layout(
        autosize=True,
        title={
            "text": title,
            "x": 0.02,
            "font": {"color": cfg["ink"], "size": 15},
        },
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": cfg["ink"]},
        xaxis={"title": "Outcome Type", "automargin": True},
        yaxis={
            "title": "Records",
            "gridcolor": cfg["grid"],
            "zeroline": False,
        },
        margin={"l": 20, "r": 20, "t": 48, "b": 42},
        height=340,
    )
    return fig


def build_kpi_cards(
    counts: Dict[str, int],
    overview: Dict[str, Any],
    rescue_type: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[html.Article]:
    """Render aligned subgrid KPI metric cards from aggregation pipeline outputs."""
    total_pool = int(counts.get("total", 0))
    matched_count = int(overview.get("total_count", 0))
    distinct_breeds = int(overview.get("distinct_breed_count", 0))
    avg_age = overview.get("avg_age_weeks")
    min_age = overview.get("min_age_weeks")
    max_age = overview.get("max_age_weeks")

    def _pct_text(part: int) -> str:
        if total_pool <= 0:
            return "0.0% of pool"
        return f"{(part / total_pool) * 100:.1f}% of pool"

    if start_date or end_date:
        date_caption = f"{start_date or 'Start'} → {end_date or 'Latest'}"
    else:
        date_caption = "All recorded outcomes"

    avg_age_str = (
        f"{avg_age:.1f} wks" if isinstance(avg_age, (int, float)) else "—"
    )
    if isinstance(min_age, (int, float)) and isinstance(max_age, (int, float)):
        age_range_caption = f"Range: {min_age:.0f}–{max_age:.0f} wks"
    else:
        age_range_caption = "No age spread"

    water_cnt = int(counts.get("water", 0))
    mountain_cnt = int(counts.get("mountain", 0))
    disaster_cnt = int(counts.get("disaster", 0))

    metrics = [
        ("Records in Range", f"{total_pool:,}", date_caption, "var(--ink-primary)"),
        ("Water Rescue", f"{water_cnt:,}", _pct_text(water_cnt), "var(--cat-water)"),
        (
            "Mountain / Wilderness",
            f"{mountain_cnt:,}",
            _pct_text(mountain_cnt),
            "var(--cat-mountain)",
        ),
        (
            "Disaster Tracking",
            f"{disaster_cnt:,}",
            _pct_text(disaster_cnt),
            "var(--cat-disaster)",
        ),
        (
            f"Active ({RESCUE_LABELS.get(rescue_type, 'Filter')})",
            f"{matched_count:,}",
            f"{distinct_breeds} distinct breed(s)",
            "var(--brand-crimson)",
        ),
        ("Mean Candidate Age", avg_age_str, age_range_caption, "var(--ink-secondary)"),
    ]

    cards: List[html.Article] = []
    for title, value, subtext, accent in metrics:
        cards.append(
            html.Article(
                className="kpi-card",
                style={"--kpi-accent": accent},
                children=[
                    html.Div(title, className="kpi-label"),
                    html.Div(value, className="kpi-value"),
                    html.Div(subtext, className="kpi-subtext"),
                ],
            )
        )
    return cards


def build_status_banner(
    level: str, message: Optional[str]
) -> Optional[html.Div]:
    """Render an accessible status banner with icon + text (never color alone)."""
    if not message:
        return None
    icons = {"info": "ⓘ", "warning": "⚠", "error": "✕"}
    css_mod = level if level in icons else "info"
    return html.Div(
        className=f"status-banner status-banner--{css_mod}",
        role="alert" if css_mod == "error" else "status",
        children=[
            html.Span(icons[css_mod], **{"aria-hidden": "true"}),
            html.Span(message),
        ],
    )


def build_db_badge(connected: bool) -> html.Span:
    """Render a compact MongoDB connection status pill with icon + text."""
    if connected:
        return html.Span(
            className="status-pill status-pill--ok",
            children=[
                html.Span("●", **{"aria-hidden": "true"}),
                html.Span("MongoDB Connected"),
            ],
        )
    return html.Span(
        className="status-pill status-pill--err",
        children=[
            html.Span("▲", **{"aria-hidden": "true"}),
            html.Span("Database Unavailable"),
        ],
    )


def build_candidate_spotlight(
    data: Optional[List[Dict[str, Any]]],
    selected_rows: Optional[List[int]],
) -> html.Div:
    """Build a crisp dossier summary card for the selected animal row."""
    if not data:
        return html.Div(
            className="spotlight-card",
            children=[
                html.Div(
                    "No Candidate Selected",
                    className="spotlight-name",
                ),
                html.Div(
                    "Select any row in the Rescue Candidate Roster to inspect coordinates and profile metadata.",
                    className="section-caption",
                ),
            ],
        )

    idx = 0
    if selected_rows and isinstance(selected_rows[0], int):
        if 0 <= selected_rows[0] < len(data):
            idx = selected_rows[0]

    row = data[idx]
    name = row.get("name") or "Unnamed Candidate"
    animal_id = row.get("animal_id") or "N/A"
    breed = row.get("breed") or "Unknown Breed"
    sex = row.get("sex_upon_outcome") or "Unknown"
    age = row.get("age_upon_outcome_in_weeks")
    age_str = f"{age} wks" if isinstance(age, (int, float)) else "N/A"
    outcome = row.get("outcome_type") or "N/A"
    lat = _parse_coord(row.get("location_lat"), DEFAULT_LAT)
    lon = _parse_coord(row.get("location_long"), DEFAULT_LON)
    coord_str = f"{lat:.4f}, {lon:.4f}"

    return html.Div(
        className="spotlight-card",
        children=[
            html.Div(
                className="spotlight-top",
                children=[
                    html.Span(name, className="spotlight-name"),
                    html.Span(
                        f"ID: {animal_id}",
                        className="count-pill mono-metric",
                    ),
                ],
            ),
            html.Div(
                className="spotlight-meta-grid",
                children=[
                    html.Div(
                        [
                            html.Span("Breed", className="spotlight-meta-label"),
                            html.Span(breed, className="spotlight-meta-val"),
                        ]
                    ),
                    html.Div(
                        [
                            html.Span("Sex", className="spotlight-meta-label"),
                            html.Span(sex, className="spotlight-meta-val"),
                        ]
                    ),
                    html.Div(
                        [
                            html.Span("Age", className="spotlight-meta-label"),
                            html.Span(
                                age_str, className="spotlight-meta-val mono-metric"
                            ),
                        ]
                    ),
                    html.Div(
                        [
                            html.Span("Outcome", className="spotlight-meta-label"),
                            html.Span(outcome, className="spotlight-meta-val"),
                        ]
                    ),
                    html.Div(
                        [
                            html.Span(
                                "Coordinates", className="spotlight-meta-label"
                            ),
                            html.Span(
                                coord_str,
                                className="spotlight-meta-val mono-metric",
                            ),
                        ]
                    ),
                ],
            ),
        ],
    )


def build_map_component(
    data: Optional[List[Dict[str, Any]]],
    selected_rows: Optional[List[int]],
    theme: str = "light",
) -> List[Any]:
    """Build the dash-leaflet map with spatial context dots + selected marker."""
    if not data:
        return [
            html.Div(
                "Select or filter rescue candidates to inspect geolocation.",
                className="map-empty-state",
            )
        ]

    cfg = _theme_cfg(theme)
    idx = 0
    if selected_rows and isinstance(selected_rows[0], int):
        if 0 <= selected_rows[0] < len(data):
            idx = selected_rows[0]

    row = data[idx]
    lat = _parse_coord(row.get("location_lat"), DEFAULT_LAT)
    lon = _parse_coord(row.get("location_long"), DEFAULT_LON)
    name = row.get("name") or "Unnamed"
    breed = row.get("breed") or "Unknown Breed"
    animal_id = row.get("animal_id") or "N/A"

    # Subtle spatial context markers for nearby candidates in the current filter
    context_dots: List[Any] = []
    for pos, candidate in enumerate(data[:MAP_CONTEXT_LIMIT]):
        if pos == idx or not _has_valid_coords(candidate):
            continue
        c_lat = _parse_coord(candidate.get("location_lat"), DEFAULT_LAT)
        c_lon = _parse_coord(candidate.get("location_long"), DEFAULT_LON)
        c_name = candidate.get("name") or "Unnamed"
        c_breed = candidate.get("breed") or "Unknown"
        context_dots.append(
            dl.CircleMarker(
                center=[c_lat, c_lon],
                radius=5,
                pathOptions={
                    "color": cfg["marker_dot"],
                    "fillColor": cfg["marker_dot"],
                    "fillOpacity": 0.45,
                    "weight": 1,
                },
                children=[dl.Tooltip(f"{c_name} · {c_breed}")],
            )
        )

    selected_marker = dl.Marker(
        position=[lat, lon],
        children=[
            dl.Tooltip(f"Selected: {name} — {breed}"),
            dl.Popup(
                [
                    html.Strong(f"{name} ({animal_id})"),
                    html.Br(),
                    html.Span(f"Breed: {breed}"),
                    html.Br(),
                    html.Span(f"Outcome: {row.get('outcome_type') or 'N/A'}"),
                ]
            ),
        ],
    )

    return [
        dl.Map(
            center=[lat, lon],
            zoom=10,
            children=[
                dl.TileLayer(url=cfg["tile_url"], attribution=cfg["tile_attr"]),
                *context_dots,
                selected_marker,
            ],
            style={"width": "100%", "height": "390px"},
        )
    ]


def build_query_plan_panel(
    shelter: AnimalShelter,
    query: Optional[Dict[str, Any]],
    connected: bool,
    rescue_type: str,
) -> List[Any]:
    """Render MongoDB explain('executionStats') and aggregation summary."""
    header = html.Div(
        className="panel-header",
        children=[
            html.Div(
                [
                    html.H2(
                        "MongoDB Query Plan & Index Stats",
                        className="section-title",
                    ),
                    html.P(
                        "Live executionStats output showing compound index usage and server-side aggregation.",
                        className="section-caption",
                    ),
                ]
            ),
            html.Span(
                f"Pipeline: $match ({RESCUE_LABELS.get(rescue_type, 'Filter')}) -> $facet",
                className="count-pill mono-metric",
            ),
        ],
    )

    if not connected:
        return [
            header,
            html.Div(
                "Query plan details are unavailable while MongoDB is offline.",
                className="section-caption",
            ),
        ]

    try:
        plan = shelter.explain_query(query or {}, verbosity="executionStats")
    except Exception:
        plan = {
            "winning_stage": "UNAVAILABLE",
            "stages": [],
            "index_used": None,
            "is_collection_scan": False,
            "total_docs_examined": None,
            "total_keys_examined": None,
            "n_returned": None,
            "execution_time_ms": None,
        }

    stages = plan.get("stages") or []
    if "IXSCAN" in stages:
        scan_badge = "✓ IXSCAN (Indexed)"
    elif plan.get("is_collection_scan"):
        scan_badge = "○ COLLSCAN (Full Scan)"
    else:
        scan_badge = str(plan.get("winning_stage") or "N/A")

    def _fmt_num(val: Any) -> str:
        return f"{int(val):,}" if isinstance(val, (int, float)) else "—"

    exec_ms = plan.get("execution_time_ms")
    exec_str = f"{exec_ms} ms" if isinstance(exec_ms, (int, float)) else "—"

    stats = [
        ("Scan Strategy", scan_badge),
        ("Index Used", str(plan.get("index_used") or "_id / None")),
        ("Docs Examined", _fmt_num(plan.get("total_docs_examined"))),
        ("Keys Examined", _fmt_num(plan.get("total_keys_examined"))),
        ("Docs Returned", _fmt_num(plan.get("n_returned"))),
        ("Execution Time", exec_str),
    ]

    return [
        header,
        html.Div(
            className="telemetry-grid",
            children=[
                html.Div(
                    className="telemetry-stat",
                    children=[
                        html.Span(label, className="telemetry-stat-label"),
                        html.Span(
                            val, className="telemetry-stat-value mono-metric"
                        ),
                    ],
                )
                for label, val in stats
            ],
        ),
    ]


def refresh_dashboard_state(
    shelter: AnimalShelter,
    filter_type: str,
    start_date: Optional[str],
    end_date: Optional[str],
    top_n: Optional[int],
    theme: str = "light",
) -> Tuple[
    List[Dict[str, Any]],
    List[int],
    List[html.Article],
    go.Figure,
    go.Figure,
    go.Figure,
    Optional[html.Div],
    html.Span,
]:
    """Compute core dashboard outputs safely for a filter/date/top-N/theme state."""
    safe_filter = (filter_type or "reset").strip().lower()
    if safe_filter not in RESCUE_LABELS:
        safe_filter = "reset"
    safe_top_n = (
        int(top_n) if isinstance(top_n, int) and 1 <= top_n <= 50 else 10
    )
    safe_theme = "dark" if theme == "dark" else "light"

    connected, conn_err = shelter.check_connection()
    if not connected:
        empty_counts = {"total": 0, "water": 0, "mountain": 0, "disaster": 0}
        empty_overview: Dict[str, Any] = {
            "total_count": 0,
            "avg_age_weeks": None,
            "min_age_weeks": None,
            "max_age_weeks": None,
            "distinct_breed_count": 0,
        }
        msg = (
            "Unable to connect to MongoDB. Verify your MONGO_* settings in .env "
            f"and ensure the database server is running. ({conn_err or 'Connection failed'})"
        )
        return (
            [],
            [],
            build_kpi_cards(
                empty_counts, empty_overview, safe_filter, start_date, end_date
            ),
            build_empty_figure("Top Breeds", "Database unavailable.", theme=safe_theme),
            build_empty_figure(
                "Breed Share", "Database unavailable.", theme=safe_theme
            ),
            build_empty_figure(
                "Outcome Breakdown", "Database unavailable.", theme=safe_theme
            ),
            build_status_banner("error", msg),
            build_db_badge(False),
        )

    try:
        query = build_rescue_query(
            rescue_type=safe_filter,
            start_date=start_date,
            end_date=end_date,
        )
    except ValidationError as exc:
        empty_counts = {"total": 0, "water": 0, "mountain": 0, "disaster": 0}
        empty_overview = {
            "total_count": 0,
            "avg_age_weeks": None,
            "min_age_weeks": None,
            "max_age_weeks": None,
            "distinct_breed_count": 0,
        }
        return (
            [],
            [],
            build_kpi_cards(
                empty_counts, empty_overview, safe_filter, start_date, end_date
            ),
            build_empty_figure(
                "Top Breeds", "Adjust date range filters.", theme=safe_theme
            ),
            build_empty_figure(
                "Breed Share", "Adjust date range filters.", theme=safe_theme
            ),
            build_empty_figure(
                "Outcome Breakdown", "Adjust date range filters.", theme=safe_theme
            ),
            build_status_banner("warning", f"Invalid filter input: {exc}"),
            build_db_badge(True),
        )

    counts = shelter.get_rescue_category_counts(
        start_date=start_date, end_date=end_date
    )
    summary = shelter.get_rescue_summary(
        rescue_type=safe_filter,
        start_date=start_date,
        end_date=end_date,
        top_n=safe_top_n,
    )
    top_breeds = shelter.get_top_breeds(
        rescue_type=safe_filter,
        start_date=start_date,
        end_date=end_date,
        limit=safe_top_n,
    )
    raw_rows = shelter.read(
        query=query,
        projection=TABLE_PROJECTION,
        sort=[("datetime", -1)],
        limit=TABLE_MAX_ROWS,
    )
    records = prepare_table_records(raw_rows)
    selected_rows = [0] if records else []

    overview = summary.get("overview", {})
    total_matched = int(overview.get("total_count", len(records)))
    banner: Optional[html.Div] = None
    if shelter.last_error:
        banner = build_status_banner(
            "error", f"Database query warning: {shelter.last_error}"
        )
    elif total_matched == 0:
        banner = build_status_banner(
            "info",
            "No animal records match the selected rescue filter and date range.",
        )
    elif total_matched > TABLE_MAX_ROWS:
        banner = build_status_banner(
            "info",
            f"Showing the most recent {TABLE_MAX_ROWS:,} of {total_matched:,} "
            "matching candidates in the roster. Charts and KPIs reflect the full dataset.",
        )

    return (
        records,
        selected_rows,
        build_kpi_cards(counts, overview, safe_filter, start_date, end_date),
        build_top_breeds_figure(top_breeds, safe_filter, theme=safe_theme),
        build_breed_pie_figure(
            summary.get("top_breeds", []), safe_filter, theme=safe_theme
        ),
        build_outcome_figure(
            summary.get("outcome_breakdown", []), safe_filter, theme=safe_theme
        ),
        banner,
        build_db_badge(True),
    )


def create_app(shelter: Optional[AnimalShelter] = None) -> Dash:
    """Create and configure the standalone Dash application."""
    active_shelter = shelter if shelter is not None else AnimalShelter()

    try:
        connected, _ = active_shelter.check_connection()
        if connected:
            active_shelter.ensure_indexes()
    except Exception:
        connected = False

    logo_src = load_logo_base64()
    app = Dash(__name__, title="Grazioso Salvare | Rescue Dog Intelligence")

    app.layout = html.Div(
        id="theme-shell",
        className="app-shell",
        **{"data-theme": "light"},
        children=[
            dcc.Store(id="theme-store", data="light"),
            html.A(
                "Skip to main content",
                href="#main-content",
                className="skip-link visually-hidden",
            ),
            html.Div(
                className="app-container",
                children=[
                    html.Header(
                        className="app-header",
                        children=[
                            html.Div(
                                className="brand-lockup",
                                children=[
                                    html.Div(
                                        className="logo-frame",
                                        style={
                                            "display": "block" if logo_src else "none"
                                        },
                                        children=[
                                            html.Img(
                                                src=logo_src,
                                                alt="Grazioso Salvare emblem",
                                                className="brand-logo",
                                            )
                                        ],
                                    ),
                                    html.Div(
                                        [
                                            html.H1(
                                                "Grazioso Salvare",
                                                className="brand-title",
                                            ),
                                            html.P(
                                                "Rescue Candidate Intelligence · Austin Animal Center",
                                                className="brand-subtitle",
                                            ),
                                        ]
                                    ),
                                ],
                            ),
                            html.Div(
                                className="header-actions",
                                children=[
                                    html.Div(
                                        id="db-status-badge",
                                        children=build_db_badge(connected),
                                    ),
                                    html.Button(
                                        "☾ Dark Mode",
                                        id="theme-toggle-btn",
                                        type="button",
                                        n_clicks=0,
                                        className="btn",
                                        **{"aria-label": "Toggle color theme"},
                                    ),
                                ],
                            ),
                        ],
                    ),
                    html.Main(
                        id="main-content",
                        tabIndex=-1,
                        style={"display": "flex", "flexDirection": "column", "gap": "1.125rem"},
                        children=[
                            html.Div(
                                id="status-banner",
                                **{"aria-live": "polite"},
                            ),
                            html.Section(
                                className="panel",
                                children=[
                                    html.Div(
                                        className="panel-header",
                                        children=[
                                            html.Div(
                                                [
                                                    html.H2(
                                                        "Mission Profile & Filters",
                                                        className="section-title",
                                                    ),
                                                    html.P(
                                                        "Filter dogs by Grazioso Salvare rescue discipline and outcome date window.",
                                                        className="section-caption",
                                                    ),
                                                ]
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        className="control-deck-grid",
                                        children=[
                                            html.Div(
                                                className="control-group",
                                                children=[
                                                    html.Span(
                                                        "Rescue Category",
                                                        className="control-label",
                                                    ),
                                                    dcc.RadioItems(
                                                        id="filter-type",
                                                        className="rescue-radio-group",
                                                        options=[
                                                            {
                                                                "label": "All Animals (Reset)",
                                                                "value": "reset",
                                                            },
                                                            {
                                                                "label": "Water Rescue",
                                                                "value": "water",
                                                            },
                                                            {
                                                                "label": "Mountain / Wilderness",
                                                                "value": "mountain",
                                                            },
                                                            {
                                                                "label": "Disaster Tracking",
                                                                "value": "disaster",
                                                            },
                                                        ],
                                                        value="reset",
                                                    ),
                                                ],
                                            ),
                                            html.Div(
                                                className="control-group",
                                                children=[
                                                    html.Label(
                                                        "Outcome Date Window",
                                                        htmlFor="date-range",
                                                        className="control-label",
                                                    ),
                                                    html.Div(
                                                        className="date-controls-row",
                                                        children=[
                                                            dcc.DatePickerRange(
                                                                id="date-range",
                                                                start_date=None,
                                                                end_date=None,
                                                                clearable=True,
                                                                display_format="YYYY-MM-DD",
                                                            ),
                                                            html.Button(
                                                                "2018–2019",
                                                                id="preset-2018-btn",
                                                                type="button",
                                                                n_clicks=0,
                                                                className="btn",
                                                            ),
                                                            html.Button(
                                                                "Clear Dates",
                                                                id="clear-dates-btn",
                                                                type="button",
                                                                n_clicks=0,
                                                                className="btn",
                                                            ),
                                                        ],
                                                    ),
                                                ],
                                            ),
                                            html.Div(
                                                className="control-group",
                                                children=[
                                                    html.Label(
                                                        "Top Breeds Limit",
                                                        htmlFor="top-n-dropdown",
                                                        className="control-label",
                                                    ),
                                                    dcc.Dropdown(
                                                        id="top-n-dropdown",
                                                        className="themed-dropdown",
                                                        options=[
                                                            {
                                                                "label": "Top 5 Breeds",
                                                                "value": 5,
                                                            },
                                                            {
                                                                "label": "Top 10 Breeds",
                                                                "value": 10,
                                                            },
                                                            {
                                                                "label": "Top 15 Breeds",
                                                                "value": 15,
                                                            },
                                                        ],
                                                        value=10,
                                                        clearable=False,
                                                    ),
                                                ],
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            html.Section(
                                id="kpi-cards",
                                className="kpi-grid",
                                **{"aria-label": "Key Rescue Metrics"},
                            ),
                            html.Section(
                                className="workspace-grid",
                                children=[
                                    html.Article(
                                        className="panel",
                                        children=[
                                            html.Div(
                                                className="panel-header",
                                                children=[
                                                    html.Div(
                                                        [
                                                            html.H2(
                                                                "Rescue Candidate Roster",
                                                                className="section-title",
                                                            ),
                                                            html.P(
                                                                "Click any row to inspect candidate coordinates on the map.",
                                                                className="section-caption",
                                                            ),
                                                        ]
                                                    ),
                                                    html.Span(
                                                        "0 rows",
                                                        id="table-count-pill",
                                                        className="count-pill",
                                                    ),
                                                ],
                                            ),
                                            html.Div(
                                                className="table-scroll-wrap",
                                                children=[
                                                    dash_table.DataTable(
                                                        id="datatable-id",
                                                        columns=TABLE_COLUMNS,
                                                        data=[],
                                                        row_selectable="single",
                                                        selected_rows=[],
                                                        page_size=10,
                                                        sort_action="native",
                                                        filter_action="native",
                                                        style_table={
                                                            "minWidth": "100%"
                                                        },
                                                        style_cell={
                                                            "textAlign": "left",
                                                        },
                                                        style_cell_conditional=[
                                                            {
                                                                "if": {
                                                                    "column_id": [
                                                                        "name",
                                                                        "breed",
                                                                        "sex_upon_outcome",
                                                                        "outcome_type",
                                                                    ]
                                                                },
                                                                "maxWidth": "155px",
                                                                "overflow": "hidden",
                                                                "textOverflow": "ellipsis",
                                                            },
                                                            {
                                                                "if": {
                                                                    "column_id": "age_upon_outcome_in_weeks"
                                                                },
                                                                "textAlign": "right",
                                                                "fontVariantNumeric": "tabular-nums",
                                                            },
                                                            {
                                                                "if": {
                                                                    "column_id": "animal_id"
                                                                },
                                                                "fontFamily": "ui-monospace, Menlo, Consolas, monospace",
                                                            },
                                                        ],
                                                    )
                                                ],
                                            ),
                                        ],
                                    ),
                                    html.Article(
                                        className="panel",
                                        children=[
                                            html.Div(
                                                className="panel-header",
                                                children=[
                                                    html.Div(
                                                        [
                                                            html.H2(
                                                                "Geolocation & Candidate Dossier",
                                                                className="section-title",
                                                            ),
                                                            html.P(
                                                                "Selected candidate pin plus up to 50 nearby filter matches.",
                                                                className="section-caption",
                                                            ),
                                                        ]
                                                    ),
                                                ],
                                            ),
                                            html.Div(id="candidate-spotlight"),
                                            html.Div(
                                                id="map-id",
                                                className="map-frame",
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            html.Section(
                                className="analytics-grid",
                                children=[
                                    html.Article(
                                        className="panel chart-panel",
                                        children=[
                                            dcc.Graph(
                                                id="top-breeds-chart",
                                                figure=build_empty_figure("Top Breeds"),
                                                config={
                                                    "displayModeBar": False,
                                                    "responsive": True,
                                                },
                                                style={"width": "100%"},
                                            )
                                        ],
                                    ),
                                    html.Article(
                                        className="panel chart-panel",
                                        children=[
                                            dcc.Graph(
                                                id="breed-pie-chart",
                                                figure=build_empty_figure("Breed Share"),
                                                config={
                                                    "displayModeBar": False,
                                                    "responsive": True,
                                                },
                                                style={"width": "100%"},
                                            )
                                        ],
                                    ),
                                    html.Article(
                                        className="panel chart-panel",
                                        children=[
                                            dcc.Graph(
                                                id="outcome-chart",
                                                figure=build_empty_figure(
                                                    "Outcome Breakdown"
                                                ),
                                                config={
                                                    "displayModeBar": False,
                                                    "responsive": True,
                                                },
                                                style={"width": "100%"},
                                            )
                                        ],
                                    ),
                                ],
                            ),
                            html.Details(
                                className="dev-diagnostics",
                                open=False,
                                children=[
                                    html.Summary(
                                        "Database Diagnostics (Query Plan & Index Stats)",
                                        className="dev-diagnostics-summary",
                                    ),
                                    html.Div(
                                        id="query-plan-panel",
                                        className="dev-diagnostics-body",
                                        children=build_query_plan_panel(
                                            active_shelter, {}, connected, "reset"
                                        ),
                                    ),
                                ],
                            ),
                        ],
                    ),
                    html.Footer(
                        className="app-footer",
                        children=[
                            "Grazioso Salvare Rescue Dog Dashboard · CS 499 Databases Milestone · ",
                            html.Strong("Shawn Zellner"),
                            " · Powered by MongoDB ESR Compound Indexing & Aggregation Pipelines",
                        ],
                    ),
                ],
            ),
        ],
    )

    @app.callback(
        [
            Output("theme-store", "data"),
            Output("theme-shell", "data-theme"),
            Output("theme-toggle-btn", "children"),
        ],
        [Input("theme-toggle-btn", "n_clicks")],
        [State("theme-store", "data")],
        prevent_initial_call=True,
    )
    def toggle_theme(_n_clicks: int, current_theme: Optional[str]) -> Tuple[str, str, str]:
        """Switch between accessible Light and Dark UI themes."""
        next_theme = "dark" if current_theme != "dark" else "light"
        label = "☀ Light Mode" if next_theme == "dark" else "☾ Dark Mode"
        return next_theme, next_theme, label

    @app.callback(
        [Output("date-range", "start_date"), Output("date-range", "end_date")],
        [
            Input("clear-dates-btn", "n_clicks"),
            Input("preset-2018-btn", "n_clicks"),
        ],
        prevent_initial_call=True,
    )
    def handle_date_shortcuts(
        _clear_clicks: int, _preset_clicks: int
    ) -> Tuple[Optional[str], Optional[str]]:
        """Handle quick date-window preset and reset actions."""
        if ctx.triggered_id == "preset-2018-btn":
            return "2018-01-01", "2019-12-31"
        return None, None

    @app.callback(
        [
            Output("datatable-id", "data"),
            Output("datatable-id", "selected_rows"),
            Output("kpi-cards", "children"),
            Output("top-breeds-chart", "figure"),
            Output("breed-pie-chart", "figure"),
            Output("outcome-chart", "figure"),
            Output("status-banner", "children"),
            Output("db-status-badge", "children"),
            Output("table-count-pill", "children"),
            Output("query-plan-panel", "children"),
        ],
        [
            Input("filter-type", "value"),
            Input("date-range", "start_date"),
            Input("date-range", "end_date"),
            Input("top-n-dropdown", "value"),
            Input("theme-store", "data"),
        ],
    )
    def update_dashboard(
        filter_type: str,
        start_date: Optional[str],
        end_date: Optional[str],
        top_n: Optional[int],
        theme: Optional[str],
    ):
        """Filter table records, refresh aggregation charts, and inspect query plan."""
        safe_theme = "dark" if theme == "dark" else "light"
        safe_filter = (filter_type or "reset").strip().lower()
        if safe_filter not in RESCUE_LABELS:
            safe_filter = "reset"

        (
            records,
            selected_rows,
            kpis,
            fig_top,
            fig_pie,
            fig_out,
            banner,
            badge,
        ) = refresh_dashboard_state(
            shelter=active_shelter,
            filter_type=safe_filter,
            start_date=start_date,
            end_date=end_date,
            top_n=top_n,
            theme=safe_theme,
        )

        count_text = f"{len(records):,} shown"
        connected_now = "MongoDB Connected" in str(badge)
        try:
            active_query = build_rescue_query(
                rescue_type=safe_filter,
                start_date=start_date,
                end_date=end_date,
            )
        except ValidationError:
            active_query = {}

        telemetry_children = build_query_plan_panel(
            shelter=active_shelter,
            query=active_query,
            connected=connected_now,
            rescue_type=safe_filter,
        )

        return (
            records,
            selected_rows,
            kpis,
            fig_top,
            fig_pie,
            fig_out,
            banner,
            badge,
            count_text,
            telemetry_children,
        )

    @app.callback(
        [
            Output("map-id", "children"),
            Output("candidate-spotlight", "children"),
        ],
        [
            Input("datatable-id", "derived_virtual_data"),
            Input("datatable-id", "derived_virtual_selected_rows"),
            Input("theme-store", "data"),
        ],
    )
    def update_map_and_spotlight(
        data: Optional[List[Dict[str, Any]]],
        selected_rows: Optional[List[int]],
        theme: Optional[str],
    ) -> Tuple[List[Any], html.Div]:
        """Sync the Leaflet map and Candidate Spotlight with the selected row."""
        safe_theme = "dark" if theme == "dark" else "light"
        return (
            build_map_component(
                data=data, selected_rows=selected_rows, theme=safe_theme
            ),
            build_candidate_spotlight(data=data, selected_rows=selected_rows),
        )

    return app


if __name__ == "__main__":
    dash_host = os.getenv("DASH_HOST", "127.0.0.1")
    dash_port = int(os.getenv("DASH_PORT", "8050"))
    dash_debug = os.getenv("DASH_DEBUG", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    dash_app = create_app()
    dash_app.run(host=dash_host, port=dash_port, debug=dash_debug)
