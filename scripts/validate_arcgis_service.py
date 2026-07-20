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
