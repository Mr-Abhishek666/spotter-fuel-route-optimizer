"""Place search, OSRM client and route projection."""
from unittest import mock

import numpy as np
import requests
from django.test import SimpleTestCase

from fuel_optimizer.exceptions import (
    AmbiguousLocation,
    LocationNotFound,
    LocationOutsideUSA,
    ProviderError,
    ProviderTimeout,
    RouteNotFound,
)
from fuel_optimizer.models import GeocodeCache
from fuel_optimizer.services.geo import haversine_miles, is_within_us_bounds
from fuel_optimizer.services.geocoding import GeocodingService, named_state, normalize_query
from fuel_optimizer.services.route_processor import build_route_line, find_candidates, simplify
from fuel_optimizer.services.routing import Route, RoutingService
from fuel_optimizer.tests.base import (
    OfflineTestCase,
    http_response,
    make_station,
    nominatim_result,
    osrm_body,
)

HOUSTON, DALLAS = (29.76, -95.37), (32.78, -96.80)
LINE = [[-95.37, 29.76], [-96.0, 31.0], [-96.80, 32.78]]


class RoutingServiceTests(OfflineTestCase):
    def get(self, start=HOUSTON, destination=DALLAS):
        return RoutingService().get_route(start, destination)

    def test_success_converts_units_and_keeps_geojson_order(self):
        self.http.side_effect = [http_response(osrm_body(LINE, 239.0, 14400))]
        route = self.get()
        self.assertAlmostEqual(route.distance_miles, 239.0)
        self.assertEqual(route.duration_minutes, 240)
        self.assertEqual(route.coordinates[0], (-95.37, 29.76))
        url = self.http.call_args.kwargs["url"]
        self.assertIn("/-95.370000,29.760000;-96.800000,32.780000", url)  # lon,lat
        self.assertIsNotNone(self.http.call_args.kwargs["timeout"])

    def test_repeated_route_uses_one_request(self):
        self.http.side_effect = [http_response(osrm_body(LINE, 239.0))]
        service = RoutingService()
        self.assertEqual(service.get_route(HOUSTON, DALLAS), service.get_route(HOUSTON, DALLAS))
        self.assertEqual(service.external_calls, 1)
        self.assertEqual(self.http.call_count, 1)

    def test_invalid_coordinates_are_rejected_without_a_request(self):
        for point in ((0.0, 0.0), (51.5, -0.1), (float("nan"), -95.0)):
            with self.subTest(point), self.assertRaises(RouteNotFound):
                self.get(start=point)
        self.http.assert_not_called()

    def test_no_route(self):
        self.http.side_effect = [http_response({"code": "NoRoute"}, 400)]
        with self.assertRaises(RouteNotFound):
            self.get()

    def test_timeout(self):
        self.http.side_effect = requests.ReadTimeout()
        with self.assertRaises(ProviderTimeout):
            self.get()

    def test_provider_failures(self):
        failures = [requests.ConnectionError(), http_response("<html>", 503),
                    http_response({"code": "InvalidQuery"}, 400)]
        for failure in failures:
            self.http.side_effect = [failure]
            with self.subTest(failure), self.assertRaises(ProviderError) as caught:
                self.get()
            self.assertNotIsInstance(caught.exception, ProviderTimeout)

    def test_malformed_responses(self):
        bad_geometry = osrm_body([[-95.37, 29.76]], 1)
        no_distance = osrm_body(LINE, 1)
        del no_distance["routes"][0]["distance"]
        for body in ("not json", [], {}, {"code": "Ok", "routes": []}, bad_geometry, no_distance):
            self.http.side_effect = [http_response(body)]
            with self.subTest(body=body), self.assertRaises(ProviderError):
                self.get()


class GeocodingServiceTests(OfflineTestCase):
    def resolve(self, text, *results):
        self.http.side_effect = [http_response(list(results))]
        return GeocodingService().resolve(text)

    def test_success_is_cached_in_the_database(self):
        service = GeocodingService()
        self.http.side_effect = [http_response([nominatim_result()])]
        first = service.resolve("Houston, Texas, USA")
        second = service.resolve("  houston,  TEXAS ")
        self.assertEqual((first.latitude, first.state), (29.7589382, "TX"))
        self.assertEqual(first.latitude, second.latitude)
        self.assertEqual(service.external_calls, 1)
        self.assertEqual(GeocodeCache.objects.get().query, "houston, texas")

    def test_unknown_place(self):
        with self.assertRaises(LocationNotFound):
            self.resolve("Qwertyville, Texas")
        self.assertFalse(GeocodeCache.objects.exists())

    def test_place_outside_the_usa(self):
        with self.assertRaises(LocationOutsideUSA):
            self.resolve("Toronto, Ontario", nominatim_result(country="ca", state="ON"))
        self.assertNotIn("countrycodes", self.http.call_args.kwargs["params"])

    def test_territories_are_outside(self):
        with self.assertRaises(LocationOutsideUSA):
            self.resolve("San Juan", nominatim_result(state="PR"))

    def test_same_name_in_several_states_is_ambiguous(self):
        with self.assertRaises(AmbiguousLocation) as caught:
            self.resolve(
                "Springfield",
                nominatim_result("Springfield, Illinois", state="IL", importance=0.62),
                nominatim_result("Springfield, Missouri", state="MO", importance=0.60),
            )
        self.assertEqual(len(caught.exception.details["candidates"]), 2)

    def test_clearly_dominant_place_is_accepted(self):
        place = self.resolve("Houston", nominatim_result(importance=0.75),
                             nominatim_result("Houston, Missouri", state="MO", importance=0.4))
        self.assertEqual(place.state, "TX")

    def test_named_state_must_match(self):
        with self.assertRaises(LocationNotFound):
            self.resolve("Houston, Maine", nominatim_result())

    def test_timeout_and_failures(self):
        for failure, expected in ((requests.ReadTimeout(), ProviderTimeout),
                                  (requests.ConnectionError(), ProviderError),
                                  (http_response("oops"), ProviderError),
                                  (http_response({"error": "x"}), ProviderError),
                                  (http_response([], 429), ProviderError)):
            self.http.side_effect = [failure]
            with self.subTest(failure), self.assertRaises(expected):
                GeocodingService().resolve("Houston, TX")

    def test_query_helpers(self):
        self.assertEqual(normalize_query(" New  York , NY, USA "), "new york, ny")
        self.assertEqual(named_state("austin, texas"), "TX")
        self.assertEqual(named_state("1 main st, austin, tx 78701"), "TX")
        self.assertIsNone(named_state("texas"))


class RouteProcessorTests(OfflineTestCase):
    # Straight west-to-east line along 35 degrees north. One degree is about 56.6 miles.
    def setUp(self):
        super().setUp()
        points = tuple((-100 + i / 100, 35.0) for i in range(501))
        self.length = haversine_miles(35, -100, 35, -95)
        self.route = Route("test", self.length * 1609.344, 3600, points)

    def test_simplify_keeps_corners(self):
        x = np.array([0.0, 1, 2, 2, 2])
        y = np.array([0.0, 0, 0, 1, 2])
        self.assertEqual(simplify(x, y, 0.01).tolist(), [0, 2, 4])

    def test_straight_line_collapses_and_keeps_its_length(self):
        line = build_route_line(self.route, 25)
        self.assertEqual(len(line.lat), 2)
        self.assertAlmostEqual(line.miles[-1], self.length, places=6)
        self.assertEqual(line.as_geojson(),
                         {"type": "LineString", "coordinates": [[-100.0, 35.0], [-95.0, 35.0]]})

    def test_projection_order_corridor_and_status(self):
        make_station(1, 35.05, -96)  # 3.5 miles off, four fifths along
        make_station(2, 35.0, -99)  # on the route, one fifth along
        make_station(3, 35.2, -98)  # 13.8 miles off
        make_station(4, 45.0, -98)  # far away
        make_station(5)  # no coordinates
        with self.assertNumQueries(1):
            found = find_candidates(build_route_line(self.route, 25), 10)
        self.assertEqual([c.station["opis_id"] for c in found], [2, 1])
        self.assertAlmostEqual(found[0].route_mile, self.length / 5, delta=0.5)
        self.assertAlmostEqual(found[0].offset_miles, 0, places=3)
        self.assertAlmostEqual(found[1].offset_miles, 3.45, delta=0.05)

    def test_no_stations(self):
        self.assertEqual(find_candidates(build_route_line(self.route, 25), 10), [])


class GeoTests(SimpleTestCase):
    def test_known_distance(self):
        self.assertAlmostEqual(haversine_miles(*HOUSTON, *DALLAS), 225, delta=3)

    def test_us_bounds(self):
        for point in (HOUSTON, (61.2, -149.9), (21.3, -157.9)):
            self.assertTrue(is_within_us_bounds(*point))
        for point in ((0, 0), (-95.37, 29.76), (19.4, -99.1), (float("nan"), 0)):
            self.assertFalse(is_within_us_bounds(*point))
