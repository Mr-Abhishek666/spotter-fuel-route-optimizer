"""End-to-end API tests. Only the outgoing HTTP requests are replaced."""
from unittest import mock

import requests
from django.urls import reverse
from rest_framework.settings import api_settings
from rest_framework.throttling import AnonRateThrottle

from fuel_optimizer.models import GeocodeCache
from fuel_optimizer.services.geo import haversine_miles
from fuel_optimizer.tests.base import (
    OfflineTestCase,
    http_response,
    make_station,
    nominatim_result,
    osrm_body,
)

START = nominatim_result("Westtown, Texas", "35.0", "-100.0")
END = nominatim_result("Easttown, Texas", "35.0", "-85.0")
LENGTH = haversine_miles(35, -100, 35, -85)  # about 849 miles


class ApiTests(OfflineTestCase):
    url = "/api/v1/route/optimize/"
    body = {"start": "Westtown, Texas", "destination": "Easttown, Texas"}

    def post(self, body=None):
        return self.client.post(
            self.url, self.body if body is None else body, content_type="application/json"
        )

    def use_providers(self, miles=LENGTH, start=START, end=END):
        route = osrm_body([[-100 + i / 10, 35.0] for i in range(151)], miles)
        self.http.side_effect = [http_response([start]), http_response([end]),
                                 http_response(route)]

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.content)
        body = response.json()
        self.assertIs(body["success"], False)
        self.assertEqual(body["error"]["code"], code)
        self.assertEqual(set(body["error"]), {"code", "message", "details"})
        return body["error"]

    def test_valid_request(self):
        make_station(11, 35.0, -93.5, "3.00", name="CHEAP")
        make_station(12, 35.0, -92.5, "4.00", name="DEAR")
        self.use_providers()
        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()

        self.assertIs(body["success"], True)
        self.assertEqual(body["route"]["geometry"]["type"], "LineString")
        self.assertAlmostEqual(body["route"]["distance_miles"], LENGTH, delta=0.01)
        self.assertEqual(body["route"]["duration_minutes"], 60)
        self.assertEqual(body["vehicle"], {
            "max_range_miles": 500, "miles_per_gallon": 10,
            "tank_capacity_gallons": 50, "initial_fuel_gallons": 50,
        })
        (stop,) = body["fuel_stops"]
        self.assertEqual((stop["station_id"], stop["station_name"]), (11, "CHEAP"))
        self.assertEqual(stop["price_per_gallon"], 3.0)
        summary = body["fuel_summary"]
        self.assertAlmostEqual(summary["total_gallons_consumed"], LENGTH / 10, places=2)
        self.assertAlmostEqual(summary["total_gallons_purchased"], LENGTH / 10 - 50, places=2)
        self.assertAlmostEqual(summary["total_fuel_cost"], (LENGTH / 10 - 50) * 3, delta=0.01)
        self.assertEqual(summary["total_fuel_cost"], stop["cost"])
        self.assertEqual(summary["currency"], "USD")
        self.assertEqual(body["meta"]["routing_provider"], "OSRM")
        self.assertEqual(body["meta"]["external_routing_api_calls"], 1)
        self.assertEqual(body["meta"]["external_geocoding_api_calls"], 2)
        self.assertTrue(body["assumptions"])

    def test_response_structure(self):
        make_station(11, 35.0, -93.5)
        self.use_providers()
        body = self.post().json()
        self.assertEqual(set(body), {
            "success", "start", "destination", "route", "vehicle", "fuel_summary",
            "fuel_stops", "final_leg", "assumptions", "meta",
        })
        self.assertEqual(set(body["fuel_stops"][0]), {
            "stop_number", "station_id", "station_name", "address", "city", "state", "latitude",
            "longitude", "coordinate_precision", "is_approximate_location", "distance_from_start_miles",
            "distance_from_previous_stop_miles", "distance_from_route_miles",
            "detour_miles_each_way",
            "price_per_gallon", "gallons_purchased", "cost", "range_on_arrival_miles",
            "remaining_range_miles",
        })

    def test_repeated_request_makes_no_external_calls(self):
        make_station(11, 35.0, -93.5)
        self.use_providers()
        self.post()
        meta = self.post().json()["meta"]
        self.assertEqual(meta["external_routing_api_calls"], 0)
        self.assertIs(meta["route_from_cache"], True)
        self.assertEqual(meta["external_geocoding_api_calls"], 0)
        self.assertEqual(self.http.call_count, 3)

    def test_every_leg_can_be_reconciled_from_the_response(self):
        # Off-route stations, one of them reached with an empty tank.
        make_station(11, 35.02, -93.0, "4.00", coordinate_precision="city")
        make_station(12, 35.07, -90.9, "3.00")  # past the first tank
        self.use_providers(miles=LENGTH)
        body = self.post().json()
        first, second = body["fuel_stops"]
        self.assertEqual(second["range_on_arrival_miles"], 0)
        self.assertEqual([s["is_approximate_location"] for s in (first, second)], [True, False])
        self.assertIs(body["meta"]["route_from_cache"], False)

        tank, mile, access, driven, cost = 500, 0, 0, 0, 0
        for stop in body["fuel_stops"]:
            leg = stop["distance_from_previous_stop_miles"]
            self.assertGreater(stop["detour_miles_each_way"], 0)
            self.assertAlmostEqual(
                leg, access + stop["distance_from_start_miles"] - mile
                + stop["detour_miles_each_way"], delta=0.03)
            self.assertLessEqual(leg, tank + 0.02)
            self.assertAlmostEqual(stop["range_on_arrival_miles"], tank - leg, delta=0.02)
            tank = stop["range_on_arrival_miles"] + stop["gallons_purchased"] * 10
            self.assertAlmostEqual(stop["remaining_range_miles"], tank, delta=0.02)
            self.assertLessEqual(tank, 500.02)
            mile, access = stop["distance_from_start_miles"], stop["detour_miles_each_way"]
            driven, cost = driven + leg, cost + stop["cost"]
        final = body["final_leg"]["distance_miles"]
        self.assertAlmostEqual(final, access + LENGTH - mile, delta=0.03)
        summary = body["fuel_summary"]
        self.assertAlmostEqual((driven + final) / 10, summary["total_gallons_consumed"], places=2)
        self.assertAlmostEqual(
            50 + summary["total_gallons_purchased"] - summary["total_gallons_consumed"],
            summary["gallons_remaining_at_destination"], places=3)
        self.assertAlmostEqual(cost, summary["total_fuel_cost"], places=2)

    def test_short_route_needs_no_stop(self):
        self.use_providers(miles=239)
        body = self.post().json()
        self.assertEqual(body["fuel_stops"], [])
        self.assertEqual(body["fuel_summary"]["total_fuel_cost"], 0)
        self.assertEqual(body["fuel_summary"]["total_gallons_consumed"], 23.9)

    def test_missing_and_invalid_fields(self):
        cases = [
            ({"destination": "Dallas, TX"}, "start"), ({"start": "Dallas, TX"}, "destination"),
            ({**self.body, "start": ""}, "start"), ({**self.body, "start": "   "}, "start"),
            ({**self.body, "start": 12345}, "start"), ({**self.body, "start": None}, "start"),
            ({**self.body, "start": "??!!"}, "start"),
            ({**self.body, "destination": "x" * 201}, "destination"),
        ]
        for body, field in cases:
            with self.subTest(body=str(body)[:80]):
                self.assertIn(field, self.assert_error(self.post(body), 400, "invalid_input")["details"])
        self.http.assert_not_called()

    def test_same_start_and_destination(self):
        body = {"start": "Dallas, TX", "destination": " dallas,  tx, USA"}
        self.assert_error(self.post(body), 400, "invalid_input")
        self.http.side_effect = [http_response([START]), http_response([START])]
        self.assert_error(self.post(), 400, "same_location")

    def test_body_that_is_not_an_object(self):
        self.assert_error(self.post([1, 2]), 400, "invalid_input")

    def test_malformed_json(self):
        response = self.client.post(self.url, "{", content_type="application/json")
        self.assert_error(response, 400, "parse_error")

    def test_wrong_method_and_content_type(self):
        self.assert_error(self.client.get(self.url), 405, "method_not_allowed")
        response = self.client.post(self.url, "a=b", content_type="text/plain")
        self.assert_error(response, 415, "unsupported_media_type")

    def test_unknown_location(self):
        self.http.side_effect = [http_response([])]
        self.assert_error(self.post(), 400, "location_not_found")

    def test_location_outside_the_usa(self):
        self.http.side_effect = [http_response([nominatim_result(country="ca", state="ON")])]
        body = {"start": "Toronto, Ontario", "destination": "Dallas, TX"}
        self.assert_error(self.post(body), 400, "location_outside_usa")

    def test_routing_service_failures(self):
        for failure, status, code in (
            (requests.ReadTimeout(), 504, "provider_timeout"),
            (requests.ConnectionError("secret-host"), 502, "provider_error"),
            (http_response({"code": "NoRoute"}, 400), 422, "route_not_found"),
        ):
            with self.subTest(code):
                self.http.side_effect = [http_response([START]), http_response([END]), failure]
                error = self.assert_error(self.post(), status, code)
                self.assertNotIn("secret-host", str(error))
                # Geocoding is cached by now, so later rounds skip it.
                self.http.side_effect = None
                GeocodeCache.objects.all().delete()

    def test_no_feasible_plan(self):
        make_station(11, 35.0, -99.0)
        self.use_providers()
        error = self.assert_error(self.post(), 422, "no_feasible_fuel_plan")
        self.assertAlmostEqual(error["details"]["last_reachable_mile"], LENGTH / 15, delta=1)

    def test_station_data_not_loaded(self):
        self.use_providers()
        self.assert_error(self.post(), 503, "station_data_missing")

    def test_unexpected_errors_hide_internals(self):
        with mock.patch("fuel_optimizer.views.RoutePlanner", side_effect=KeyError("private")):
            with self.assertLogs("fuel_optimizer", "ERROR"):
                response = self.post()
        self.assertNotIn("private", str(self.assert_error(response, 500, "internal_error")))

    def test_rate_limit(self):
        self.assertIn(AnonRateThrottle, api_settings.DEFAULT_THROTTLE_CLASSES)
        with mock.patch.object(AnonRateThrottle, "THROTTLE_RATES", {"anon": "1/min"}):
            self.post({})
            response = self.post({})
        self.assert_error(response, 429, "throttled")
        self.assertIn("Retry-After", response)

    def test_map_page(self):
        response = self.client.get(reverse("map"))
        self.assertContains(response, self.url)
