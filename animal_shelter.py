"""Grazioso Salvare Animal Shelter Data Access Layer.

Author: Shawn Zellner
Version: 2.0.0
Date: 2026-11-29
Purpose:
    MongoDB / PyMongo Data Access Layer for the Grazioso Salvare Rescue Dog
    Dashboard (CS 499 Databases Milestone).

Design Notes:
    - Env configuration: Reads connection settings from environment variables
      (with optional .env loading via python-dotenv) instead of hardcoding
      database credentials in dashboard code.
    - Query validation: Enforces an allow-list of safe read operators, caps
      nesting depth and regex length, and rejects empty bulk updates/deletes.
    - ESR compound indexes: Aligns compound indexes with Equality, Sort, and
      Range rescue filters, alongside a non-unique animal_id index because AAC
      records can include multiple outcomes for the same animal.
    - Mixed AAC dates: Matches both native BSON Date values and ISO/AAC string
      timestamps so date-range queries work regardless of how data was loaded.
    - Server-side aggregations: Runs $match, $group, $sort, $limit, $project,
      and $facet pipelines in MongoDB instead of loading full collections.
"""

from __future__ import annotations

import copy
import os
import re
from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from pymongo import ASCENDING, DESCENDING, IndexModel, MongoClient
from pymongo.errors import PyMongoError

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


class ValidationError(ValueError):
    """Raised when a query filter, document payload, date range, or parameter is invalid."""


# Centralized rescue criteria so business rules live in one authoritative place
# rather than being duplicated across dashboard callbacks or scripts.
RESCUE_CRITERIA: Dict[str, Dict[str, Any]] = {
    "water": {
        "animal_type": "Dog",
        "breed": {
            "$in": [
                "Labrador Retriever Mix",
                "Chesapeake Bay Retriever",
                "Newfoundland",
            ]
        },
        "sex_upon_outcome": "Intact Female",
        "age_upon_outcome_in_weeks": {"$gte": 26, "$lte": 156},
    },
    "mountain": {
        "animal_type": "Dog",
        "breed": {
            "$in": [
                "German Shepherd",
                "Alaskan Malamute",
                "Old English Sheepdog",
                "Siberian Husky",
                "Rottweiler",
            ]
        },
        "sex_upon_outcome": "Intact Male",
        "age_upon_outcome_in_weeks": {"$gte": 26, "$lte": 156},
    },
    "disaster": {
        "animal_type": "Dog",
        "breed": {
            "$in": [
                "Doberman Pinscher",
                "German Shepherd",
                "Golden Retriever",
                "Bloodhound",
                "Rottweiler",
            ]
        },
        "sex_upon_outcome": "Intact Male",
        "age_upon_outcome_in_weeks": {"$gte": 20, "$lte": 300},
    },
    "reset": {},
}

RESCUE_LABELS: Dict[str, str] = {
    "water": "Water Rescue",
    "mountain": "Mountain/Wilderness",
    "disaster": "Disaster Tracking",
    "reset": "All Animals (Reset)",
}

# Allow-list of safe read/filter operators; server-side JS and write/stage
# operators are rejected before any query reaches MongoDB.
ALLOWED_QUERY_OPERATORS = frozenset(
    {
        "$eq",
        "$ne",
        "$gt",
        "$gte",
        "$lt",
        "$lte",
        "$in",
        "$nin",
        "$and",
        "$or",
        "$nor",
        "$not",
        "$exists",
        "$type",
        "$regex",
        "$options",
    }
)

FORBIDDEN_OPERATORS = frozenset(
    {
        "$where",
        "$function",
        "$accumulator",
        "$eval",
        "$expr",
        "$out",
        "$merge",
        "$lookup",
        "$unionWith",
    }
)

MAX_QUERY_DEPTH = 6
MAX_REGEX_LEN = 128
_VALID_REGEX_OPTIONS = frozenset({"i", "m", "s", "x"})
_LOGICAL_LIST_OPERATORS = frozenset({"$and", "$or", "$nor"})
_EXPLAIN_VERBOSITIES = frozenset(
    {"queryPlanner", "executionStats", "allPlansExecution"}
)


def _clean_env(name: str) -> Optional[str]:
    """Return a stripped environment variable value or None when unset/blank."""
    raw = os.getenv(name)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def _parse_positive_int(
    value: Any, name: str, minimum: int = 1, maximum: Optional[int] = None
) -> int:
    """Validate and coerce an integer configuration or query parameter."""
    if isinstance(value, bool):
        raise ValidationError(f"{name} must be an integer, not a boolean.")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} must be a valid integer.") from exc

    if parsed < minimum or (maximum is not None and parsed > maximum):
        bound_desc = (
            f"between {minimum} and {maximum}"
            if maximum is not None
            else f">= {minimum}"
        )
        raise ValidationError(f"{name} must be {bound_desc}; got {parsed}.")
    return parsed


def validate_field_name(field: str) -> str:
    """Validate a MongoDB field path to prevent operator or null-byte injection."""
    if not isinstance(field, str) or not field.strip():
        raise ValidationError("Field name must be a non-empty string.")
    if field.startswith("$"):
        raise ValidationError(
            f"Field name '{field}' cannot start with '$' (reserved for operators)."
        )
    if "\x00" in field:
        raise ValidationError("Field name cannot contain null bytes.")
    return field


def _validate_non_operator_keys(value: Any, context: str) -> None:
    """Recursively ensure embedded documents/lists contain no $-prefixed keys or null bytes."""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not k:
                raise ValidationError(
                    f"{context} keys must be non-empty strings."
                )
            if k.startswith("$"):
                raise ValidationError(
                    f"Operator key '{k}' is not permitted inside {context}."
                )
            if "\x00" in k:
                raise ValidationError(
                    f"Null bytes are not permitted in {context} keys."
                )
            _validate_non_operator_keys(v, context)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _validate_non_operator_keys(item, context)


def validate_query(
    query: Optional[Dict[str, Any]], _depth: int = 0
) -> Dict[str, Any]:
    """Validate a MongoDB filter dictionary against the operator allow-list.

    Args:
        query: Filter dictionary or None (treated as an empty filter {}).
        _depth: Internal recursion guard against deeply nested queries.

    Returns:
        A validated deep copy of the filter dictionary.

    Raises:
        ValidationError: If the query is not a dict, exceeds MAX_QUERY_DEPTH,
            uses forbidden/unknown $-operators, or has malformed operator operands.
    """
    if query is None:
        return {}
    if not isinstance(query, dict):
        raise ValidationError("Query filter must be a dictionary or None.")
    if _depth > MAX_QUERY_DEPTH:
        raise ValidationError(
            f"Query exceeds maximum nesting depth of {MAX_QUERY_DEPTH}."
        )

    validated: Dict[str, Any] = {}
    for key, val in query.items():
        if not isinstance(key, str) or not key:
            raise ValidationError("Query keys must be non-empty strings.")
        if "\x00" in key:
            raise ValidationError("Query keys cannot contain null bytes.")

        if key.startswith("$"):
            if key in FORBIDDEN_OPERATORS or key not in ALLOWED_QUERY_OPERATORS:
                raise ValidationError(
                    f"Disallowed or unsupported MongoDB query operator: '{key}'."
                )

            if key in _LOGICAL_LIST_OPERATORS:
                if not isinstance(val, (list, tuple)) or len(val) == 0:
                    raise ValidationError(
                        f"Operator '{key}' requires a non-empty list of filter dicts."
                    )
                validated[key] = [
                    validate_query(sub, _depth + 1) for sub in val
                ]
            elif key == "$not":
                if not isinstance(val, dict) or not val:
                    raise ValidationError(
                        "Operator '$not' requires a non-empty operator dictionary."
                    )
                validated[key] = validate_query(val, _depth + 1)
            elif key in {"$in", "$nin"}:
                if not isinstance(val, (list, tuple)):
                    raise ValidationError(
                        f"Operator '{key}' requires a list or tuple of values."
                    )
                items = list(val)
                _validate_non_operator_keys(items, f"'{key}' operand")
                validated[key] = items
            elif key == "$regex":
                if not isinstance(val, str):
                    raise ValidationError("Operator '$regex' requires a string pattern.")
                if len(val) > MAX_REGEX_LEN:
                    raise ValidationError(
                        f"Regex pattern exceeds maximum length of {MAX_REGEX_LEN}."
                    )
                try:
                    re.compile(val)
                except re.error as exc:
                    raise ValidationError(f"Invalid regex pattern: {exc}") from exc
                validated[key] = val
            elif key == "$options":
                if not isinstance(val, str) or not set(val).issubset(
                    _VALID_REGEX_OPTIONS
                ):
                    raise ValidationError(
                        "Operator '$options' must only contain flags from 'imsx'."
                    )
                validated[key] = val
            elif key == "$exists":
                if not isinstance(val, bool):
                    raise ValidationError(
                        "Operator '$exists' requires a boolean value."
                    )
                validated[key] = val
            else:
                if isinstance(val, dict):
                    _validate_non_operator_keys(val, f"'{key}' operand")
                    validated[key] = copy.deepcopy(val)
                else:
                    _validate_non_operator_keys(val, f"'{key}' operand")
                    validated[key] = copy.deepcopy(val)
        else:
            if isinstance(val, dict):
                validated[key] = validate_query(val, _depth + 1)
            elif isinstance(val, (list, tuple)):
                items = list(val)
                _validate_non_operator_keys(items, f"field '{key}' value")
                validated[key] = copy.deepcopy(items)
            else:
                validated[key] = copy.deepcopy(val)

    return validated


def validate_document(data: Any) -> Dict[str, Any]:
    """Validate a document before insertion into MongoDB."""
    if not isinstance(data, dict) or not data:
        raise ValidationError(
            "Document payload must be a non-empty dictionary."
        )
    _validate_non_operator_keys(data, "document")
    return copy.deepcopy(data)


def validate_update_payload(new_data: Any) -> Dict[str, Any]:
    """Validate an update field-value map (wrapped safely in $set by update())."""
    if not isinstance(new_data, dict) or not new_data:
        raise ValidationError(
            "Update payload must be a non-empty dictionary of field updates."
        )
    if "_id" in new_data:
        raise ValidationError("Updating immutable '_id' field is not allowed.")
    _validate_non_operator_keys(new_data, "update payload")
    return copy.deepcopy(new_data)


def parse_date_value(
    value: Optional[Union[str, date, datetime]], end_of_day: bool = False
) -> Optional[datetime]:
    """Parse a date or datetime input into a naive UTC datetime.

    Supports datetime, date, ISO-8601 strings (YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS,
    YYYY-MM-DD HH:MM:SS, optional fractional seconds / Z / offset), and common
    Austin Animal Center US date formats (MM/DD/YYYY, MM/DD/YYYY HH:MM:SS AM/PM).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationError("Date value cannot be a boolean.")

    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    if isinstance(value, date):
        bound_time = time(23, 59, 59, 999999) if end_of_day else time(0, 0, 0)
        return datetime.combine(value, bound_time)

    if not isinstance(value, str):
        raise ValidationError(
            f"Unsupported date value type: {type(value).__name__}."
        )

    text = value.strip()
    if not text:
        return None

    # Date-only ISO format (e.g., from Dash DatePickerRange)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            parsed_date = date.fromisoformat(text)
        except ValueError as exc:
            raise ValidationError(f"Invalid date '{value}': {exc}") from exc
        bound_time = time(23, 59, 59, 999999) if end_of_day else time(0, 0, 0)
        return datetime.combine(parsed_date, bound_time)

    # Full ISO-8601 datetime (with space or T, optional Z / offset)
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed_dt = datetime.fromisoformat(iso_candidate)
        if parsed_dt.tzinfo is not None:
            parsed_dt = parsed_dt.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed_dt
    except ValueError:
        pass

    # Fallback formats commonly found in Austin Animal Center CSV exports
    date_only_formats = ("%m/%d/%Y",)
    for fmt in date_only_formats:
        try:
            parsed_date = datetime.strptime(text, fmt).date()
            bound_time = (
                time(23, 59, 59, 999999) if end_of_day else time(0, 0, 0)
            )
            return datetime.combine(parsed_date, bound_time)
        except ValueError:
            continue

    datetime_formats = (
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
    )
    for fmt in datetime_formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue

    raise ValidationError(
        f"Invalid date format '{value}'. Expected YYYY-MM-DD or ISO-8601 datetime."
    )


def validate_date_range(
    start_date: Optional[Union[str, date, datetime]] = None,
    end_date: Optional[Union[str, date, datetime]] = None,
) -> Tuple[Optional[datetime], Optional[datetime]]:
    """Parse and validate an optional inclusive (start_date, end_date) range."""
    start_dt = parse_date_value(start_date, end_of_day=False)
    end_dt = parse_date_value(end_date, end_of_day=True)

    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValidationError(
            "start_date cannot be later than end_date."
        )
    return start_dt, end_dt


def _format_string_bound(dt: datetime, is_end: bool) -> str:
    """Format a datetime boundary for lexicographical matching on ISO/AAC strings."""
    if not is_end:
        if dt.time() == time(0, 0, 0):
            return dt.strftime("%Y-%m-%d")
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    if dt.time() == time(23, 59, 59, 999999):
        return dt.strftime("%Y-%m-%dT23:59:59.999999Z")
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_date_range_filter(
    start_date: Optional[Union[str, date, datetime]] = None,
    end_date: Optional[Union[str, date, datetime]] = None,
    date_field: str = "datetime",
) -> Dict[str, Any]:
    """Build a dual-type MongoDB filter matching both BSON Dates and ISO/AAC strings.

    Austin Animal Center datasets may store outcome timestamps as native BSON
    Date objects or as strings (e.g., '2019-04-11 09:00:00' or
    '2019-04-11T09:00:00Z'). Matching both BSON types in an $or expression
    prevents silent zero-row results regardless of import method.
    """
    field = validate_field_name(date_field)
    start_dt, end_dt = validate_date_range(start_date, end_date)

    if start_dt is None and end_dt is None:
        return {}

    date_cond: Dict[str, Any] = {"$type": "date"}
    str_cond: Dict[str, Any] = {"$type": "string"}

    if start_dt is not None:
        date_cond["$gte"] = start_dt
        str_cond["$gte"] = _format_string_bound(start_dt, is_end=False)
    if end_dt is not None:
        date_cond["$lte"] = end_dt
        str_cond["$lte"] = _format_string_bound(end_dt, is_end=True)

    return {"$or": [{field: date_cond}, {field: str_cond}]}


def build_rescue_query(
    rescue_type: str = "reset",
    start_date: Optional[Union[str, date, datetime]] = None,
    end_date: Optional[Union[str, date, datetime]] = None,
    date_field: str = "datetime",
) -> Dict[str, Any]:
    """Combine a Grazioso Salvare rescue category filter with an optional date range."""
    if not isinstance(rescue_type, str):
        raise ValidationError("rescue_type must be a string.")
    normalized = rescue_type.strip().lower()
    if normalized not in RESCUE_CRITERIA:
        valid_keys = ", ".join(sorted(RESCUE_CRITERIA.keys()))
        raise ValidationError(
            f"Unknown rescue_type '{rescue_type}'. Valid options: {valid_keys}."
        )

    base_query = copy.deepcopy(RESCUE_CRITERIA[normalized])
    date_filter = build_date_range_filter(
        start_date=start_date, end_date=end_date, date_field=date_field
    )

    if not base_query:
        return date_filter
    if not date_filter:
        return base_query
    return {"$and": [base_query, date_filter]}


def _sanitize_error_message(exc: Exception, password: Optional[str]) -> str:
    """Return a concise error message with any secret values redacted."""
    msg = str(exc)
    if password:
        msg = msg.replace(password, "***")
    # Also redact user:pass@ in MongoDB URIs if present in driver error messages
    msg = re.sub(r"(mongodb(?:\+srv)?://[^:/@\s]+):([^@\s]+)@", r"\1:***@", msg)
    return msg


def _parse_explain_plan(raw_explain: Dict[str, Any]) -> Dict[str, Any]:
    """Extract stage summary, index usage, and executionStats from MongoDB explain()."""
    stages: List[str] = []
    indexes_used: List[str] = []

    def _walk_stage(node: Any) -> None:
        if not isinstance(node, dict):
            return
        stage_name = node.get("stage")
        if isinstance(stage_name, str):
            stages.append(stage_name)
        idx_name = node.get("indexName")
        if isinstance(idx_name, str) and idx_name not in indexes_used:
            indexes_used.append(idx_name)

        if "inputStage" in node:
            _walk_stage(node["inputStage"])
        if isinstance(node.get("inputStages"), list):
            for child in node["inputStages"]:
                _walk_stage(child)
        if "queryPlan" in node:
            _walk_stage(node["queryPlan"])

    query_planner = raw_explain.get("queryPlanner", {})
    winning_plan = query_planner.get("winningPlan", {})
    _walk_stage(winning_plan)

    # Sharded clusters may wrap plans under queryPlanner.winningPlan.shards
    if isinstance(winning_plan.get("shards"), list):
        for shard in winning_plan["shards"]:
            _walk_stage(shard.get("winningPlan", shard))

    exec_stats = raw_explain.get("executionStats", {})
    winning_stage = stages[0] if stages else "UNKNOWN"
    is_collscan = "COLLSCAN" in stages and "IXSCAN" not in stages

    return {
        "winning_stage": winning_stage,
        "stages": stages,
        "index_used": indexes_used[0] if indexes_used else None,
        "is_collection_scan": is_collscan,
        "execution_time_ms": exec_stats.get("executionTimeMillis"),
        "total_docs_examined": exec_stats.get("totalDocsExamined"),
        "total_keys_examined": exec_stats.get("totalKeysExamined"),
        "n_returned": exec_stats.get("nReturned"),
        "raw_explain": raw_explain,
    }


def _coerce_date_str(val: Any) -> Optional[str]:
    """Convert a datetime, date, or ISO string value to YYYY-MM-DD."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, str):
        text = val.strip()
        if len(text) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", text):
            return text[:10]
        try:
            parsed = parse_date_value(text)
            return parsed.strftime("%Y-%m-%d") if parsed else None
        except ValidationError:
            return None
    return None


class AnimalShelter:
    """Data Access Layer (DAO) for the MongoDB ``aac.animals`` collection."""

    def __init__(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        db_name: Optional[str] = None,
        collection_name: Optional[str] = None,
        auth_source: Optional[str] = None,
        uri: Optional[str] = None,
        timeout_ms: Optional[int] = None,
        client: Optional[MongoClient] = None,
    ) -> None:
        """Initialize the MongoClient using arguments, environment variables, or local defaults."""
        if load_dotenv is not None:
            load_dotenv(override=False)

        resolved_uri = uri if uri is not None else _clean_env("MONGO_URI")
        resolved_host = host or _clean_env("MONGO_HOST") or "localhost"
        raw_port = port if port is not None else (_clean_env("MONGO_PORT") or 27017)
        resolved_port = _parse_positive_int(
            raw_port, "MONGO_PORT", minimum=1, maximum=65535
        )
        resolved_user = (
            username if username is not None else _clean_env("MONGO_USER")
        )
        resolved_pass = (
            password if password is not None else _clean_env("MONGO_PASS")
        )
        resolved_auth_source = (
            auth_source or _clean_env("MONGO_AUTH_SOURCE") or "admin"
        )
        resolved_db = db_name or _clean_env("MONGO_DB") or "aac"
        resolved_collection = (
            collection_name or _clean_env("MONGO_COLLECTION") or "animals"
        )
        raw_timeout = (
            timeout_ms
            if timeout_ms is not None
            else (_clean_env("MONGO_TIMEOUT_MS") or 5000)
        )
        resolved_timeout = _parse_positive_int(
            raw_timeout, "MONGO_TIMEOUT_MS", minimum=100
        )

        self._password = resolved_pass
        self._owns_client = client is None
        self.last_error: Optional[str] = None

        if client is not None:
            self.client = client
        elif resolved_uri:
            client_kwargs: Dict[str, Any] = {
                "serverSelectionTimeoutMS": resolved_timeout
            }
            if resolved_user:
                client_kwargs["username"] = resolved_user
                if resolved_pass is not None:
                    client_kwargs["password"] = resolved_pass
                client_kwargs["authSource"] = resolved_auth_source
            self.client = MongoClient(resolved_uri, **client_kwargs)
        else:
            client_kwargs = {
                "host": resolved_host,
                "port": resolved_port,
                "serverSelectionTimeoutMS": resolved_timeout,
            }
            if resolved_user:
                client_kwargs["username"] = resolved_user
                if resolved_pass is not None:
                    client_kwargs["password"] = resolved_pass
                client_kwargs["authSource"] = resolved_auth_source
            self.client = MongoClient(**client_kwargs)

        self.database = self.client[resolved_db]
        self.collection = self.database[resolved_collection]

    def check_connection(self) -> Tuple[bool, Optional[str]]:
        """Ping the MongoDB server and return (is_connected, error_message)."""
        try:
            self.client.admin.command("ping")
            self.last_error = None
            return True, None
        except PyMongoError as exc:
            msg = _sanitize_error_message(exc, self._password)
            self.last_error = msg
            return False, msg
        except Exception as exc:
            msg = _sanitize_error_message(exc, self._password)
            self.last_error = msg
            return False, msg

    def close(self) -> None:
        """Close the MongoClient if it was created by this AnimalShelter instance."""
        if self._owns_client and self.client is not None:
            self.client.close()

    # CRUD Operations

    def create(self, data: Optional[Dict[str, Any]]) -> bool:
        """Insert a single validated document. Returns True on success."""
        if data is None:
            return False
        validated_doc = validate_document(data)
        try:
            self.collection.insert_one(validated_doc)
            self.last_error = None
            return True
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return False

    def read(
        self,
        query: Optional[Dict[str, Any]] = None,
        projection: Optional[Dict[str, int]] = None,
        sort: Optional[List[Tuple[str, int]]] = None,
        limit: Optional[int] = None,
        skip: int = 0,
    ) -> List[Dict[str, Any]]:
        """Query documents safely with optional projection, sort, pagination."""
        validated_query = validate_query(query)

        validated_projection: Optional[Dict[str, int]] = None
        if projection is not None:
            if not isinstance(projection, dict) or not projection:
                raise ValidationError(
                    "projection must be a non-empty dictionary."
                )
            for field, flag in projection.items():
                if field != "_id":
                    validate_field_name(field)
                if flag not in (0, 1, True, False):
                    raise ValidationError(
                        f"Projection value for '{field}' must be 0 or 1."
                    )
            validated_projection = dict(projection)

        validated_sort: Optional[List[Tuple[str, int]]] = None
        if sort is not None:
            if not isinstance(sort, (list, tuple)) or not sort:
                raise ValidationError(
                    "sort must be a non-empty list of (field, direction) tuples."
                )
            validated_sort = []
            for item in sort:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    raise ValidationError(
                        "Each sort entry must be a (field, direction) pair."
                    )
                field, direction = item
                validate_field_name(field)
                if direction not in (ASCENDING, DESCENDING):
                    raise ValidationError(
                        "Sort direction must be pymongo.ASCENDING (1) or pymongo.DESCENDING (-1)."
                    )
                validated_sort.append((field, direction))

        validated_limit: Optional[int] = None
        if limit is not None:
            validated_limit = _parse_positive_int(limit, "limit", minimum=1)
        validated_skip = _parse_positive_int(skip, "skip", minimum=0)

        try:
            cursor = self.collection.find(validated_query, validated_projection)
            if validated_sort is not None:
                cursor = cursor.sort(validated_sort)
            if validated_skip:
                cursor = cursor.skip(validated_skip)
            if validated_limit is not None:
                cursor = cursor.limit(validated_limit)
            results = list(cursor)
            self.last_error = None
            return results
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return []

    def update(
        self,
        query: Optional[Dict[str, Any]],
        new_data: Optional[Dict[str, Any]],
        allow_empty_query: bool = False,
    ) -> int:
        """Update matching documents using $set. Returns modified document count."""
        if query is None or new_data is None:
            return 0
        validated_query = validate_query(query)
        if not validated_query and not allow_empty_query:
            raise ValidationError(
                "Refusing bulk update with an empty query; pass allow_empty_query=True to override."
            )
        validated_data = validate_update_payload(new_data)

        try:
            result = self.collection.update_many(
                validated_query, {"$set": validated_data}
            )
            self.last_error = None
            return int(result.modified_count)
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return 0

    def delete(
        self,
        query: Optional[Dict[str, Any]],
        allow_empty_query: bool = False,
    ) -> int:
        """Delete matching documents. Returns deleted document count."""
        if query is None:
            return 0
        validated_query = validate_query(query)
        if not validated_query and not allow_empty_query:
            raise ValidationError(
                "Refusing bulk delete with an empty query; pass allow_empty_query=True to override."
            )

        try:
            result = self.collection.delete_many(validated_query)
            self.last_error = None
            return int(result.deleted_count)
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return 0

    # Indexing & Query Plan Verification

    def ensure_indexes(self) -> List[str]:
        """Create ESR compound indexes and lookup indexes idempotently.

        Index design rationale:
            - idx_rescue_esr: Follows Equality (animal_type, sex_upon_outcome,
              breed) -> Range (age_upon_outcome_in_weeks) for rescue filters.
            - idx_rescue_datetime: Supports rescue filters combined with
              datetime sorting/range bounds.
            - idx_datetime_breed: Accelerates date-bounded breed aggregations.
            - idx_animal_id: Non-unique lookup index on animal_id (AAC datasets
              may contain repeat intake/outcome records for the same animal).
        """
        index_models = [
            IndexModel(
                [
                    ("animal_type", ASCENDING),
                    ("sex_upon_outcome", ASCENDING),
                    ("breed", ASCENDING),
                    ("age_upon_outcome_in_weeks", ASCENDING),
                ],
                name="idx_rescue_esr",
            ),
            IndexModel(
                [
                    ("animal_type", ASCENDING),
                    ("sex_upon_outcome", ASCENDING),
                    ("datetime", DESCENDING),
                    ("breed", ASCENDING),
                ],
                name="idx_rescue_datetime",
            ),
            IndexModel(
                [("datetime", DESCENDING), ("breed", ASCENDING)],
                name="idx_datetime_breed",
            ),
            IndexModel(
                [("animal_id", ASCENDING)],
                name="idx_animal_id",
                unique=False,
            ),
        ]
        created_names = self.collection.create_indexes(index_models)
        self.last_error = None
        return list(created_names)

    def explain_query(
        self,
        query: Optional[Dict[str, Any]] = None,
        projection: Optional[Dict[str, int]] = None,
        sort: Optional[List[Tuple[str, int]]] = None,
        verbosity: str = "executionStats",
    ) -> Dict[str, Any]:
        """Inspect MongoDB query execution stats to verify IXSCAN vs COLLSCAN."""
        if verbosity not in _EXPLAIN_VERBOSITIES:
            raise ValidationError(
                f"verbosity must be one of {sorted(_EXPLAIN_VERBOSITIES)}."
            )
        validated_query = validate_query(query)

        explain_cmd: Dict[str, Any] = {
            "find": self.collection.name,
            "filter": validated_query,
        }
        if projection is not None:
            explain_cmd["projection"] = dict(projection)
        if sort is not None:
            explain_cmd["sort"] = dict(sort)

        raw_explain: Dict[str, Any]
        try:
            raw_explain = self.database.command(
                {"explain": explain_cmd, "verbosity": verbosity}
            )
        except Exception:
            cursor = self.collection.find(validated_query, projection)
            if sort is not None:
                cursor = cursor.sort(sort)
            raw_explain = cursor.explain()

        self.last_error = None
        return _parse_explain_plan(raw_explain)

    # Aggregation Pipeline Analytics

    def get_top_breeds(
        self,
        rescue_type: str = "reset",
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
        limit: int = 10,
        date_field: str = "datetime",
    ) -> List[Dict[str, Any]]:
        """Aggregate top breeds and average age (weeks) within MongoDB."""
        validated_limit = _parse_positive_int(
            limit, "limit", minimum=1, maximum=100
        )
        match_filter = build_rescue_query(
            rescue_type=rescue_type,
            start_date=start_date,
            end_date=end_date,
            date_field=date_field,
        )

        pipeline: List[Dict[str, Any]] = []
        if match_filter:
            pipeline.append({"$match": match_filter})
        pipeline.extend(
            [
                {
                    "$group": {
                        "_id": {"$ifNull": ["$breed", "Unknown"]},
                        "count": {"$sum": 1},
                        "avg_age_weeks": {"$avg": "$age_upon_outcome_in_weeks"},
                    }
                },
                {"$sort": {"count": -1, "_id": 1}},
                {"$limit": validated_limit},
                {
                    "$project": {
                        "_id": 0,
                        "breed": "$_id",
                        "count": 1,
                        "avg_age_weeks": 1,
                    }
                },
            ]
        )

        try:
            rows = list(self.collection.aggregate(pipeline))
            for row in rows:
                avg_age = row.get("avg_age_weeks")
                if isinstance(avg_age, (int, float)):
                    row["avg_age_weeks"] = round(float(avg_age), 1)
                else:
                    row["avg_age_weeks"] = None
            self.last_error = None
            return rows
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return []

    def get_rescue_category_counts(
        self,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
        date_field: str = "datetime",
    ) -> Dict[str, int]:
        """Compute total and per-rescue-category counts in one $facet round trip."""
        date_filter = build_date_range_filter(
            start_date=start_date, end_date=end_date, date_field=date_field
        )

        pipeline: List[Dict[str, Any]] = []
        if date_filter:
            pipeline.append({"$match": date_filter})

        pipeline.append(
            {
                "$facet": {
                    "total": [{"$count": "count"}],
                    "water": [
                        {"$match": copy.deepcopy(RESCUE_CRITERIA["water"])},
                        {"$count": "count"},
                    ],
                    "mountain": [
                        {"$match": copy.deepcopy(RESCUE_CRITERIA["mountain"])},
                        {"$count": "count"},
                    ],
                    "disaster": [
                        {"$match": copy.deepcopy(RESCUE_CRITERIA["disaster"])},
                        {"$count": "count"},
                    ],
                }
            }
        )

        counts = {"total": 0, "water": 0, "mountain": 0, "disaster": 0}
        try:
            result = list(self.collection.aggregate(pipeline))
            if result:
                facet_doc = result[0]
                for key in counts:
                    bucket = facet_doc.get(key) or []
                    if bucket:
                        counts[key] = int(bucket[0].get("count", 0))
            self.last_error = None
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
        return counts

    def get_rescue_summary(
        self,
        rescue_type: str = "reset",
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
        top_n: int = 10,
        date_field: str = "datetime",
    ) -> Dict[str, Any]:
        """Return multi-dimensional rescue analytics using a single $facet pipeline."""
        validated_top_n = _parse_positive_int(
            top_n, "top_n", minimum=1, maximum=100
        )
        match_filter = build_rescue_query(
            rescue_type=rescue_type,
            start_date=start_date,
            end_date=end_date,
            date_field=date_field,
        )

        pipeline: List[Dict[str, Any]] = []
        if match_filter:
            pipeline.append({"$match": match_filter})

        pipeline.append(
            {
                "$facet": {
                    "overview": [
                        {
                            "$group": {
                                "_id": None,
                                "total_count": {"$sum": 1},
                                "avg_age_weeks": {
                                    "$avg": "$age_upon_outcome_in_weeks"
                                },
                                "min_age_weeks": {
                                    "$min": "$age_upon_outcome_in_weeks"
                                },
                                "max_age_weeks": {
                                    "$max": "$age_upon_outcome_in_weeks"
                                },
                                "distinct_breeds": {"$addToSet": "$breed"},
                            }
                        },
                        {
                            "$project": {
                                "_id": 0,
                                "total_count": 1,
                                "avg_age_weeks": 1,
                                "min_age_weeks": 1,
                                "max_age_weeks": 1,
                                "distinct_breed_count": {
                                    "$size": "$distinct_breeds"
                                },
                            }
                        },
                    ],
                    "top_breeds": [
                        {
                            "$group": {
                                "_id": {"$ifNull": ["$breed", "Unknown"]},
                                "count": {"$sum": 1},
                                "avg_age_weeks": {
                                    "$avg": "$age_upon_outcome_in_weeks"
                                },
                            }
                        },
                        {"$sort": {"count": -1, "_id": 1}},
                        {"$limit": validated_top_n},
                        {
                            "$project": {
                                "_id": 0,
                                "breed": "$_id",
                                "count": 1,
                                "avg_age_weeks": 1,
                            }
                        },
                    ],
                    "outcome_breakdown": [
                        {
                            "$group": {
                                "_id": {"$ifNull": ["$outcome_type", "Unknown"]},
                                "count": {"$sum": 1},
                            }
                        },
                        {"$sort": {"count": -1, "_id": 1}},
                        {"$limit": 8},
                        {
                            "$project": {
                                "_id": 0,
                                "outcome_type": "$_id",
                                "count": 1,
                            }
                        },
                    ],
                    "sex_breakdown": [
                        {
                            "$group": {
                                "_id": {
                                    "$ifNull": ["$sex_upon_outcome", "Unknown"]
                                },
                                "count": {"$sum": 1},
                            }
                        },
                        {"$sort": {"count": -1, "_id": 1}},
                        {
                            "$project": {
                                "_id": 0,
                                "sex_upon_outcome": "$_id",
                                "count": 1,
                            }
                        },
                    ],
                    "animal_type_breakdown": [
                        {
                            "$group": {
                                "_id": {"$ifNull": ["$animal_type", "Unknown"]},
                                "count": {"$sum": 1},
                            }
                        },
                        {"$sort": {"count": -1, "_id": 1}},
                        {
                            "$project": {
                                "_id": 0,
                                "animal_type": "$_id",
                                "count": 1,
                            }
                        },
                    ],
                }
            }
        )

        empty_summary: Dict[str, Any] = {
            "overview": {
                "total_count": 0,
                "avg_age_weeks": None,
                "min_age_weeks": None,
                "max_age_weeks": None,
                "distinct_breed_count": 0,
            },
            "top_breeds": [],
            "outcome_breakdown": [],
            "sex_breakdown": [],
            "animal_type_breakdown": [],
        }

        try:
            result = list(self.collection.aggregate(pipeline))
            if not result:
                self.last_error = None
                return empty_summary

            facet = result[0]
            overview_list = facet.get("overview") or []
            if overview_list:
                ov = overview_list[0]
                for age_key in ("avg_age_weeks", "min_age_weeks", "max_age_weeks"):
                    val = ov.get(age_key)
                    ov[age_key] = (
                        round(float(val), 1)
                        if isinstance(val, (int, float))
                        else None
                    )
                ov["total_count"] = int(ov.get("total_count", 0))
                ov["distinct_breed_count"] = int(
                    ov.get("distinct_breed_count", 0)
                )
            else:
                ov = empty_summary["overview"]

            top_breeds = facet.get("top_breeds") or []
            for row in top_breeds:
                val = row.get("avg_age_weeks")
                row["avg_age_weeks"] = (
                    round(float(val), 1)
                    if isinstance(val, (int, float))
                    else None
                )

            self.last_error = None
            return {
                "overview": ov,
                "top_breeds": top_breeds,
                "outcome_breakdown": facet.get("outcome_breakdown") or [],
                "sex_breakdown": facet.get("sex_breakdown") or [],
                "animal_type_breakdown": facet.get("animal_type_breakdown") or [],
            }
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return empty_summary

    def get_date_bounds(
        self, date_field: str = "datetime"
    ) -> Dict[str, Optional[str]]:
        """Return min/max YYYY-MM-DD bounds across mixed Date/string AAC records."""
        field = validate_field_name(date_field)
        pipeline: List[Dict[str, Any]] = [
            {"$match": {field: {"$exists": True, "$ne": None}}},
            {
                "$facet": {
                    "date_bounds": [
                        {"$match": {field: {"$type": "date"}}},
                        {
                            "$group": {
                                "_id": None,
                                "min_val": {"$min": f"${field}"},
                                "max_val": {"$max": f"${field}"},
                            }
                        },
                    ],
                    "string_bounds": [
                        {"$match": {field: {"$type": "string", "$ne": ""}}},
                        {
                            "$group": {
                                "_id": None,
                                "min_val": {"$min": f"${field}"},
                                "max_val": {"$max": f"${field}"},
                            }
                        },
                    ],
                }
            },
        ]

        candidates_min: List[str] = []
        candidates_max: List[str] = []
        try:
            res = list(self.collection.aggregate(pipeline))
            if res:
                facet = res[0]
                for bucket_name in ("date_bounds", "string_bounds"):
                    bucket = facet.get(bucket_name) or []
                    if bucket:
                        min_s = _coerce_date_str(bucket[0].get("min_val"))
                        max_s = _coerce_date_str(bucket[0].get("max_val"))
                        if min_s:
                            candidates_min.append(min_s)
                        if max_s:
                            candidates_max.append(max_s)
            self.last_error = None
        except PyMongoError as exc:
            self.last_error = _sanitize_error_message(exc, self._password)
            return {"min_date": None, "max_date": None}

        return {
            "min_date": min(candidates_min) if candidates_min else None,
            "max_date": max(candidates_max) if candidates_max else None,
        }
