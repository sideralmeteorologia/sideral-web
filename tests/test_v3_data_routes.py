"""Regression tests for the V3 data gateway paths used by the live site."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import requests

from backend.v3 import data_proxy, public_data_services
from backend.v3.data_proxy import DataResult
import server as server_app


class GlobalPublicationRoutes(unittest.TestCase):
    def test_multimodels_catalog_resolves_to_the_current_data_branch(self):
        url, key = data_proxy._resolve("global", "multimodels-data/catalog.json")
        self.assertEqual(
            url,
            "https://raw.githubusercontent.com/sideralmeteorologia/sideral-web/multimodels-data/catalog.json",
        )
        self.assertEqual(key, "global:multimodels-data/catalog.json")

    def test_cmc_gdps_manifest_resolves_to_nwp_data_branch(self):
        path = "nwp-data/data/cmc_gdps/south_america/manifest.json"
        url, key = data_proxy._resolve("global", path)
        self.assertEqual(
            url,
            "https://raw.githubusercontent.com/sideralmeteorologia/sideral-web/nwp-data/data/cmc_gdps/south_america/manifest.json",
        )
        self.assertEqual(key, f"global:{path}")

    def test_public_wrfs_use_only_allowlisted_branches(self):
        for branch in (
            "cim-wrf-4km-data",
            "cim-wrf-4km-gfs-data",
            "cim-wrf-4km-ecmwf-data",
            "sideral-wrf-4km-sudeste-data",
            "sideral-wrf-5km-sudeste-data",
            "tarc-wrf-3km-data",
            "cbr-wrf-4km-data",
        ):
            with self.subTest(branch=branch):
                url, _ = data_proxy._resolve("sideral", f"{branch}/manifest.json")
                self.assertTrue(url.startswith(data_proxy.RAW_ROOT + "/"))




class DataGatewayHttpRoute(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_app.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def test_registered_data_route_dispatches_through_gateway(self):
        response = DataResult(
            200, b'{"schema":"test-catalog"}', "application/json",
            "public, max-age=20", '"test-etag"', None,
        )
        with patch.object(server_app.data_proxy, "fetch", return_value=response) as fetch:
            with urllib.request.urlopen(
                self.base + "/api/data/global/multimodels-data/catalog.json", timeout=3
            ) as result:
                payload = json.loads(result.read())
                self.assertEqual(result.status, 200)
                self.assertEqual(payload["schema"], "test-catalog")
            fetch.assert_called_once_with("global", "multimodels-data/catalog.json", fields=None, sel=None)

    def test_invalid_data_source_is_a_controlled_client_error(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/api/data/invalid/main/file.json", timeout=3)
        self.assertEqual(caught.exception.code, 400)

class CptecSatelliteRoutes(unittest.TestCase):
    def test_satellite_catalog_and_payload_routes_are_registered(self):
        catalog, _ = public_data_services._satellite_target("geojson-products/catalog", {})
        payloads, _ = public_data_services._satellite_target("geojson-products/payloads", {})
        self.assertTrue(catalog.endswith("/geojson-products/catalog"))
        self.assertTrue(payloads.endswith("/geojson-products/payloads"))

    def test_current_satellite_frame_route_is_registered(self):
        path = "paths/frames/satelite/goes19_web~ams_rgb_natcolor/202611181200/full"
        url, ttl = public_data_services._satellite_target(path, {})
        self.assertTrue(url.endswith("/" + path))
        self.assertGreater(ttl, 0)

    def test_satellite_products_times_accept_current_layer_names(self):
        current_layers = (
            "path-satelite:goes19_web~ams_rgb_natcolor",
            "path-satelite:goes19_web~ams_ret_ch02_alta",
            "path-satelite:rgb~rgb_airmass",
            "path-satelite:vento~ch8_alta",
        )
        for layer in current_layers:
            with self.subTest(layer=layer):
                self.assertRegex(layer, public_data_services._PRODUCT_LAYER)

    def test_arbitrary_satellite_paths_are_rejected(self):
        with self.assertRaises(ValueError):
            public_data_services._satellite_target("../../private/file", {})

    def test_transient_network_failure_is_retried_once_before_success(self):
        class FakeHandler:
            path = "/api/cptec/geojson-products/catalog"
            headers = {"Accept": "application/json"}

            def __init__(self):
                self.result = None

            def send_binary(self, status, body, content_type, cache_control):
                self.result = (status, body, content_type, cache_control)

            def send_json(self, status, payload):
                self.result = (status, payload)

        class FakeResponse:
            status_code = 200
            headers = {"Content-Type": "application/json"}

            def iter_content(self, chunk_size):
                yield b"{}"

            def close(self):
                pass

        handler = FakeHandler()
        with patch.object(
            public_data_services.requests,
            "request",
            side_effect=[requests.ConnectionError("temporary reset"), FakeResponse()],
        ) as request_call, patch.object(public_data_services.time, "sleep"):
            public_data_services._fetch(
                handler,
                "https://nowcasting.cptec.inpe.br/api/v1/geojson-products/catalog",
                cache_key=None,
                ttl=0,
                cptec_headers=True,
            )
        self.assertEqual(request_call.call_count, 2)
        self.assertIsNotNone(handler.result)
        self.assertEqual(handler.result[0], 200)


if __name__ == "__main__":
    unittest.main()
