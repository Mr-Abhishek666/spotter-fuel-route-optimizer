from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from fuel_optimizer.services.reports import write_report
from fuel_optimizer.services.station_loader import StationFileError, import_stations


class Command(BaseCommand):
    help = "Validate the supplied fuel-price CSV and load the US stations. Safe to re-run."

    def add_arguments(self, parser):
        parser.add_argument("--file", type=Path, default=settings.FUEL_CSV_PATH)

    def handle(self, *args, **options):
        try:
            report = import_stations(options["file"])
        except StationFileError as exc:
            raise CommandError(str(exc)) from exc

        data = report.as_dict()
        for key, value in data.items():
            if key != "rejected_rows":
                self.stdout.write(f"{key.replace('_', ' '):32} {value}")
        for row in data["rejected_rows"][:20]:
            self.stdout.write(self.style.WARNING(f"line {row['line']}: {row['reason']}"))
        path = write_report("import_report", {"source_file": options["file"].name, **data})
        self.stdout.write(self.style.SUCCESS(f"Report written to {path}"))
