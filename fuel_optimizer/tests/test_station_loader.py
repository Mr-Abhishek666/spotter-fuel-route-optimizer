import hashlib
import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from fuel_optimizer.models import FuelStation
from fuel_optimizer.services.station_loader import (
    StationFileError,
    import_stations,
    parse_price,
    read_station_file,
)
from fuel_optimizer.tests.base import OfflineTestCase

HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"


class CsvTestCase(OfflineTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, *rows: str, header: str = HEADER) -> Path:
        path = self.folder / "prices.csv"
        path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
        return path


class ImportTests(CsvTestCase):
    def test_imports_and_normalizes_rows(self):
        report = import_stations(self.write(
            '7,WOODSHED,"I-44,  EXIT 283 & US-69",Big Cabin   ,ok,307,3.00733333'
        ))
        station = FuelStation.objects.get(opis_id=7)
        self.assertEqual(report.stations_created, 1)
        self.assertEqual(station.address, "I-44, EXIT 283 & US-69")
        self.assertEqual((station.city, station.state), ("Big Cabin", "OK"))
        self.assertEqual(station.retail_price, Decimal("3.00733333"))
        self.assertIsNone(station.latitude)  # coordinates are never invented
        self.assertEqual(station.geocode_status, "pending")

    def test_missing_column_is_rejected(self):
        path = self.write("1,A,B,C,TX,1", header=HEADER.replace(",Retail Price", ""))
        with self.assertRaisesMessage(StationFileError, "Retail Price"):
            import_stations(path)

    def test_missing_and_empty_files_are_rejected(self):
        with self.assertRaises(StationFileError):
            read_station_file(self.folder / "absent.csv")
        empty = self.folder / "empty.csv"
        empty.touch()
        with self.assertRaises(StationFileError):
            read_station_file(empty)

    def test_only_us_states_are_kept(self):
        report = import_stations(self.write(
            "1,A,US-1,Dallas,TX,1,3.1", "2,B,HWY 1,Toronto,ON,1,3.2",
            "3,C,HWY 2,Calgary,AB,1,3.3", "4,D,HWY 3,Whitehorse,YT,1,3.4",
            "5,E,I-5,Redding,CA,1,3.5", "6,F,X,Nowhere,ZZ,1,3.6",
        ))
        self.assertEqual(set(FuelStation.objects.values_list("state", flat=True)), {"TX", "CA"})
        self.assertEqual(report.excluded_non_us_records, 3)
        self.assertEqual(report.excluded_by_state, {"AB": 1, "ON": 1, "YT": 1})
        self.assertEqual(report.unknown_state_records, 1)

    def test_duplicates_collapse_to_a_price_from_the_file(self):
        report = import_stations(self.write(
            "1,OLD NAME,US-1,Dallas,TX,1,3.10", "1,NEW NAME,US-1,Dallas,TX,1,3.40",
            "1,NEW NAME,US-1,Dallas,TX,1,3.40", "1,NEW NAME,US-1,Dallas,TX,1,9.00",
        ))
        station = FuelStation.objects.get()
        self.assertEqual(report.duplicate_records, 3)
        self.assertEqual(report.exact_duplicate_rows, 1)
        self.assertEqual(report.stations_with_multiple_prices, 1)
        self.assertEqual(station.retail_price, Decimal("3.40"))
        self.assertEqual((station.price_min, station.price_max), (Decimal("3.1"), Decimal("9")))
        self.assertEqual(station.price_observations, 4)

    def test_invalid_rows_are_skipped_and_reported(self):
        report = import_stations(self.write(
            "1,A,US-1,Dallas,TX,1,", "2,B,US-1,Dallas,TX,1,abc", "3,C,US-1,Dallas,TX,1,-3",
            "x,D,US-1,Dallas,TX,1,3.1", "5,,US-1,Dallas,TX,1,3.1", "6,F,US-1,Dallas,TX,1,3.1",
        ))
        self.assertEqual(report.invalid_price_records, 3)
        self.assertEqual(report.invalid_other_records, 2)
        self.assertEqual([row["line"] for row in report.rejected_rows], [2, 3, 4, 5, 6])
        self.assertEqual(FuelStation.objects.get().opis_id, 6)

    def test_reimport_updates_prices_and_keeps_coordinates(self):
        import_stations(self.write("1,A,US-1,Dallas,TX,1,3.10", "2,B,US-2,Waco,TX,1,3.20"))
        FuelStation.objects.update(latitude="32.1", longitude="-97.1", geocode_status="resolved")
        report = import_stations(
            self.write("1,A,US-1,Dallas,TX,1,3.50", "2,B,US-99,Waco,TX,1,3.20")
        )
        self.assertEqual((report.stations_created, report.stations_updated), (0, 2))
        same_place, moved = FuelStation.objects.order_by("opis_id")
        self.assertEqual(same_place.retail_price, Decimal("3.5"))
        self.assertEqual(same_place.geocode_status, "resolved")
        self.assertIsNone(moved.latitude)
        self.assertEqual(moved.geocode_status, "pending")

    def test_second_identical_import_changes_nothing(self):
        path = self.write("1,A,US-1,Dallas,TX,1,3.10")
        import_stations(path)
        report = import_stations(path)
        self.assertEqual(report.stations_unchanged, 1)
        self.assertEqual(FuelStation.objects.count(), 1)

    def test_command_reports_and_leaves_the_source_untouched(self):
        path = self.write("1,A,US-1,Dallas,TX,1,3.10")
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        output = StringIO()
        with override_settings(REPORTS_DIR=self.folder / "reports"):
            call_command("import_fuel_stations", file=path, stdout=output)
        self.assertIn("unique us stations", output.getvalue())
        self.assertTrue((self.folder / "reports" / "import_report.json").exists())
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        with self.assertRaises(CommandError):
            call_command("import_fuel_stations", file=self.folder / "absent.csv")


class ParsePriceTests(SimpleTestCase):
    def test_limits(self):
        self.assertEqual(parse_price(" $3.50 "), Decimal("3.5"))
        for bad in ("", "0", "-1", "NaN", "Infinity", "20.01", "0.49", "3,50"):
            with self.subTest(bad):
                self.assertIsNone(parse_price(bad))
