"""Database models.

Only preprocessed, reusable data lives here: one row per physical truck stop and
a cache of geocoder answers. Routes are never persisted.
"""
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class FuelStation(models.Model):
    """A US truck stop from the supplied OPIS price file (one row per OPIS ID)."""

    class GeocodeStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        RESOLVED = "resolved", "Resolved"
        UNRESOLVED = "unresolved", "Unresolved"
        INVALID = "invalid", "Invalid coordinates"

    class Precision(models.TextChoices):
        """How exact the resolved coordinate is, best first."""

        EXIT = "exit", "Highway exit"
        STREET = "street", "Street address or road intersection"
        CITY = "city", "City reference point (approximate)"

    opis_id = models.PositiveIntegerField(unique=True, help_text="OPIS Truckstop ID")
    name = models.CharField(max_length=100)
    address = models.CharField(max_length=150)
    city = models.CharField(max_length=80)
    state = models.CharField(max_length=2)
    rack_id = models.PositiveIntegerField()

    # The source quotes up to eight decimals, so they are kept unrounded.
    retail_price = models.DecimalField(
        max_digits=12, decimal_places=8, help_text="USD per gallon used for optimization"
    )
    price_min = models.DecimalField(max_digits=12, decimal_places=8)
    price_max = models.DecimalField(max_digits=12, decimal_places=8)
    price_observations = models.PositiveSmallIntegerField(
        default=1, help_text="Number of source rows that quoted a price for this station"
    )

    latitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True,
        validators=[MinValueValidator(-90), MaxValueValidator(90)],
    )
    longitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True,
        validators=[MinValueValidator(-180), MaxValueValidator(180)],
    )
    geocode_status = models.CharField(
        max_length=10, choices=GeocodeStatus.choices, default=GeocodeStatus.PENDING
    )
    coordinate_precision = models.CharField(
        max_length=10, choices=Precision.choices, blank=True, default=""
    )
    coordinate_source = models.CharField(max_length=40, blank=True, default="")
    geocode_note = models.CharField(max_length=255, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["opis_id"]
        indexes = [
            # Serves the bounding-box query issued for every route.
            models.Index(
                fields=["geocode_status", "latitude", "longitude"], name="station_status_lat_lon"
            ),
            models.Index(fields=["state", "city"], name="station_state_city"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state})"


class GeocodeCache(models.Model):
    """Successful answers from the place-search provider, keyed by normalized query."""

    query = models.CharField(max_length=200, unique=True)
    provider = models.CharField(max_length=40)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "geocode cache entries"

    def __str__(self) -> str:
        return self.query
