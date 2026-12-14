import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

import requests
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from fuel_optimizer.models import FuelStation
from fuel_optimizer.services import station_geocoding as geo
from fuel_optimizer.tests.base import OfflineTestCase, http_response, make_station

TOWN = (32.0, -97.0)


def node(node_id, ref, lat, lon):
    return {"type": "node", "id": node_id, "lat": lat, "lon": lon, "tags": {"ref": ref}}


def way(ref, *nodes):
    return {"type": "way", "id": 1, "nodes": list(nodes), "tags": {"ref": ref}}


class AddressParsingTests(SimpleTestCase):
    def test_exit_addresses(self):
        cases = {
            "I-44, EXIT 283 & US-69": ({"I44"}, 283, ""),
            "I-75, EXIT 144-B": ({"I75"}, 144, "B"),
            "I-35W, EXIT 42": ({"I35W"}, 42, ""),
            "I-78/US-22, EXIT 16": ({"I78", "US22"}, 16, ""),
            "I-10 EXIT, 139": ({"I10"}, 139, ""),
            "I-77Exit 2": ({"I77"}, 2, ""),
        }
        for address, expected in cases.items():
            with self.subTest(address):
                self.assertEqual(geo.parse_exit(address), expected)

    def test_addresses_without_a_usable_exit(self):
        for address in ("US-46", "US-34, EXIT 4TH AVE", "I-65, RAYMOND EXIT"):
            with self.subTest(address):
                self.assertIsNone(geo.parse_exit(address))

    def test_osm_refs_compare_with_addresses(self):
        self.assertEqual(geo.parse_osm_refs("I 35W;US 287;TX 114"), {"I35W", "US287", "114"})

    def test_exit_numbers_are_never_sent_to_census_as_house_numbers(self):
        self.assertIsNone(geo.census_query("I-65, EXIT 50 & US-50 & US-31"))
        self.assertIsNone(geo.census_query("US-46"))
        self.assertEqual(geo.census_query("US-12 & SR-120"), "US-12 & SR-120")
        self.assertEqual(geo.census_query("1323 E MAIN ST"), "1323 E MAIN ST")

    def test_city_spellings(self):
        for a, b in (("St. Louis", "Saint Louis"), ("Mc Lean", "McLean"), ("De Forest", "DeForest")):
            self.assertEqual(geo.normalize_city(a), geo.normalize_city(b))


class ExitIndexTests(SimpleTestCase):
    def find(self, elements, address="I-35, EXIT 10", towns=(TOWN,)):
        return geo.ExitIndex(elements).find(address, list(towns))

    def test_matches_number_and_highway(self):
        match, _ = self.find([
            node(1, "10", 32.01, -97.01), way("I 35", 1),
            node(2, "10", 32.02, -97.00), way("I 20", 2),
        ])
        self.assertEqual(match.point, (32.01, -97.01))
        self.assertEqual(match.precision, "exit")

    def test_rejects_an_exit_far_from_the_town(self):
        match, reason = self.find([node(1, "10", 34.0, -97.0), way("I 35", 1)])
        self.assertIsNone(match)
        self.assertIn("not near", reason)

    def test_prefers_the_lettered_ramp(self):
        elements = [node(1, "10A", 32.01, -97.0), node(2, "10B", 32.02, -97.0), way("I 35", 1, 2)]
        match, _ = self.find(elements, "I-35, EXIT 10-B")
        self.assertEqual(match.point, (32.02, -97.0))

    def test_several_distant_matches_without_a_town_are_ambiguous(self):
        elements = [node(1, "10", 32.0, -97.0), node(2, "10", 33.0, -97.0), way("I 35", 1, 2)]
        match, reason = self.find(elements, towns=())
        self.assertIsNone(match)
        self.assertIn("several places", reason)

    @override_settings(OVERPASS_URLS=["https://overpass.test"])
    def test_download_retries_partial_answers_then_gives_up(self):
        session = mock.Mock()
        session.post.return_value = http_response({"elements": [], "remark": "timed out"})
        with mock.patch.object(geo.time, "sleep"), self.assertRaises(ConnectionError):
            geo.ExitIndex._download(session, "TX")
        self.assertEqual(session.post.call_count, 6)


class CensusBatchTests(SimpleTestCase):
    def test_parses_matches_and_rejects_invented_or_foreign_ones(self):
        body = (
            '"1","A, X, TX, ","Match","Exact","US HWY 12 & STATE RTE 120, X, TX, 75001",'
            '"-97.0,32.0","1","L"\n'
            '"2","B, X, TX, ","Match","Non_Exact","50 US HWY 31, X, TX, 75001","-97.0,32.0","1","L"\n'
            '"3","C, X, TX, ","Match","Exact","1 MAIN ST, X, OK, 75001","-97.0,32.0","1","L"\n'
            '"4","D, X, TX, ","No_Match"\n'
        )
        session = mock.Mock()
        session.post.return_value = http_response(body)
        rows = [(1, "US-12 & SR-120", "X", "TX"), (2, "US-50 & US-31", "X", "TX"),
                (3, "1 MAIN ST", "X", "TX"), (4, "SR 1 & SR 2", "X", "TX")]
        found = geo.census_batch(session, rows)
        self.assertEqual(list(found), [1])
        self.assertEqual(found[1][0], (32.0, -97.0))


class PipelineTests(OfflineTestCase):
    def run_pipeline(self, cities=None, exits=(), census=None, town=None):
        stations = list(FuelStation.objects.all())
        index = geo.CityIndex({("TX", "testville"): [TOWN]} if cities is None else cities)
        return geo.geocode_stations(
            stations, index,
            load_exits=exits if callable(exits) else lambda state: geo.ExitIndex(exits),
            run_census=census or (lambda rows: {}),
            find_town=lambda city, state: town,
        )

    def test_best_method_wins_and_the_rest_fall_back_to_the_town(self):
        make_station(1, address="I-35, EXIT 10")
        make_station(2, address="US-12 & SR-120")
        make_station(3, address="US-46")
        report = self.run_pipeline(
            exits=[node(1, "10", 32.01, -97.01), way("I 35", 1)],
            census=lambda rows: {rows[0][0]: ((32.05, -97.05), "matched")},
        )
        self.assertEqual(report.by_precision, {"exit": 1, "street": 1, "city": 1})
        self.assertEqual(
            list(FuelStation.objects.values_list("coordinate_precision", flat=True)),
            ["exit", "street", "city"],
        )

    def test_missing_coordinates_stay_null_and_are_reported(self):
        make_station(1, address="US-46")
        report = self.run_pipeline(cities={})
        station = FuelStation.objects.get()
        self.assertEqual(station.geocode_status, "unresolved")
        self.assertIsNone(station.latitude)
        self.assertEqual(report.unresolved_stations[0]["opis_id"], 1)

    def test_ambiguous_town_is_not_guessed(self):
        make_station(1, address="US-46")
        self.run_pipeline(cities={("TX", "testville"): [TOWN, (35.0, -101.0)]})
        self.assertEqual(FuelStation.objects.get().geocode_status, "unresolved")

    def test_invalid_coordinates_are_rejected(self):
        make_station(1, address="US-46")
        report = self.run_pipeline(cities={("TX", "testville"): [(0.0, 0.0)]})
        station = FuelStation.objects.get()
        self.assertEqual(station.geocode_status, "invalid")
        self.assertIsNone(station.latitude)
        self.assertEqual(report.invalid_coordinates, 1)

    def test_census_match_far_from_the_town_is_rejected(self):
        make_station(1, address="US-12 & SR-120")
        self.run_pipeline(census=lambda rows: {1: ((35.0, -101.0), "matched")})
        self.assertEqual(FuelStation.objects.get().coordinate_precision, "city")

    def test_provider_outages_do_not_stop_the_run(self):
        make_station(1, address="I-35, EXIT 10")
        make_station(2, address="US-12 & SR-120")
        report = self.run_pipeline(
            exits=mock.Mock(side_effect=ConnectionError("down")),
            census=mock.Mock(side_effect=requests.ConnectionError("down")),
        )
        self.assertEqual(report.states_without_exit_data, ["TX"])
        self.assertEqual(report.by_precision, {"city": 2})


class CoordinateFileTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "station_coordinates.csv"

    def reset(self):
        FuelStation.objects.update(latitude=None, longitude=None, geocode_status="pending")

    def test_round_trip_skips_stations_whose_address_changed(self):
        make_station(1, 32.1, -97.1)
        make_station(2, 32.2, -97.2)
        self.assertEqual(geo.export_coordinates(self.path), 2)
        self.reset()
        FuelStation.objects.filter(opis_id=2).update(address="I-9, EXIT 9")
        remaining = geo.load_coordinates(self.path, list(FuelStation.objects.all()))
        self.assertEqual([s.opis_id for s in remaining], [2])
        self.assertEqual(float(FuelStation.objects.get(opis_id=1).latitude), 32.1)

    def test_command_offline_mode(self):
        make_station(1, 32.1, -97.1)
        geo.export_coordinates(self.path)
        self.reset()
        output = StringIO()
        with override_settings(PROCESSED_DATA_DIR=self.path.parent):
            call_command("geocode_fuel_stations", offline=True, stdout=output)
        self.assertIn("1 loaded", output.getvalue())
        self.assertEqual(FuelStation.objects.get().geocode_status, "resolved")

    def test_command_needs_imported_stations(self):
        with self.assertRaises(CommandError):
            call_command("geocode_fuel_stations")
