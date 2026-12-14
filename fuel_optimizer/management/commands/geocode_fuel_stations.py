from dataclasses import asdict

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from fuel_optimizer.exceptions import AmbiguousLocation, LocationNotFound, LocationOutsideUSA
from fuel_optimizer.models import FuelStation
from fuel_optimizer.services import station_geocoding as geo
from fuel_optimizer.services.geocoding import GeocodingService
from fuel_optimizer.services.reports import write_report


class Command(BaseCommand):
    help = (
        "Resolve station coordinates once and store them. Uses data/processed/"
        "station_coordinates.csv when present, and online sources for anything it lacks."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--refresh", action="store_true",
            help="Ignore stored and exported coordinates and resolve every station again "
                 "(slow: one OpenStreetMap download per state unless data/cache is filled).",
        )
        parser.add_argument(
            "--offline", action="store_true",
            help="Only load the exported coordinate file, never contact an external service.",
        )

    def handle(self, *args, **options):
        if not FuelStation.objects.exists():
            raise CommandError("No stations found. Run import_fuel_stations first.")
        if options["refresh"] and options["offline"]:
            raise CommandError("--refresh and --offline cannot be combined.")

        export_path = settings.PROCESSED_DATA_DIR / "station_coordinates.csv"
        stations = FuelStation.objects.all()
        if not options["refresh"]:
            stations = stations.exclude(geocode_status=FuelStation.GeocodeStatus.RESOLVED)
        remaining = list(stations)
        self.stdout.write(f"{len(remaining)} stations need coordinates")

        if remaining and export_path.exists() and not options["refresh"]:
            before = len(remaining)
            remaining = geo.load_coordinates(export_path, remaining)
            self.stdout.write(f"{before - len(remaining)} loaded from {export_path.name}")

        details = {}
        if remaining and not options["offline"]:
            details = self.geocode_online(remaining)
            self.stdout.write(f"{geo.export_coordinates(export_path)} coordinates exported")

        # The report always describes the whole table, not only this run.
        report = geo.GeocodeReport()
        every_station = list(FuelStation.objects.all())
        report.stations_processed = len(every_station)
        geo.summarize(every_station, report)
        data = {key: value for key, value in asdict(report).items()
                if key in ("stations_processed", "resolved", "unresolved", "invalid_coordinates",
                           "by_precision", "by_source", "unresolved_stations")}
        data["pending"] = sum(s.geocode_status == "pending" for s in every_station)
        data["unresolved"] -= data["pending"]
        for key, value in data.items():
            if key != "unresolved_stations":
                self.stdout.write(f"{key.replace('_', ' '):24} {value}")
        if details:
            data["last_online_run"] = details
            path = write_report("geocoding_report", data)
            self.stdout.write(self.style.SUCCESS(f"Report written to {path}"))

    def geocode_online(self, stations: list[FuelStation]) -> dict:
        session = geo._session()
        geocoder = GeocodingService()

        def find_town(city: str, state: str):
            try:
                place = geocoder.resolve(f"{city}, {state}")
            except (LocationNotFound, LocationOutsideUSA, AmbiguousLocation):
                return None
            return place.latitude, place.longitude

        report = geo.geocode_stations(
            stations,
            cities=geo.CityIndex.load(session),
            load_exits=lambda state: geo.ExitIndex.load(session, state),
            run_census=lambda rows: geo.census_batch(session, rows),
            find_town=find_town,
        )
        details = asdict(report)
        details.pop("unresolved_stations")
        details["nominatim_calls"] = geocoder.external_calls
        return details
