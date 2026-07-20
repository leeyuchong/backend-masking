from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import httpx


def assert_condition(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def fetch_json(
    client: httpx.Client, url: str, *, expected_status: int = 200
) -> dict[str, Any]:
    response = client.get(url)
    assert_condition(
        response.status_code == expected_status,
        f"Expected {expected_status} from {url}, got {response.status_code}",
    )
    assert_condition(
        response.headers.get("content-type", "").startswith("application/json"),
        f"Expected JSON content type from {url}, got {response.headers.get('content-type')}",
    )
    return response.json()


def validate_head(client: httpx.Client, url: str) -> None:
    response = client.head(url)
    assert_condition(
        response.status_code == 200,
        f"Expected 200 from HEAD {url}, got {response.status_code}",
    )
    assert_condition(
        response.headers.get("content-type", "").startswith("application/json"),
        f"Expected JSON content type from HEAD {url}, got {response.headers.get('content-type')}",
    )


def validate_service(
    base_url: str, *, verify: bool
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    with httpx.Client(verify=verify, timeout=30.0) as client:
        if "/arcgis/rest/services/" in base_url:
            rest_root = base_url.split("/arcgis/rest/services/", 1)[0]
            validate_head(client, f"{rest_root}/arcgis/rest/info")
            validate_head(client, f"{rest_root}/arcgis/rest/services")
            rest_info = fetch_json(client, f"{rest_root}/arcgis/rest/info?f=pjson")
            services_directory = fetch_json(
                client, f"{rest_root}/arcgis/rest/services?f=pjson"
            )
            assert_condition(
                rest_info["currentVersion"] == 11.3,
                "ArcGIS REST info currentVersion mismatch",
            )
            assert_condition(
                any(
                    service["name"] == "masked-aggregate"
                    for service in services_directory["services"]
                ),
                "ArcGIS REST services directory is missing masked-aggregate",
            )

        validate_head(client, base_url)
        validate_head(client, f"{base_url}/0")
        service_root = fetch_json(client, f"{base_url}?f=pjson")
        layer = fetch_json(client, f"{base_url}/0?f=pjson")
        query = fetch_json(
            client,
            f"{base_url}/0/query?where=1%3D1&outFields=%2A&returnGeometry=true&f=pjson",
        )
        count_only = fetch_json(
            client, f"{base_url}/0/query?where=1%3D1&returnCountOnly=true&f=pjson"
        )
        ids_only = fetch_json(
            client, f"{base_url}/0/query?where=1%3D1&returnIdsOnly=true&f=pjson"
        )

        invalid = client.get(f"{base_url}/0/query?where=bogus&outFields=%2A&f=pjson")
        assert_condition(
            invalid.status_code == 400,
            f"Expected 400 from invalid query, got {invalid.status_code}",
        )
        invalid_payload = invalid.json()
        assert_condition(
            "error" in invalid_payload,
            "Invalid query did not return an ArcGIS JSON error object",
        )

    assert_condition(
        service_root["layers"][0]["id"] == 0, "Service root does not advertise layer 0"
    )
    assert_condition(
        service_root["tables"] == [], "Service root tables should be present and empty"
    )
    assert_condition(
        isinstance(layer.get("relationships"), list),
        "Layer relationships must be an array",
    )
    assert_condition(
        isinstance(layer.get("indexes"), list), "Layer indexes must be an array"
    )
    assert_condition(
        isinstance(layer.get("types"), list), "Layer types must be an array"
    )
    assert_condition(
        isinstance(layer.get("templates"), list), "Layer templates must be an array"
    )
    assert_condition(
        layer["type"] == "Feature Layer", "Layer metadata type is not 'Feature Layer'"
    )
    assert_condition(
        layer["objectIdField"] == "OBJECTID",
        "Layer metadata objectIdField is incorrect",
    )
    assert_condition(
        any(field["name"] == "OBJECTID" for field in layer["fields"]),
        "Layer metadata is missing OBJECTID field",
    )
    oid_fields = [
        field for field in layer["fields"] if field["type"] == "esriFieldTypeOID"
    ]
    assert_condition(
        len(oid_fields) == 1,
        "Layer metadata must contain exactly one esriFieldTypeOID field",
    )
    assert_condition(
        oid_fields[0]["name"] == layer["objectIdField"],
        "Layer metadata OID field name must match objectIdField",
    )
    assert_condition(
        not any(field["name"] == "count" for field in layer["fields"]),
        "Layer metadata must not advertise a raw count field",
    )
    assert_condition(
        layer["extent"]["spatialReference"]["wkid"] == 4326,
        "Layer extent WKID must be 4326",
    )
    assert_condition(
        layer["advancedQueryCapabilities"]["supportsReturningQueryExtent"] is False,
        "supportsReturningQueryExtent must be false when returnExtentOnly is not implemented",
    )
    assert_condition(
        query["objectIdFieldName"] == "OBJECTID",
        "Query response missing objectIdFieldName",
    )
    assert_condition(
        all("count_display" in feature["attributes"] for feature in query["features"]),
        "Query response missing count_display",
    )
    assert_condition(
        all("geometry" in feature for feature in query["features"]),
        "Query response is missing geometry",
    )
    assert_condition("count" in count_only, "Count-only response missing count")
    assert_condition(
        ids_only["objectIdFieldName"] == "OBJECTID",
        "IDs-only response missing objectIdFieldName",
    )

    data_tab_like = fetch_json(
        client,
        (
            f"{base_url}/0/query?where=1%20%3D%201&outFields=OBJECTID,postal_code,count_display"
            "&returnGeometry=false&resultOffset=0&resultRecordCount=2000&orderByFields=OBJECTID%20ASC&f=json"
        ),
    )
    assert_condition(
        len(data_tab_like["features"]) == 3,
        "Data-tab style GET query should return three features",
    )
    assert_condition(
        "geometry" not in data_tab_like["features"][0],
        "returnGeometry=false should omit geometry but keep attribute rows",
    )

    data_tab_post = client.post(
        f"{base_url}/0/query",
        data={
            "where": "1=1",
            "outFields": "OBJECTID,postal_code,count_display",
            "returnGeometry": "false",
            "resultOffset": "0",
            "resultRecordCount": "2000",
            "orderByFields": "OBJECTID ASC",
            "f": "json",
        },
    )
    assert_condition(
        data_tab_post.status_code == 200,
        f"Expected 200 from Data-tab style POST query, got {data_tab_post.status_code}",
    )
    data_tab_post_payload = data_tab_post.json()
    assert_condition(
        len(data_tab_post_payload["features"]) == 3,
        "Data-tab style POST query should return three features",
    )

    object_id_followup = fetch_json(
        client,
        f"{base_url}/0/query?objectIds=1,2,3&outFields=OBJECTID,postal_code,count_display&returnGeometry=false&f=json",
    )
    assert_condition(
        len(object_id_followup["features"]) == 3,
        "objectIds follow-up query should return the requested three features",
    )

    first_page = fetch_json(
        client,
        f"{base_url}/0/query?where=1%3D1&outFields=%2A&resultOffset=0&resultRecordCount=2&orderByFields=OBJECTID%20ASC&f=json",
    )
    assert_condition(
        [feature["attributes"]["OBJECTID"] for feature in first_page["features"]]
        == [1, 2],
        "First paged query should return OBJECTIDs 1 and 2",
    )
    assert_condition(
        first_page["exceededTransferLimit"] is True,
        "First paged query should report exceededTransferLimit=true",
    )

    second_page = fetch_json(
        client,
        f"{base_url}/0/query?where=1%3D1&outFields=%2A&resultOffset=2&resultRecordCount=2&orderByFields=OBJECTID%20ASC&f=json",
    )
    assert_condition(
        [feature["attributes"]["OBJECTID"] for feature in second_page["features"]]
        == [3],
        "Second paged query should return OBJECTID 3",
    )
    assert_condition(
        second_page["exceededTransferLimit"] is False,
        "Second paged query should report exceededTransferLimit=false",
    )

    map_viewer_like = fetch_json(
        client,
        (
            f"{base_url}/0/query?where=1%3D1&geometry=%7B%22xmin%22%3A11540000%2C%22ymin%22%3A135000%2C%22xmax%22%3A11580000%2C%22ymax%22%3A180000%2C%22spatialReference%22%3A%7B%22wkid%22%3A102100%7D%7D"
            "&geometryType=esriGeometryEnvelope&inSR=102100&outSR=102100&spatialRel=esriSpatialRelIntersects&returnGeometry=true&outFields=%2A&f=json"
        ),
    )
    assert_condition(
        map_viewer_like["spatialReference"]["wkid"] == 102100,
        "Map Viewer-style query must honor outSR=102100 for response metadata",
    )
    assert_condition(
        len(map_viewer_like["features"]) == 3,
        "Map Viewer-style query should still return all features",
    )
    assert_condition(
        map_viewer_like["features"][0]["geometry"]["x"] > 10000000,
        "Map Viewer-style query should return projected Web Mercator x values",
    )
    assert_condition(
        map_viewer_like["features"][0]["geometry"]["y"] > 100000,
        "Map Viewer-style query should return projected Web Mercator y values",
    )

    post_response = client.post(
        f"{base_url}/0/query",
        data={
            "where": "1=1",
            "geometry": '{"xmin":11540000,"ymin":135000,"xmax":11580000,"ymax":180000,"spatialReference":{"wkid":102100}}',
            "geometryType": "esriGeometryEnvelope",
            "inSR": "102100",
            "outSR": "102100",
            "spatialRel": "esriSpatialRelIntersects",
            "returnGeometry": "true",
            "outFields": "*",
            "f": "json",
        },
    )
    assert_condition(
        post_response.status_code == 200,
        f"Expected 200 from POST query, got {post_response.status_code}",
    )
    post_payload = post_response.json()
    assert_condition(
        post_payload["spatialReference"]["wkid"] == 102100,
        "POST query must honor outSR=102100 for response metadata",
    )
    assert_condition(
        len(post_payload["features"]) == 3,
        "POST query should return all features",
    )

    extent_only = fetch_json(
        client,
        f"{base_url}/0/query?where=1%3D1&returnExtentOnly=true&outSR=102100&f=json",
    )
    assert_condition(
        extent_only["extent"]["spatialReference"]["wkid"] == 102100,
        "returnExtentOnly should return an extent in the requested outSR when supported",
    )

    return service_root, layer, query


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate an ArcGIS-style FeatureServer contract."
    )
    parser.add_argument(
        "base_url",
        help="FeatureServer base URL, for example https://host/FeatureServer",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS verification for diagnostics.",
    )
    args = parser.parse_args()

    service_root, layer, query = validate_service(
        args.base_url.rstrip("/"), verify=not args.insecure
    )

    print("SERVICE ROOT")
    print(json.dumps(service_root, indent=2))
    print("\nLAYER")
    print(json.dumps(layer, indent=2))
    print("\nQUERY")
    print(json.dumps(query, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
