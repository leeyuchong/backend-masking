from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from psycopg.rows import dict_row
from psycopg.sql import Identifier, SQL

THRESHOLD = 5
ENV_PATH = Path(__file__).with_name(".env")
SERVICE_NAME = "Masked Aggregate Feature Service"
LAYER_ID = 0
LAYER_NAME = "Masked Counts by Postal Code"
OBJECT_ID_FIELD = "OBJECTID"
TABLE_NAME = "person_events"
MAX_RECORD_COUNT = 2000
SPATIAL_REFERENCE = {"wkid": 4326, "latestWkid": 4326}
ALLOWED_FIELDS = {OBJECT_ID_FIELD, "postal_code", "count_display"}
FIELD_DEFINITIONS = [
    {
        "name": OBJECT_ID_FIELD,
        "type": "esriFieldTypeOID",
        "alias": OBJECT_ID_FIELD,
        "domain": None,
        "editable": False,
        "nullable": False,
        "defaultValue": None,
        "modelName": "System-maintained ObjectID",
    },
    {
        "name": "postal_code",
        "type": "esriFieldTypeString",
        "alias": "postal_code",
        "length": 16,
        "domain": None,
        "editable": False,
        "nullable": False,
        "defaultValue": None,
        "modelName": "postal_code",
    },
    {
        "name": "count_display",
        "type": "esriFieldTypeString",
        "alias": "count_display",
        "length": 8,
        "domain": None,
        "editable": False,
        "nullable": False,
        "defaultValue": None,
        "modelName": "count_display",
    },
]
GEOMETRY_FIELD = {
    "name": "shape",
    "type": "esriFieldTypeGeometry",
    "alias": "shape",
    "domain": None,
    "editable": False,
    "nullable": True,
    "defaultValue": None,
    "modelName": "Geometry",
}
DRAWING_INFO = {
    "renderer": {
        "type": "simple",
        "symbol": {
            "type": "esriSMS",
            "style": "esriSMSCircle",
            "color": [34, 94, 168, 204],
            "size": 10,
            "outline": {
                "type": "esriSLS",
                "style": "esriSLSSolid",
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
    "supportsReturningQueryExtent": False,
    "supportsStatistics": False,
    "supportsOrderBy": True,
    "supportsDistinct": False,
    "supportsSqlExpression": False,
    "supportsPercentileStatistics": False,
    "supportsQueryWithResultType": False,
    "supportsReturningGeometryCentroid": False,
}

load_dotenv(ENV_PATH)


def _cors_origins() -> list[str]:
    raw_value = os.environ.get("CORS_ALLOW_ORIGINS", "*")
    return [value.strip() for value in raw_value.split(",") if value.strip()]


app = FastAPI(title=SERVICE_NAME)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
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


def require_supported_format(value: str | None) -> None:
    if value is None:
        return

    if value.lower() not in {"json", "pjson"}:
        raise HTTPException(
            status_code=400, detail="Only f=json is supported in Phase 1."
        )


def parse_where_clause(where: str | None) -> dict[str, str | None]:
    filters: dict[str, str | None] = {
        "gender": None,
        "level": None,
        "min_date": None,
    }

    if where is None or not where.strip() or where.strip() == "1=1":
        return filters

    clauses = [
        clause.strip().strip("()")
        for clause in re.split(r"\s+AND\s+", where, flags=re.IGNORECASE)
    ]
    for clause in clauses:
        gender_match = re.fullmatch(
            r"gender\s*=\s*'(?P<value>M|F)'", clause, re.IGNORECASE
        )
        if gender_match:
            filters["gender"] = gender_match.group("value").upper()
            continue

        level_match = re.fullmatch(
            r"level\s*=\s*'(?P<value>S[1-5])'", clause, re.IGNORECASE
        )
        if level_match:
            filters["level"] = level_match.group("value").upper()
            continue

        date_match = re.fullmatch(
            r"event_date\s*>=\s*(?:DATE\s+)?'(?P<value>\d{4}-\d{2}-\d{2})'",
            clause,
            re.IGNORECASE,
        )
        if date_match:
            filters["min_date"] = date_match.group("value")
            continue

        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported where clause. Phase 1 accepts only AND-combined filters on "
                "gender, level, and event_date >= 'YYYY-MM-DD'."
            ),
        )

    return filters


def parse_out_fields(value: str | None) -> list[str]:
    if value is None or not value.strip() or value.strip() == "*":
        return [field["name"] for field in FIELD_DEFINITIONS]

    requested_fields = [field.strip() for field in value.split(",") if field.strip()]
    invalid_fields = [
        field for field in requested_fields if field not in ALLOWED_FIELDS
    ]
    if invalid_fields:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported outFields requested: {', '.join(invalid_fields)}",
        )
    return requested_fields


async def read_request_params(request: Request) -> dict[str, str]:
    params: dict[str, str] = dict(request.query_params)
    if request.method == "POST":
        content_type = request.headers.get("content-type", "")
        if content_type.startswith("application/json"):
            body = await request.json()
            params.update(
                {key: str(value) for key, value in body.items() if value is not None}
            )
        else:
            raw_body = (await request.body()).decode()
            parsed = parse_qs(raw_body, keep_blank_values=True)
            params.update({key: values[-1] for key, values in parsed.items()})
    return params


def get_extent(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    sql = f"SELECT MIN(x) AS xmin, MIN(y) AS ymin, MAX(x) AS xmax, MAX(y) AS ymax FROM {TABLE_NAME}"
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


def fetch_aggregated_rows(
    connection: psycopg.Connection[Any],
    *,
    where: str | None,
    threshold: int = THRESHOLD,
) -> list[dict[str, Any]]:
    filters = parse_where_clause(where)
    clauses = [SQL("1=1")]
    params: list[Any] = [threshold]

    if filters["gender"] is not None:
        clauses.append(SQL("gender = %s"))
        params.append(filters["gender"])

    if filters["level"] is not None:
        clauses.append(SQL("level = %s"))
        params.append(filters["level"])

    if filters["min_date"] is not None:
        clauses.append(SQL("event_date >= %s"))
        params.append(filters["min_date"])

    where_sql = SQL(" AND ").join(clauses)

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


def build_features(
    rows: list[dict[str, Any]],
    *,
    out_fields: list[str],
    return_geometry: bool,
) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    for row in rows:
        feature: dict[str, Any] = {
            "attributes": {field: row[field] for field in out_fields},
        }
        if return_geometry:
            feature["geometry"] = {
                "x": row["x"],
                "y": row["y"],
                "spatialReference": SPATIAL_REFERENCE,
            }
        features.append(feature)
    return features


def layer_metadata(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    extent = get_extent(connection)
    return {
        "currentVersion": 11.3,
        "id": LAYER_ID,
        "name": LAYER_NAME,
        "type": "Feature Layer",
        "parentLayer": None,
        "defaultVisibility": True,
        "minScale": 0,
        "maxScale": 0,
        "displayField": "postal_code",
        "description": "Masked aggregate counts by postal code.",
        "copyrightText": "",
        "relationships": [],
        "isDataVersioned": False,
        "isDataArchived": False,
        "objectIdField": OBJECT_ID_FIELD,
        "geometryType": "esriGeometryPoint",
        "spatialReference": SPATIAL_REFERENCE,
        "fields": FIELD_DEFINITIONS,
        "geometryField": GEOMETRY_FIELD,
        "drawingInfo": DRAWING_INFO,
        "hasM": False,
        "hasZ": False,
        "allowGeometryUpdates": False,
        "hasAttachments": False,
        "htmlPopupType": "esriServerHTMLPopupTypeNone",
        "types": [],
        "templates": [],
        "capabilities": "Query",
        "maxRecordCount": MAX_RECORD_COUNT,
        "supportedQueryFormats": "JSON",
        "supportsAdvancedQueries": True,
        "supportsStatistics": False,
        "supportsRollbackOnFailureParameter": False,
        "advancedQueryCapabilities": ADVANCED_QUERY_CAPABILITIES,
        "useStandardizedQueries": True,
        "dateFieldsTimeReference": {"timeZone": "UTC", "respectsDaylightSaving": False},
        "extent": extent,
    }


def feature_service_metadata(connection: psycopg.Connection[Any]) -> dict[str, Any]:
    extent = get_extent(connection)
    initial_extent = get_initial_extent(extent)
    return {
        "currentVersion": 11.3,
        "serviceDescription": "Phase 1 masked aggregate feature service.",
        "hasVersionedData": False,
        "hasArchivedData": False,
        "supportsDisconnectedEditing": False,
        "supportsReturnServiceEditsOption": False,
        "supportsQueryDataElements": False,
        "datesInUnknownTimezone": False,
        "syncEnabled": False,
        "supportedQueryFormats": "JSON",
        "maxRecordCount": MAX_RECORD_COUNT,
        "capabilities": "Query",
        "description": "Masked aggregate counts by postal code.",
        "copyrightText": "",
        "spatialReference": SPATIAL_REFERENCE,
        "initialExtent": initial_extent,
        "fullExtent": extent,
        "allowGeometryUpdates": False,
        "units": "esriDecimalDegrees",
        "documentInfo": {
            "Title": SERVICE_NAME,
            "Author": "backend-masking",
            "Comments": "Phase 1 masked aggregate feature service.",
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


@app.get("/")
def root() -> dict[str, str]:
    return {"service": SERVICE_NAME, "status": "ok"}


@app.get("/healthz")
def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/FeatureServer")
@app.get("/FeatureServer/")
def feature_service_root(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    with psycopg.connect(get_database_url()) as connection:
        metadata = feature_service_metadata(connection)

    metadata["mapName"] = SERVICE_NAME
    return metadata


@app.get("/FeatureServer/0")
@app.get("/FeatureServer/0/")
def feature_service_layer(f: str | None = None) -> dict[str, Any]:
    require_supported_format(f)
    with psycopg.connect(get_database_url()) as connection:
        return layer_metadata(connection)


@app.api_route("/FeatureServer/0/query", methods=["GET", "POST"])
@app.api_route("/FeatureServer/0/query/", methods=["GET", "POST"])
async def feature_service_query(request: Request) -> dict[str, Any]:
    params = await read_request_params(request)
    require_supported_format(params.get("f"))

    return_geometry = parse_bool(params.get("returnGeometry"), default=True)
    return_count_only = parse_bool(params.get("returnCountOnly"), default=False)
    return_ids_only = parse_bool(params.get("returnIdsOnly"), default=False)
    result_offset = parse_int(params.get("resultOffset"), default=0)
    result_record_count = parse_int(
        params.get("resultRecordCount"), default=MAX_RECORD_COUNT
    )
    out_fields = parse_out_fields(params.get("outFields"))

    with psycopg.connect(get_database_url()) as connection:
        rows = fetch_aggregated_rows(connection, where=params.get("where"))

    total_count = len(rows)
    paged_rows = rows[result_offset : result_offset + result_record_count]

    if return_count_only:
        return {"count": total_count}

    if return_ids_only:
        return {
            "objectIdFieldName": OBJECT_ID_FIELD,
            "objectIds": [row[OBJECT_ID_FIELD] for row in paged_rows],
        }

    selected_fields = [
        field for field in FIELD_DEFINITIONS if field["name"] in out_fields
    ]
    return {
        "objectIdFieldName": OBJECT_ID_FIELD,
        "geometryType": "esriGeometryPoint",
        "spatialReference": SPATIAL_REFERENCE,
        "fields": selected_fields,
        "features": build_features(
            paged_rows,
            out_fields=out_fields,
            return_geometry=return_geometry,
        ),
        "exceededTransferLimit": total_count > result_offset + len(paged_rows),
    }
