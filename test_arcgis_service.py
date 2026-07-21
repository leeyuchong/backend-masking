from __future__ import annotations

import unittest
from datetime import date

import psycopg
from fastapi.testclient import TestClient
from psycopg.sql import Identifier, SQL

import app as service_app

SEED_ROWS = [
    ("111111", "S1", "F", date(2026, 1, 2), 103.8510, 1.2901),
    ("111111", "S1", "F", date(2026, 1, 3), 103.8510, 1.2901),
    ("111111", "S1", "F", date(2026, 1, 4), 103.8510, 1.2901),
    ("111111", "S1", "F", date(2026, 1, 5), 103.8510, 1.2901),
    ("111111", "S2", "F", date(2026, 1, 6), 103.8510, 1.2901),
    ("111111", "S2", "F", date(2026, 1, 7), 103.8510, 1.2901),
    ("111111", "S1", "M", date(2026, 1, 8), 103.8510, 1.2901),
    ("222222", "S1", "F", date(2026, 1, 2), 103.9020, 1.3322),
    ("222222", "S1", "F", date(2026, 1, 3), 103.9020, 1.3322),
    ("222222", "S2", "F", date(2026, 1, 4), 103.9020, 1.3322),
    ("222222", "S1", "M", date(2026, 1, 5), 103.9020, 1.3322),
    ("222222", "S1", "M", date(2026, 1, 6), 103.9020, 1.3322),
    ("222222", "S1", "M", date(2026, 1, 7), 103.9020, 1.3322),
    ("333333", "S1", "F", date(2026, 1, 2), 103.7800, 1.4400),
    ("333333", "S1", "F", date(2026, 1, 3), 103.7800, 1.4400),
    ("333333", "S1", "F", date(2026, 1, 4), 103.7800, 1.4400),
    ("333333", "S1", "F", date(2026, 1, 5), 103.7800, 1.4400),
    ("333333", "S1", "F", date(2026, 1, 6), 103.7800, 1.4400),
]


class ArcGISServiceContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.original_table_name = service_app.TABLE_NAME
        cls.table_name = "person_events_contract_test"

        with psycopg.connect(service_app.get_database_url()) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    SQL("DROP TABLE IF EXISTS {}").format(Identifier(cls.table_name))
                )
                cursor.execute(SQL("""
                        CREATE TABLE {} (
                          id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                          postal_code TEXT NOT NULL,
                          level TEXT NOT NULL,
                          gender TEXT NOT NULL,
                          event_date DATE NOT NULL,
                          x DOUBLE PRECISION NOT NULL,
                          y DOUBLE PRECISION NOT NULL
                        )
                        """).format(Identifier(cls.table_name)))
                cursor.executemany(
                    SQL(
                        "INSERT INTO {} (postal_code, level, gender, event_date, x, y) VALUES (%s, %s, %s, %s, %s, %s)"
                    ).format(Identifier(cls.table_name)),
                    SEED_ROWS,
                )

        service_app.TABLE_NAME = cls.table_name
        cls.client = TestClient(service_app.app)

    @classmethod
    def tearDownClass(cls) -> None:
        service_app.TABLE_NAME = cls.original_table_name
        with psycopg.connect(service_app.get_database_url()) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    SQL("DROP TABLE IF EXISTS {}").format(Identifier(cls.table_name))
                )

    def assert_json_response(self, response, status_code: int = 200) -> None:
        self.assertEqual(response.status_code, status_code)
        self.assertTrue(response.headers["content-type"].startswith("application/json"))

    def test_service_root_contract(self) -> None:
        for suffix in ["", "?f=json", "?f=pjson"]:
            response = self.client.get(f"/FeatureServer{suffix}")
            self.assert_json_response(response)
            payload = response.json()
            self.assertIn("currentVersion", payload)
            self.assertIn("Query", payload["capabilities"])
            self.assertIn("layers", payload)
            self.assertTrue(payload["layers"])
            self.assertEqual(payload["layers"][0]["id"], 0)
            self.assertEqual(payload["layers"][0]["geometryType"], "esriGeometryPoint")
            self.assertIn("tables", payload)
            self.assertEqual(payload["tables"], [])
            self.assertEqual(payload["initialExtent"]["spatialReference"]["wkid"], 4326)
            self.assertEqual(payload["fullExtent"]["spatialReference"]["wkid"], 4326)

    def test_metadata_endpoints_support_head(self) -> None:
        for path in ["/FeatureServer", "/FeatureServer/0"]:
            response = self.client.head(path)
            self.assert_json_response(response)

    def test_arcgis_alias_routes(self) -> None:
        alias_base = "/arcgis/rest/services/masked-aggregate/FeatureServer"

        root_response = self.client.get(f"{alias_base}?f=pjson")
        self.assert_json_response(root_response)
        self.assertEqual(root_response.json()["layers"][0]["id"], 0)

        layer_response = self.client.head(f"{alias_base}/0")
        self.assert_json_response(layer_response)

        query_response = self.client.get(
            f"{alias_base}/0/query",
            params={
                "where": "1=1",
                "outFields": "*",
                "returnGeometry": "true",
                "f": "pjson",
            },
        )
        self.assert_json_response(query_response)
        self.assertEqual(query_response.json()["objectIdFieldName"], "OBJECTID")

    def test_arcgis_rest_info_routes(self) -> None:
        info_response = self.client.get("/arcgis/rest/info?f=pjson")
        self.assert_json_response(info_response)
        info_payload = info_response.json()
        self.assertEqual(info_payload["currentVersion"], 11.3)
        self.assertIn("authInfo", info_payload)

        services_head = self.client.head("/arcgis/rest/services")
        self.assert_json_response(services_head)

        services_response = self.client.get("/arcgis/rest/services?f=pjson")
        self.assert_json_response(services_response)
        services_payload = services_response.json()
        self.assertEqual(services_payload["services"][0]["name"], "masked-aggregate")

    def test_layer_metadata_contract(self) -> None:
        response = self.client.get("/FeatureServer/0?f=pjson")
        self.assert_json_response(response)
        payload = response.json()

        self.assertEqual(payload["type"], "Feature Layer")
        self.assertEqual(payload["id"], 0)
        self.assertEqual(payload["geometryType"], "esriGeometryPoint")
        self.assertEqual(payload["objectIdField"], "OBJECTID")
        self.assertEqual(payload["capabilities"], "Query")
        self.assertEqual(payload["supportedQueryFormats"], "JSON")
        self.assertEqual(payload["extent"]["spatialReference"]["wkid"], 4326)
        self.assertEqual(payload["extent"]["xmin"], 103.7)
        self.assertEqual(payload["extent"]["ymin"], 1.2)
        self.assertEqual(payload["extent"]["xmax"], 104.0)
        self.assertEqual(payload["extent"]["ymax"], 1.5)
        self.assertEqual(payload["relationships"], [])
        self.assertEqual(payload["indexes"], [])
        self.assertEqual(payload["types"], [])
        self.assertEqual(payload["templates"], [])
        self.assertEqual(payload["drawingInfo"]["renderer"]["type"], "simple")
        self.assertEqual(
            payload["drawingInfo"]["renderer"]["symbol"]["color"], [0, 122, 194, 255]
        )
        self.assertEqual(payload["drawingInfo"]["renderer"]["symbol"]["size"], 10)
        self.assertFalse(
            payload["advancedQueryCapabilities"]["supportsReturningQueryExtent"]
        )
        self.assertTrue(payload["advancedQueryCapabilities"]["supportsDistinct"])

        self.assertIsInstance(payload["fields"], list)
        self.assertTrue(payload["fields"])
        oid_fields = [
            field for field in payload["fields"] if field["type"] == "esriFieldTypeOID"
        ]
        self.assertEqual(len(oid_fields), 1)
        self.assertEqual(oid_fields[0]["name"], payload["objectIdField"])

        fields = {field["name"]: field for field in payload["fields"]}
        self.assertIn("OBJECTID", fields)
        self.assertEqual(fields["OBJECTID"]["type"], "esriFieldTypeOID")
        self.assertEqual(fields["count_display"]["type"], "esriFieldTypeString")
        self.assertNotIn("count", fields)
        self.assertIn("gender", fields)
        self.assertEqual(fields["gender"]["type"], "esriFieldTypeString")
        self.assertIn("level", fields)
        self.assertEqual(fields["level"]["type"], "esriFieldTypeString")

    def test_service_root_tables_array_is_present(self) -> None:
        response = self.client.get("/FeatureServer?f=pjson")
        self.assert_json_response(response)
        payload = response.json()
        self.assertIsInstance(payload["tables"], list)
        self.assertEqual(payload["tables"], [])

    def test_query_feature_set_contract(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "*",
                "returnGeometry": "true",
                "f": "pjson",
            },
        )
        self.assert_json_response(response)
        payload = response.json()

        self.assertEqual(payload["objectIdFieldName"], "OBJECTID")
        self.assertEqual(payload["uniqueIdField"]["name"], "OBJECTID")
        self.assertEqual(payload["spatialReference"]["wkid"], 4326)
        self.assertFalse(payload["exceededTransferLimit"])

        fields = {field["name"] for field in payload["fields"]}
        self.assertEqual(fields, {"OBJECTID", "postal_code", "count_display"})

        features = payload["features"]
        object_ids = [feature["attributes"]["OBJECTID"] for feature in features]
        self.assertEqual(object_ids, [1, 2, 3])
        self.assertEqual(len(object_ids), len(set(object_ids)))
        self.assertTrue(all(isinstance(object_id, int) for object_id in object_ids))
        self.assertTrue(all("geometry" in feature for feature in features))
        self.assertTrue(
            all("count_display" in feature["attributes"] for feature in features)
        )
        self.assertTrue(
            all("gender" not in feature["attributes"] for feature in features)
        )

    def test_query_without_geometry(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "postal_code",
                "returnGeometry": "false",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(
            [field["name"] for field in payload["fields"]],
            ["OBJECTID", "postal_code"],
        )
        self.assertTrue(
            all("geometry" not in feature for feature in payload["features"])
        )

    def test_data_tab_style_get_query_returns_attribute_rows(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1 = 1",
                "outFields": "OBJECTID,postal_code,count_display",
                "returnGeometry": "false",
                "resultOffset": "0",
                "resultRecordCount": "2000",
                "orderByFields": "OBJECTID ASC",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(len(payload["features"]), 3)
        self.assertNotIn("geometry", payload["features"][0])
        self.assertEqual(payload["features"][0]["attributes"]["OBJECTID"], 1)

    def test_data_tab_style_post_query_returns_attribute_rows(self) -> None:
        response = self.client.post(
            "/FeatureServer/0/query",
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
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(len(payload["features"]), 3)
        self.assertNotIn("geometry", payload["features"][0])
        self.assertEqual(payload["features"][0]["attributes"]["OBJECTID"], 1)

    def test_map_viewer_object_out_sr_projects_to_web_mercator(self) -> None:
        out_sr = (
            '{"wkid":102100,"falseM":-100000,"falseX":-20037700,'
            '"falseY":-30241100,"falseZ":-100000,"mTolerance":0.001,'
            '"mUnits":10000,"xyTolerance":0.001,"xyUnits":10000,'
            '"zTolerance":0.001,"zUnits":10000}'
        )
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "OBJECTID",
                "returnGeometry": "true",
                "f": "json",
                "outSR": out_sr,
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["spatialReference"]["wkid"], 102100)
        features = payload["features"]
        self.assertEqual(len(features), 3)
        for feature in features:
            self.assertGreater(feature["geometry"]["x"], 10_000_000)
            self.assertGreater(feature["geometry"]["y"], 100_000)

    def test_map_viewer_style_get_query_ignores_envelope_and_out_sr(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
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
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["spatialReference"]["wkid"], 102100)
        self.assertEqual(len(payload["features"]), 3)
        self.assertGreater(payload["features"][0]["geometry"]["x"], 10000000)
        self.assertGreater(payload["features"][0]["geometry"]["y"], 100000)

    def test_map_viewer_style_post_query_form_encoded(self) -> None:
        response = self.client.post(
            "/FeatureServer/0/query",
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
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["spatialReference"]["wkid"], 102100)
        self.assertEqual(len(payload["features"]), 3)
        self.assertGreater(payload["features"][0]["geometry"]["x"], 10000000)
        self.assertGreater(payload["features"][0]["geometry"]["y"], 100000)

    def test_return_extent_only(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "returnExtentOnly": "true",
                "outSR": "102100",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertIn("extent", payload)
        self.assertEqual(payload["extent"]["spatialReference"]["wkid"], 102100)

    def test_count_only_query(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={"where": "1=1", "returnCountOnly": "true", "f": "pjson"},
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 3})

    def test_ids_only_query(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={"where": "1=1", "returnIdsOnly": "true", "f": "pjson"},
        )
        self.assert_json_response(response)
        self.assertEqual(response.json()["objectIds"], [1, 2, 3])

    def test_object_ids_followup_query_returns_matching_rows(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "objectIds": "1,2,3",
                "outFields": "OBJECTID,postal_code,count_display",
                "returnGeometry": "false",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(
            [feature["attributes"]["OBJECTID"] for feature in payload["features"]],
            [1, 2, 3],
        )

    def test_pagination(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "*",
                "resultOffset": "1",
                "resultRecordCount": "1",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(len(payload["features"]), 1)
        self.assertTrue(payload["exceededTransferLimit"])
        self.assertEqual(payload["features"][0]["attributes"]["OBJECTID"], 2)

    def test_pagination_second_page(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "*",
                "resultOffset": "2",
                "resultRecordCount": "2",
                "orderByFields": "OBJECTID ASC",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(
            [feature["attributes"]["OBJECTID"] for feature in payload["features"]],
            [3],
        )
        self.assertFalse(payload["exceededTransferLimit"])

    def test_empty_result(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender = 'F' AND level = 'S5'",
                "outFields": "*",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["features"], [])
        self.assertEqual(payload["objectIdFieldName"], "OBJECTID")

    def test_invalid_filter_returns_arcgis_json_error(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={"where": "bogus", "outFields": "*", "f": "pjson"},
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)
        self.assertEqual(payload["error"]["code"], 400)
        self.assertEqual(payload["error"]["message"], "Unable to complete operation.")

    def test_distinct_values_gender(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "gender",
                "returnDistinctValues": "true",
                "returnGeometry": "false",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual([field["name"] for field in payload["fields"]], ["gender"])
        values = sorted(
            feature["attributes"]["gender"] for feature in payload["features"]
        )
        self.assertEqual(values, ["F", "M"])
        self.assertTrue(
            all("geometry" not in feature for feature in payload["features"])
        )

    def test_distinct_values_level(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "level",
                "returnDistinctValues": "true",
                "returnGeometry": "false",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual([field["name"] for field in payload["fields"]], ["level"])
        values = sorted(
            feature["attributes"]["level"] for feature in payload["features"]
        )
        self.assertEqual(values, ["S1", "S2"])
        self.assertTrue(
            all("geometry" not in feature for feature in payload["features"])
        )

    def test_distinct_values_respects_where(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "level = 'S2'",
                "outFields": "gender",
                "returnDistinctValues": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        values = sorted(
            feature["attributes"]["gender"] for feature in payload["features"]
        )
        self.assertEqual(values, ["F"])

    def test_distinct_values_unsupported_field_returns_400(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "1=1",
                "outFields": "postal_code",
                "returnDistinctValues": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)
        self.assertEqual(payload["error"]["code"], 400)

    def test_where_not_equal_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender <> 'F'",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 2})

    def test_where_in_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "level IN ('S2')",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 2})

    def test_where_not_in_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "level NOT IN ('S2')",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 3})

    def test_where_is_null_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender IS NULL",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 0})

    def test_where_is_not_null_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender IS NOT NULL",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 3})

    def test_where_empty_string_operator(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender = ''",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 0})

    def test_where_combines_new_operator_with_and(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "gender <> 'F' AND level = 'S1'",
                "returnCountOnly": "true",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        self.assertEqual(response.json(), {"count": 2})

    def test_where_like_operator_still_rejected(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/query",
            params={
                "where": "level LIKE 'S%'",
                "f": "json",
            },
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)

    def test_generate_renderer_gender_returns_unique_values(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "classificationDef": '{"type":"uniqueValueDef","uniqueValueFields":["gender"]}',
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["type"], "uniqueValue")
        self.assertEqual(payload["field1"], "gender")
        values = sorted(info["value"] for info in payload["uniqueValueInfos"])
        self.assertEqual(values, ["F", "M"])

    def test_generate_renderer_level_returns_unique_values(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "classificationDef": '{"type":"uniqueValueDef","uniqueValueFields":["level"]}',
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["type"], "uniqueValue")
        self.assertEqual(payload["field1"], "level")
        values = sorted(info["value"] for info in payload["uniqueValueInfos"])
        self.assertEqual(values, ["S1", "S2"])

    def test_generate_renderer_respects_where(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "classificationDef": '{"type":"uniqueValueDef","uniqueValueFields":["gender"]}',
                "where": "level = 'S2'",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        values = sorted(info["value"] for info in payload["uniqueValueInfos"])
        self.assertEqual(values, ["F"])

    def test_generate_renderer_unsupported_field_returns_400(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "classificationDef": '{"type":"uniqueValueDef","uniqueValueFields":["postal_code"]}',
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)

    def test_generate_renderer_missing_classification_def_returns_400(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)

    def test_generate_renderer_malformed_json_returns_400(self) -> None:
        response = self.client.get(
            "/FeatureServer/0/generateRenderer",
            params={
                "classificationDef": "not-json",
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response, status_code=400)
        payload = response.json()
        self.assertIn("error", payload)

    def test_generate_renderer_post_form_encoded(self) -> None:
        response = self.client.post(
            "/FeatureServer/0/generateRenderer",
            data={
                "classificationDef": '{"type":"uniqueValueDef","uniqueValueFields":["gender"]}',
                "where": "1=1",
                "f": "json",
            },
        )
        self.assert_json_response(response)
        payload = response.json()
        self.assertEqual(payload["type"], "uniqueValue")
        self.assertEqual(payload["field1"], "gender")
        values = sorted(info["value"] for info in payload["uniqueValueInfos"])
        self.assertEqual(values, ["F", "M"])


class ParseOutSrTests(unittest.TestCase):
    def test_none_returns_default(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr(None), service_app.SPATIAL_REFERENCE
        )

    def test_empty_string_returns_default(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr(""), service_app.SPATIAL_REFERENCE
        )

    def test_plain_4326_returns_default(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr("4326"), service_app.SPATIAL_REFERENCE
        )

    def test_plain_102100_returns_web_mercator(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr("102100"),
            service_app.WEB_MERCATOR_SPATIAL_REFERENCE,
        )

    def test_plain_3857_returns_web_mercator(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr("3857"),
            service_app.WEB_MERCATOR_SPATIAL_REFERENCE,
        )

    def test_map_viewer_json_object_returns_web_mercator(self) -> None:
        out_sr = (
            '{"wkid":102100,"falseM":-100000,"falseX":-20037700,'
            '"falseY":-30241100,"falseZ":-100000,"mTolerance":0.001,'
            '"mUnits":10000,"xyTolerance":0.001,"xyUnits":10000,'
            '"zTolerance":0.001,"zUnits":10000}'
        )
        self.assertEqual(
            service_app.parse_out_sr(out_sr),
            service_app.WEB_MERCATOR_SPATIAL_REFERENCE,
        )

    def test_json_object_wkid_4326_returns_default(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr('{"wkid":4326}'),
            service_app.SPATIAL_REFERENCE,
        )

    def test_json_object_latest_wkid_3857_returns_web_mercator(self) -> None:
        self.assertEqual(
            service_app.parse_out_sr('{"latestWkid":3857}'),
            service_app.WEB_MERCATOR_SPATIAL_REFERENCE,
        )


if __name__ == "__main__":
    unittest.main()
