from __future__ import annotations

import json
import logging
import math
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import psycopg
from dotenv import load_dotenv
from fastapi.exceptions import RequestValidationError
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.sql import Composable, Identifier, SQL

THRESHOLD = 5
ENV_PATH = Path(__file__).with_name(".env")
SERVICE_NAME = "Masked Aggregate Feature Service"
SERVICE_DESCRIPTION = "Privacy-masked aggregate feature service"
ARCGIS_ALIAS_BASE = "/arcgis/rest/services/masked-aggregate/FeatureServer"
ARCGIS_REST_INFO_PATH = "/arcgis/rest/info"
ARCGIS_REST_SERVICES_PATH = "/arcgis/rest/services"
LAYER_ID = 0
LAYER_NAME = "Masked Aggregate"
OBJECT_ID_FIELD = "OBJECTID"
TABLE_NAME = "person_events"
MAX_RECORD_COUNT = 2000
MAX_RECORD_COUNT_FACTOR = 1
SPATIAL_REFERENCE = {"wkid": 4326, "latestWkid": 4326}
WEB_MERCATOR_SPATIAL_REFERENCE = {"wkid": 102100, "latestWkid": 3857}
STATIC_EXTENT = {
    "xmin": 103.7,
    "ymin": 1.2,
    "xmax": 104.0,
    "ymax": 1.5,
    "spatialReference": SPATIAL_REFERENCE,
}
ALLOWED_FIELDS = {OBJECT_ID_FIELD, "postal_code", "count_display"}
DISTINCT_ALLOWED_COLUMNS = {"gender", "level"}
UNIQUE_ID_FIELD = {"name": OBJECT_ID_FIELD, "isSystemMaintained": True}
FIELD_DEFINITIONS = [
    {
        "name": OBJECT_ID_FIELD,
        "type": "esriFieldTypeOID",
        "alias": OBJECT_ID_FIELD,
        "sqlType": "sqlTypeInteger",
        "domain": None,
        "editable": False,
        "nullable": False,
        "defaultValue": None,
        "modelName": "System-maintained ObjectID",
    },
    {
        "name": "postal_code",
        "type": "esriFieldTypeString",
        "alias": "Postal Code",
        "sqlType": "sqlTypeNVarchar",
        "length": 20,
        "domain": None,
        "editable": False,
        "nullable": True,
        "defaultValue": None,
        "modelName": "postal_code",
    },
    {
        "name": "count_display",
        "type": "esriFieldTypeString",
        "alias": "Count",
        "sqlType": "sqlTypeNVarchar",
        "length": 20,
        "domain": None,
        "editable": False,
        "nullable": True,
        "defaultValue": None,
        "modelName": "count_display",
    },
]
GEOMETRY_FIELD = {
    "name": "Shape",
    "type": "esriFieldTypeGeometry",
    "alias": "Shape",
    "sqlType": "sqlTypeGeometry",
    "domain": None,
    "editable": False,
    "nullable": True,
    "defaultValue": None,
    "modelName": "Geometry",
}
FILTER_FIELD_DEFINITIONS = [
    {
        "name": "gender",
        "type": "esriFieldTypeString",
        "alias": "Gender",
        "sqlType": "sqlTypeNVarchar",
        "length": 1,
        "domain": None,
        "editable": False,
        "nullable": True,
        "defaultValue": None,
        "modelName": "gender",
    },
    {
        "name": "level",
        "type": "esriFieldTypeString",
        "alias": "Level",
        "sqlType": "sqlTypeNVarchar",
        "length": 2,
        "domain": None,
        "editable": False,
        "nullable": True,
        "defaultValue": None,
        "modelName": "level",
    },
]
DRAWING_INFO = {
    "renderer": {
        "type": "simple",
        "symbol": {
            "type": "esriSMS",
            "style": "esriSMSCircle",
            "color": [0, 122, 194, 255],
            "size": 10,
            "angle": 0,
            "xoffset": 0,
            "yoffset": 0,
            "outline": {
                "color": [255, 255, 255, 255],
                "width": 1,
            },
        },
    },
    "transparency": 0,
    "labelingInfo": None,
}
ADVANCED_QUERY_CAPABILITIES = {
    "supportsPagination": True,
    "supportsTrueCurve": False,
    "supportsQueryWithDistance": False,
    "supportsReturningQueryExtent": False,
    "supportsStatistics": False,
    "supportsOrderBy": True,
    "supportsDistinct": True,
    "supportsQueryWithResultType": False,
    "supportsSqlExpression": False,
    "supportsAdvancedQueryRelated": False,
    "supportsCountDistinct": False,
    "supportsLod": False,
    "supportsQueryAnalytic": False,
    "supportsPercentileStatistics": False,
    "supportsReturningGeometryCentroid": False,
}
QUERY_LOGGER = logging.getLogger("masked_aggregate.query")
QUERY_LOGGER.setLevel(logging.INFO)

load_dotenv(ENV_PATH)


class ArcGISJSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


def _cors_origins() -> list[str]:
    raw_value = os.environ.get("CORS_ALLOW_ORIGINS", "*")
    return [value.strip() for value in raw_value.split(",") if value.strip()]


app = FastAPI(title=SERVICE_NAME, default_response_class=ArcGISJSONResponse)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def arcgis_error_payload(
    status_code: int,
    details: str | list[str],
    *,
    message: str = "Unable to complete operation.",
) -> dict[str, Any]:
    detail_list = [details] if isinstance(details, str) else details
    return {
        "error": {
            "code": status_code,
            "message": message,
            "details": detail_list,
        }
    }


@app.exception_handler(HTTPException)
async def handle_http_exception(_: Request, exc: HTTPException) -> ArcGISJSONResponse:
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        payload = exc.detail
    else:
        payload = arcgis_error_payload(exc.status_code, str(exc.detail))
    return ArcGISJSONResponse(status_code=exc.status_code, content=payload)


@app.exception_handler(RequestValidationError)
async def handle_validation_exception(
    _: Request, exc: RequestValidationError
) -> ArcGISJSONResponse:
    details = [error.get("msg", "Invalid request.") for error in exc.errors()]
    return ArcGISJSONResponse(
        status_code=400,
        content=arcgis_error_payload(400, details),
    )


@app.exception_handler(Exception)
async def handle_unexpected_exception(_: Request, exc: Exception) -> ArcGISJSONResponse:
    return ArcGISJSONResponse(
        status_code=500,
        content=arcgis_error_payload(500, "Internal server error."),
    )


def get_database_url() -> str:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise HTTPException(
            status_code=500,
            detail="DATABASE_URL is not configured for the feature service.",
        )
    return database_url


def parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"true", "1", "yes"}


def parse_int(value: str | None, *, default: int) -> int:
    if value is None or not value.strip():
        return default

    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid integer value: {value}"
        ) from exc

    if parsed < 0:
        raise HTTPException(
            status_code=400, detail=f"Expected a non-negative integer: {value}"
        )
    return parsed


def parse_non_negative_int(value: str | None, *, default: int) -> int:
    if value is None or value == "":
        return default

    try:
        parsed = int(str(value), 10)
    except (TypeError, ValueError):
        return default

    return parsed if parsed >= 0 else default


def parse_out_sr(value: str | None) -> dict[str, int]:
    if value is None or not value.strip():
        return SPATIAL_REFERENCE

    candidate = value.strip()

    if candidate.startswith("{"):
        try:
            decoded = json.loads(candidate)
        except (ValueError, TypeError):
            decoded = None

        if isinstance(decoded, dict):
            wkid = decoded.get("wkid")
            if not wkid:
                wkid = decoded.get("latestWkid")

            if wkid is not None:
                try:
                    wkid = int(wkid)
                except (TypeError, ValueError):
                    wkid = None
            else:
                wkid = None

            if wkid in {102100, 3857}:
                return WEB_MERCATOR_SPATIAL_REFERENCE
            if wkid == 4326:
                return SPATIAL_REFERENCE
            return SPATIAL_REFERENCE

    if candidate in {"3857", "102100"}:
        return WEB_MERCATOR_SPATIAL_REFERENCE

    return SPATIAL_REFERENCE


def project_point_to_spatial_reference(
    x_value: float,
    y_value: float,
    spatial_reference: dict[str, int],
) -> tuple[float, float]:
    if spatial_reference["wkid"] == 4326:
        return x_value, y_value

    longitude = max(min(x_value, 180.0), -180.0)
    latitude = max(min(y_value, 89.999999), -89.999999)
    x_projected = longitude * 20037508.34 / 180.0
    y_projected = math.log(math.tan((90.0 + latitude) * math.pi / 360.0))
    y_projected = y_projected * 20037508.34 / math.pi
    return x_projected, y_projected


def project_extent_to_spatial_reference(
    extent: dict[str, Any],
    spatial_reference: dict[str, int],
) -> dict[str, Any]:
    xmin, ymin = project_point_to_spatial_reference(
        extent["xmin"], extent["ymin"], spatial_reference
    )
    xmax, ymax = project_point_to_spatial_reference(
        extent["xmax"], extent["ymax"], spatial_reference
    )
    return {
        "xmin": min(xmin, xmax),
        "ymin": min(ymin, ymax),
        "xmax": max(xmin, xmax),
        "ymax": max(ymin, ymax),
        "spatialReference": spatial_reference,
    }


def require_supported_format(value: str | None) -> None:
    if value is None:
        return

    if value.lower() not in {"json", "pjson"}:
        raise HTTPException(
            status_code=400,
            detail="Unsupported format. Only f=json and f=pjson are supported.",
        )


def normalize_where(value: str | None) -> str:
    if value is None:
        return ""
    return value.strip()


def is_select_all_where(value: str | None) -> bool:
    if value is None or value == "":
        return True

    normalized = str(value).replace(" ", "")
    while (
        normalized.startswith("(") and normalized.endswith(")") and len(normalized) >= 2
    ):
        normalized = normalized[1:-1]

    return normalized.lower() == "1=1"


FILTERABLE_COLUMNS = {"gender", "level"}


def _parse_quoted_literal(text: str) -> str | None:
    match = re.fullmatch(r"'(?P<value>[^']*)'", text.strip())
    if not match:
        return None
    return match.group("value")


def _parse_quoted_literal_list(text: str) -> list[str] | None:
    items = [item.strip() for item in text.split(",")]
    if not items or any(not item for item in items):
        return None
    values: list[str] = []
    for item in items:
        value = _parse_quoted_literal(item)
        if value is None:
            return None
        values.append(value)
    return values


def parse_where_clause(where: str | None) -> list[tuple[str, str, Any]]:
    """Parse an AND-combined where clause into (column, operator, value) filters.

    Supported grammar, per AND-combined clause:
      - <col> = 'value'
      - <col> <> 'value'
      - <col> IN ('v1', 'v2', ...)
      - <col> NOT IN ('v1', 'v2', ...)
      - <col> IS NULL
      - <col> IS NOT NULL
      - event_date >= 'YYYY-MM-DD'
    <col> must be one of FILTERABLE_COLUMNS (gender, level) for every operator
    except event_date's >=. No OR/nesting is supported. gender/level values are
    upper-cased to match how they are stored.
    """
    if is_select_all_where(where):
        return []

    def _strip_wrapping_parens(clause: str) -> str:
        clause = clause.strip()
        while clause.startswith("(") and clause.endswith(")") and len(clause) >= 2:
            clause = clause[1:-1].strip()
        return clause

    clauses = [
        _strip_wrapping_parens(clause)
        for clause in re.split(r"\s+AND\s+", where or "", flags=re.IGNORECASE)
    ]

    filters: list[tuple[str, str, Any]] = []
    for clause in clauses:
        matched = False
        for column in FILTERABLE_COLUMNS:
            if re.fullmatch(rf"{column}\s+IS\s+NOT\s+NULL", clause, re.IGNORECASE):
                filters.append((column, "IS NOT NULL", None))
                matched = True
                break
            if re.fullmatch(rf"{column}\s+IS\s+NULL", clause, re.IGNORECASE):
                filters.append((column, "IS NULL", None))
                matched = True
                break

            not_in_match = re.fullmatch(
                rf"{column}\s+NOT\s+IN\s*\((?P<values>.*)\)", clause, re.IGNORECASE
            )
            if not_in_match:
                values = _parse_quoted_literal_list(not_in_match.group("values"))
                if values is not None:
                    filters.append((column, "NOT IN", [v.upper() for v in values]))
                    matched = True
                    break

            in_match = re.fullmatch(
                rf"{column}\s+IN\s*\((?P<values>.*)\)", clause, re.IGNORECASE
            )
            if in_match:
                values = _parse_quoted_literal_list(in_match.group("values"))
                if values is not None:
                    filters.append((column, "IN", [v.upper() for v in values]))
                    matched = True
                    break

            ne_match = re.fullmatch(
                rf"{column}\s*<>\s*(?P<literal>'.*')", clause, re.IGNORECASE
            )
            if ne_match:
                value = _parse_quoted_literal(ne_match.group("literal"))
                if value is not None:
                    filters.append((column, "<>", value.upper()))
                    matched = True
                    break

            eq_match = re.fullmatch(
                rf"{column}\s*=\s*(?P<literal>'.*')", clause, re.IGNORECASE
            )
            if eq_match:
                value = _parse_quoted_literal(eq_match.group("literal"))
                if value is not None:
                    filters.append((column, "=", value.upper()))
                    matched = True
                    break

        if matched:
            continue

        date_match = re.fullmatch(
            r"event_date\s*>=\s*(?:DATE\s+)?'(?P<value>\d{4}-\d{2}-\d{2})'",
            clause,
            re.IGNORECASE,
        )
        if date_match:
            filters.append(("event_date", ">=", date_match.group("value")))
            continue

        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported where clause. Accepts AND-combined filters on gender/level "
                "(=, <>, IN, NOT IN, IS NULL, IS NOT NULL) and event_date >= 'YYYY-MM-DD'."
            ),
        )

    return filters


def build_where_sql(
    filters: list[tuple[str, str, Any]],
) -> tuple[Composable, list[Any]]:
    clauses: list[Composable] = [SQL("1=1")]
    params: list[Any] = []
    for column, operator, value in filters:
        col_ident = Identifier(column)
        if operator == "IS NULL":
            clauses.append(SQL("{col} IS NULL").format(col=col_ident))
        elif operator == "IS NOT NULL":
            clauses.append(SQL("{col} IS NOT NULL").format(col=col_ident))
        elif operator == "=":
            clauses.append(SQL("{col} = %s").format(col=col_ident))
            params.append(value)
        elif operator == "<>":
            clauses.append(SQL("{col} <> %s").format(col=col_ident))
            params.append(value)
        elif operator == ">=":
            clauses.append(SQL("{col} >= %s").format(col=col_ident))
            params.append(value)
        elif operator == "IN":
            placeholders = SQL(", ").join(SQL("%s") for _ in value)
            clauses.append(
                SQL("{col} IN ({vals})").format(col=col_ident, vals=placeholders)
            )
            params.extend(value)
        elif operator == "NOT IN":
            placeholders = SQL(", ").join(SQL("%s") for _ in value)
            clauses.append(
                SQL("{col} NOT IN ({vals})").format(col=col_ident, vals=placeholders)
            )
            params.extend(value)
        else:
            raise AssertionError(f"Unhandled where-clause operator: {operator}")
    return SQL(" AND ").join(clauses), params


def parse_out_fields(value: str | None) -> list[str]:
    if value is None or not value.strip() or value.strip() == "*":
        return [field["name"] for field in FIELD_DEFINITIONS]

    requested_fields = [
        field.strip() for field in str(value).split(",") if field.strip()
    ]
    allowed_lookup = {field.lower(): field for field in ALLOWED_FIELDS}
    resolved_fields = [
        allowed_lookup[field.lower()]
        for field in requested_fields
        if field.lower() in allowed_lookup
    ]

    if OBJECT_ID_FIELD not in resolved_fields:
        resolved_fields.insert(0, OBJECT_ID_FIELD)

    if not resolved_fields:
        return [OBJECT_ID_FIELD]

    return list(dict.fromkeys(resolved_fields))


def parse_object_ids(raw: str | None) -> list[int] | None:
    if raw is None:
        return None
    if raw == "":
        return []

    parsed_ids: list[int] = []
    for value in str(raw).split(","):
        candidate = value.strip()
        if not candidate:
            continue
        try:
            parsed_ids.append(int(candidate, 10))
        except ValueError:
            continue
    return parsed_ids


def apply_object_id_filter(
    rows: list[dict[str, Any]], raw_object_ids: str | None
) -> list[dict[str, Any]]:
    object_ids = parse_object_ids(raw_object_ids)
    if object_ids is None:
        return rows

    id_set = set(object_ids)
    return [row for row in rows if row[OBJECT_ID_FIELD] in id_set]


def apply_ordering(
    rows: list[dict[str, Any]], raw_order_by_fields: str | None
) -> list[dict[str, Any]]:
    if not raw_order_by_fields:
        return sorted(rows, key=lambda row: int(row[OBJECT_ID_FIELD]))

    clauses = [
        clause.strip()
        for clause in str(raw_order_by_fields).split(",")
        if clause.strip()
    ]
    if not clauses:
        return sorted(rows, key=lambda row: int(row[OBJECT_ID_FIELD]))

    first_clause = clauses[0]
    parts = first_clause.split()
    field_name = parts[0].lower()
    descending = len(parts) > 1 and parts[1].lower() == "desc"

    if field_name == OBJECT_ID_FIELD.lower():
        return sorted(
            rows, key=lambda row: int(row[OBJECT_ID_FIELD]), reverse=descending
        )

    return sorted(rows, key=lambda row: int(row[OBJECT_ID_FIELD]))


async def read_request_params(
    request: Request,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    query_params: dict[str, str] = dict(request.query_params)
    body_params: dict[str, str] = {}
    if request.method == "POST":
        content_type = request.headers.get("content-type", "")
        if content_type.startswith("application/json"):
            body = await request.json()
            if isinstance(body, dict):
                body_params = {
                    key: str(value) for key, value in body.items() if value is not None
                }
        else:
            raw_body = (await request.body()).decode()
            parsed = parse_qs(raw_body, keep_blank_values=True)
            body_params = {key: values[-1] for key, values in parsed.items()}

    merged_params = {**query_params, **body_params}
    return merged_params, query_params, body_params


def log_query_request(event: dict[str, Any]) -> None:
    QUERY_LOGGER.info(json.dumps(event, sort_keys=True, default=str))


def get_extent(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    sql = SQL(
        "SELECT MIN(x) AS xmin, MIN(y) AS ymin, MAX(x) AS xmax, MAX(y) AS ymax FROM {}"
    ).format(Identifier(TABLE_NAME))
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()

    if not row or row["xmin"] is None:
        return {
            "xmin": 0,
            "ymin": 0,
            "xmax": 0,
            "ymax": 0,
            "spatialReference": SPATIAL_REFERENCE,
        }

    return {
        "xmin": row["xmin"],
        "ymin": row["ymin"],
        "xmax": row["xmax"],
        "ymax": row["ymax"],
        "spatialReference": SPATIAL_REFERENCE,
    }


def get_initial_extent(extent: dict[str, Any]) -> dict[str, Any]:
    return dict(extent)


def static_extent() -> dict[str, Any]:
    return deepcopy(STATIC_EXTENT)


def validated_field_definitions() -> list[dict[str, Any]]:
    if not isinstance(FIELD_DEFINITIONS, list) or not FIELD_DEFINITIONS:
        raise RuntimeError("Layer metadata fields must be a non-empty array.")

    oid_fields = [
        field for field in FIELD_DEFINITIONS if field.get("type") == "esriFieldTypeOID"
    ]
    if len(oid_fields) != 1:
        raise RuntimeError(
            "Layer metadata must define exactly one esriFieldTypeOID field."
        )

    oid_field = oid_fields[0]
    if oid_field.get("name") != OBJECT_ID_FIELD:
        raise RuntimeError("The OID field name must match objectIdField.")

    return deepcopy(FIELD_DEFINITIONS)


def fetch_aggregated_rows(
    connection: psycopg.Connection[Any],
    *,
    where: str | None,
    threshold: int = THRESHOLD,
) -> list[dict[str, Any]]:
    filters = parse_where_clause(where)
    where_sql, filter_params = build_where_sql(filters)
    params: list[Any] = [threshold, *filter_params]

    sql = SQL("""
        WITH aggregated AS (
            SELECT
              postal_code,
              CASE
                WHEN COUNT(*) < %s THEN '<5'
                ELSE CAST(COUNT(*) AS TEXT)
              END AS count_display,
              MIN(x) AS x,
              MIN(y) AS y
            FROM {}
            WHERE {}
            GROUP BY postal_code
        )
        SELECT
          ROW_NUMBER() OVER (ORDER BY postal_code) AS {},
          postal_code,
          count_display,
          x,
          y
        FROM aggregated
        ORDER BY postal_code
    """).format(Identifier(TABLE_NAME), where_sql, Identifier(OBJECT_ID_FIELD))

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchall())


def fetch_distinct_values(
    connection: psycopg.Connection[Any],
    *,
    column: str,
    where: str | None,
) -> list[Any]:
    filters = parse_where_clause(where)
    where_sql, params = build_where_sql(filters)
    sql = SQL(
        "SELECT DISTINCT {col} AS value FROM {tbl} "
        "WHERE {where} AND {col} IS NOT NULL ORDER BY {col}"
    ).format(col=Identifier(column), tbl=Identifier(TABLE_NAME), where=where_sql)
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql, params)
        return [row["value"] for row in cursor.fetchall()]


def resolve_distinct_column(raw_out_fields: str | None) -> str:
    requested = [f.strip() for f in str(raw_out_fields or "").split(",") if f.strip()]
    lookup = {c.lower(): c for c in DISTINCT_ALLOWED_COLUMNS}
    for field in requested:
        if field.lower() in lookup:
            return lookup[field.lower()]
    raise HTTPException(
        status_code=400,
        detail="Distinct values are supported only for the gender and level fields.",
    )


def build_features(
    rows: list[dict[str, Any]],
    *,
    out_fields: list[str],
    return_geometry: bool,
    spatial_reference: dict[str, int],
) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    for row in rows:
        feature: dict[str, Any] = {
            "attributes": {field: row[field] for field in out_fields},
        }
        if return_geometry:
            geometry_x, geometry_y = project_point_to_spatial_reference(
                row["x"], row["y"], spatial_reference
            )
            feature["geometry"] = {
                "x": geometry_x,
                "y": geometry_y,
            }
        features.append(feature)
    return features


def build_unique_value_symbol() -> dict[str, Any]:
    return deepcopy(DRAWING_INFO["renderer"]["symbol"])


def layer_metadata() -> dict[str, Any]:
    extent = static_extent()
    return {
        "currentVersion": 11.3,
        "id": LAYER_ID,
        "name": LAYER_NAME,
        "type": "Feature Layer",
        "serviceItemId": "",
        "parentLayer": None,
        "defaultVisibility": True,
        "minScale": 0,
        "maxScale": 0,
        "displayField": "postal_code",
        "description": "Masked aggregate counts by postal code.",
        "copyrightText": "",
        "editingInfo": None,
        "relationships": [],
        "isDataVersioned": False,
        "isDataArchived": False,
        "hasContingentValuesDefinition": False,
        "supportsAppend": False,
        "supportsCalculate": False,
        "supportsASyncCalculate": False,
        "supportsTruncate": False,
        "supportsAttachmentsByUploadId": False,
        "supportsAttachmentsResizing": False,
        "objectIdField": OBJECT_ID_FIELD,
        "uniqueIdField": UNIQUE_ID_FIELD,
        "globalIdField": "",
        "typeIdField": "",
        "subtypeField": "",
        "geometryType": "esriGeometryPoint",
        "spatialReference": SPATIAL_REFERENCE,
        "fields": validated_field_definitions() + deepcopy(FILTER_FIELD_DEFINITIONS),
        "geometryField": GEOMETRY_FIELD,
        "sourceSpatialReference": SPATIAL_REFERENCE,
        "drawingInfo": DRAWING_INFO,
        "hasM": False,
        "hasZ": False,
        "allowGeometryUpdates": False,
        "hasAttachments": False,
        "htmlPopupType": "esriServerHTMLPopupTypeAsHTMLText",
        "supportsValidateSql": False,
        "supportsCoordinatesQuantization": False,
        "supportsFieldDescriptionProperty": False,
        "supportsQuantizationEditMode": False,
        "supportsColumnStoreIndex": False,
        "supportsApplyEditsWithGlobalIds": False,
        "supportsReturningQueryGeometry": True,
        "hasGeometryProperties": True,
        "types": [],
        "templates": [],
        "indexes": [],
        "capabilities": "Query",
        "maxRecordCount": MAX_RECORD_COUNT,
        "standardMaxRecordCount": MAX_RECORD_COUNT,
        "tileMaxRecordCount": MAX_RECORD_COUNT,
        "maxRecordCountFactor": MAX_RECORD_COUNT_FACTOR,
        "supportedQueryFormats": "JSON",
        "supportsAdvancedQueries": True,
        "supportsStatistics": False,
        "supportsExceedsLimitStatistics": False,
        "supportsRollbackOnFailureParameter": False,
        "advancedQueryCapabilities": ADVANCED_QUERY_CAPABILITIES,
        "useStandardizedQueries": True,
        "objectIdFieldContainsHashValue": False,
        "dateFieldsTimeReference": {"timeZone": "UTC", "respectsDaylightSaving": False},
        "extent": extent,
    }


def feature_service_metadata() -> dict[str, Any]:
    extent = static_extent()
    initial_extent = get_initial_extent(extent)
    return {
        "currentVersion": 11.3,
        "serviceDescription": SERVICE_DESCRIPTION,
        "mapName": "Layers",
        "description": SERVICE_DESCRIPTION,
        "supportsDynamicLayers": False,
        "hasVersionedData": False,
        "hasArchivedData": False,
        "supportsDisconnectedEditing": False,
        "supportsDatumTransformation": False,
        "supportsRelationshipsResource": False,
        "supportsReturnServiceEditsOption": False,
        "supportsQueryDataElements": False,
        "datesInUnknownTimezone": False,
        "syncEnabled": False,
        "supportedQueryFormats": "JSON",
        "supportedExportFormats": "",
        "maxRecordCount": MAX_RECORD_COUNT,
        "maxRecordCountFactor": MAX_RECORD_COUNT_FACTOR,
        "capabilities": "Query",
        "copyrightText": "",
        "spatialReference": SPATIAL_REFERENCE,
        "initialExtent": initial_extent,
        "fullExtent": extent,
        "allowGeometryUpdates": False,
        "supportsTrueCurve": False,
        "units": "esriDecimalDegrees",
        "documentInfo": {
            "Title": SERVICE_NAME,
            "Author": "backend-masking",
            "Comments": SERVICE_DESCRIPTION,
            "Subject": SERVICE_NAME,
            "Category": "",
            "Keywords": "masked,aggregate,feature service",
        },
        "layers": [
            {
                "id": LAYER_ID,
                "name": LAYER_NAME,
                "parentLayerId": -1,
                "defaultVisibility": True,
                "subLayerIds": None,
                "minScale": 0,
                "maxScale": 0,
                "type": "Feature Layer",
                "geometryType": "esriGeometryPoint",
            }
        ],
        "tables": [],
        "relationships": [],
        "enableZDefaults": False,
        "allowUpdateWithoutMValues": False,
        "referenceScale": 0,
    }


def arcgis_rest_info_metadata() -> dict[str, Any]:
    return {
        "currentVersion": 11.3,
        "fullVersion": "11.3",
        "soapUrl": None,
        "secureSoapUrl": None,
        "authInfo": {
            "isTokenBasedSecurity": False,
            "tokenServicesUrl": None,
            "shortLivedTokenValidity": 60,
        },
    }


def arcgis_rest_services_metadata() -> dict[str, Any]:
    return {
        "currentVersion": 11.3,
        "folders": [],
        "services": [
            {
                "name": "masked-aggregate",
                "type": "FeatureServer",
            }
        ],
    }


@app.get("/")
def root() -> dict[str, str]:
    return {"service": SERVICE_NAME, "status": "ok"}


@app.get("/healthz")
def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


@app.api_route(ARCGIS_REST_INFO_PATH, methods=["GET", "HEAD"])
@app.api_route(f"{ARCGIS_REST_INFO_PATH}/", methods=["GET", "HEAD"])
def arcgis_rest_info(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    return arcgis_rest_info_metadata()


@app.api_route(ARCGIS_REST_SERVICES_PATH, methods=["GET", "HEAD"])
@app.api_route(f"{ARCGIS_REST_SERVICES_PATH}/", methods=["GET", "HEAD"])
def arcgis_rest_services(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    return arcgis_rest_services_metadata()


@app.api_route("/FeatureServer", methods=["GET", "HEAD"])
@app.api_route("/FeatureServer/", methods=["GET", "HEAD"])
@app.api_route(ARCGIS_ALIAS_BASE, methods=["GET", "HEAD"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/", methods=["GET", "HEAD"])
def feature_service_root(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    return feature_service_metadata()


@app.api_route("/FeatureServer/0", methods=["GET", "HEAD"])
@app.api_route("/FeatureServer/0/", methods=["GET", "HEAD"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0", methods=["GET", "HEAD"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0/", methods=["GET", "HEAD"])
def feature_service_layer(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    return layer_metadata()


@app.api_route("/FeatureServer/0/query", methods=["GET", "POST"])
@app.api_route("/FeatureServer/0/query/", methods=["GET", "POST"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0/query", methods=["GET", "POST"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0/query/", methods=["GET", "POST"])
async def feature_service_query(request: Request) -> dict[str, Any]:
    params, query_params, body_params = await read_request_params(request)
    log_event: dict[str, Any] = {
        "handler": "feature_service_query",
        "method": request.method,
        "query_params": query_params,
        "post_form_params": body_params,
        "merged_params": params,
        "where": params.get("where"),
        "raw_where": params.get("where"),
        "raw_outFields": params.get("outFields"),
        "raw_objectIds": params.get("objectIds"),
        "geometry": params.get("geometry"),
        "geometryType": params.get("geometryType"),
        "inSR": params.get("inSR"),
        "outSR": params.get("outSR"),
        "spatialRel": params.get("spatialRel"),
        "returnGeometry": params.get("returnGeometry"),
        "returnCountOnly": params.get("returnCountOnly"),
        "returnIdsOnly": params.get("returnIdsOnly"),
        "returnExtentOnly": params.get("returnExtentOnly"),
        "returnDistinctValues": params.get("returnDistinctValues"),
        "objectIds": params.get("objectIds"),
        "resultOffset": params.get("resultOffset"),
        "resultRecordCount": params.get("resultRecordCount"),
        "orderByFields": params.get("orderByFields"),
    }

    try:
        require_supported_format(params.get("f"))

        response_spatial_reference = parse_out_sr(params.get("outSR"))
        return_geometry = parse_bool(params.get("returnGeometry"), default=True)
        return_count_only = parse_bool(params.get("returnCountOnly"), default=False)
        return_ids_only = parse_bool(params.get("returnIdsOnly"), default=False)
        return_extent_only = parse_bool(params.get("returnExtentOnly"), default=False)
        return_distinct = parse_bool(params.get("returnDistinctValues"), default=False)
        result_offset = parse_non_negative_int(params.get("resultOffset"), default=0)
        result_record_count = parse_non_negative_int(
            params.get("resultRecordCount"), default=MAX_RECORD_COUNT
        )
        result_record_count = min(result_record_count, MAX_RECORD_COUNT)
        out_fields = parse_out_fields(params.get("outFields"))
        normalized_where = normalize_where(params.get("where"))

        if return_distinct:
            column = resolve_distinct_column(params.get("outFields"))
            with psycopg.connect(get_database_url()) as connection:
                distinct_values = fetch_distinct_values(
                    connection, column=column, where=normalized_where
                )
            field_def = next(
                deepcopy(field)
                for field in FILTER_FIELD_DEFINITIONS
                if field["name"] == column
            )
            payload = {
                "objectIdFieldName": OBJECT_ID_FIELD,
                "uniqueIdField": UNIQUE_ID_FIELD,
                "globalIdFieldName": "",
                "fields": [field_def],
                "features": [
                    {"attributes": {column: value}} for value in distinct_values
                ],
            }
            log_event.update(
                {
                    "response_feature_count": len(payload["features"]),
                    "response_spatial_reference": None,
                    "response_status": 200,
                }
            )
            log_query_request(log_event)
            return payload

        with psycopg.connect(get_database_url()) as connection:
            rows = fetch_aggregated_rows(connection, where=normalized_where)

        rows = apply_object_id_filter(rows, params.get("objectIds"))
        rows = apply_ordering(rows, params.get("orderByFields"))

        rows_before_pagination = len(rows)

        total_count = rows_before_pagination
        paged_rows = rows[result_offset : result_offset + result_record_count]
        rows_after_pagination = len(paged_rows)

        log_event.update(
            {
                "rows_before_pagination": rows_before_pagination,
                "rows_after_pagination": rows_after_pagination,
            }
        )

        if return_count_only:
            payload = {"count": total_count}
            log_event.update(
                {
                    "response_feature_count": 0,
                    "response_spatial_reference": None,
                    "response_status": 200,
                }
            )
            log_query_request(log_event)
            return payload

        if return_ids_only:
            payload = {
                "objectIdFieldName": OBJECT_ID_FIELD,
                "objectIds": [row[OBJECT_ID_FIELD] for row in rows],
            }
            log_event.update(
                {
                    "response_feature_count": 0,
                    "response_spatial_reference": None,
                    "response_status": 200,
                }
            )
            log_query_request(log_event)
            return payload

        if return_extent_only:
            payload = {
                "extent": project_extent_to_spatial_reference(
                    static_extent(), response_spatial_reference
                )
            }
            log_event.update(
                {
                    "response_feature_count": 0,
                    "response_spatial_reference": payload["extent"]["spatialReference"],
                    "response_status": 200,
                }
            )
            log_query_request(log_event)
            return payload

        selected_fields = [
            field for field in FIELD_DEFINITIONS if field["name"] in out_fields
        ]
        payload = {
            "objectIdFieldName": OBJECT_ID_FIELD,
            "uniqueIdField": UNIQUE_ID_FIELD,
            "globalIdFieldName": "",
            "geometryType": "esriGeometryPoint",
            "spatialReference": response_spatial_reference,
            "fields": selected_fields,
            "features": build_features(
                paged_rows,
                out_fields=out_fields,
                return_geometry=return_geometry,
                spatial_reference=response_spatial_reference,
            ),
            "exceededTransferLimit": total_count > result_offset + len(paged_rows),
        }
        log_event.update(
            {
                "response_feature_count": len(payload["features"]),
                "returned_features": len(payload["features"]),
                "response_spatial_reference": payload["spatialReference"],
                "response_status": 200,
            }
        )
        log_query_request(log_event)
        return payload
    except HTTPException as exc:
        log_event.update(
            {
                "response_feature_count": 0,
                "response_spatial_reference": None,
                "response_status": exc.status_code,
                "exception": str(exc.detail),
            }
        )
        log_query_request(log_event)
        raise
    except Exception as exc:
        log_event.update(
            {
                "response_feature_count": 0,
                "response_spatial_reference": None,
                "response_status": 500,
                "exception": repr(exc),
            }
        )
        log_query_request(log_event)
        raise


@app.api_route("/FeatureServer/0/generateRenderer", methods=["GET", "POST"])
@app.api_route("/FeatureServer/0/generateRenderer/", methods=["GET", "POST"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0/generateRenderer", methods=["GET", "POST"])
@app.api_route(f"{ARCGIS_ALIAS_BASE}/0/generateRenderer/", methods=["GET", "POST"])
async def feature_service_generate_renderer(request: Request) -> dict[str, Any]:
    params, _, _ = await read_request_params(request)
    require_supported_format(params.get("f"))

    classification_def_raw = params.get("classificationDef")
    if not classification_def_raw:
        raise HTTPException(status_code=400, detail="classificationDef is required.")

    try:
        classification_def = json.loads(classification_def_raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="classificationDef must be valid JSON."
        ) from exc

    if not isinstance(classification_def, dict):
        raise HTTPException(
            status_code=400, detail="classificationDef must be a JSON object."
        )

    unique_value_fields = classification_def.get("uniqueValueFields") or []
    if not unique_value_fields or not isinstance(unique_value_fields, list):
        raise HTTPException(
            status_code=400, detail="classificationDef.uniqueValueFields is required."
        )

    column = resolve_distinct_column(str(unique_value_fields[0]))
    normalized_where = normalize_where(params.get("where"))

    with psycopg.connect(get_database_url()) as connection:
        distinct_values = fetch_distinct_values(
            connection, column=column, where=normalized_where
        )

    return {
        "type": "uniqueValue",
        "field1": column,
        "field2": None,
        "field3": None,
        "fieldDelimiter": ", ",
        "defaultSymbol": None,
        "defaultLabel": "Other",
        "uniqueValueInfos": [
            {
                "value": value,
                "label": str(value),
                "description": "",
                "symbol": build_unique_value_symbol(),
            }
            for value in distinct_values
        ],
    }
