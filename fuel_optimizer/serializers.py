"""Request validation and the documented shape of a successful response.

Amounts are rounded with ``Decimal`` in the services and only become JSON numbers here.
"""
import re

from rest_framework import serializers

from fuel_optimizer.services.geocoding import normalize_query


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(min_length=2, max_length=200)
    destination = serializers.CharField(min_length=2, max_length=200)

    def to_internal_value(self, data):
        # CharField would silently turn 12345 into "12345".
        if isinstance(data, dict):
            wrong = {name: ["Must be a string."] for name in self.fields
                     if data.get(name) is not None and not isinstance(data[name], str)}
            if wrong:
                raise serializers.ValidationError(wrong)
        return super().to_internal_value(data)

    def validate_start(self, value: str) -> str:
        return self._check_text(value)

    def validate_destination(self, value: str) -> str:
        return self._check_text(value)

    @staticmethod
    def _check_text(value: str) -> str:
        if not re.search(r"[A-Za-z]{2}|\d{5}", value):
            raise serializers.ValidationError("Enter a US city, address or ZIP code.")
        return value

    def validate(self, attrs: dict) -> dict:
        if normalize_query(attrs["start"]) == normalize_query(attrs["destination"]):
            raise serializers.ValidationError("Start and destination must be different.")
        return attrs


class PlaceSerializer(serializers.Serializer):
    query = serializers.CharField()
    resolved_name = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()


class GeometrySerializer(serializers.Serializer):
    type = serializers.CharField()
    # Already plain numbers. Validating thousands of points one by one would be slow.
    coordinates = serializers.ReadOnlyField()


class RouteSerializer(serializers.Serializer):
    distance_miles = serializers.FloatField()
    duration_minutes = serializers.FloatField()
    geometry = GeometrySerializer()


class VehicleSerializer(serializers.Serializer):
    max_range_miles = serializers.FloatField()
    miles_per_gallon = serializers.FloatField()
    tank_capacity_gallons = serializers.FloatField()
    initial_fuel_gallons = serializers.FloatField()


class FuelSummarySerializer(serializers.Serializer):
    total_gallons_consumed = serializers.FloatField()
    route_gallons = serializers.FloatField()
    detour_gallons = serializers.FloatField()
    total_gallons_purchased = serializers.FloatField()
    gallons_remaining_at_destination = serializers.FloatField()
    total_fuel_cost = serializers.FloatField()
    currency = serializers.CharField()
    number_of_stops = serializers.IntegerField()


class FuelStopSerializer(serializers.Serializer):
    stop_number = serializers.IntegerField()
    station_id = serializers.IntegerField()
    station_name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    coordinate_precision = serializers.CharField()
    is_approximate_location = serializers.BooleanField()
    distance_from_start_miles = serializers.FloatField()
    distance_from_previous_stop_miles = serializers.FloatField()
    distance_from_route_miles = serializers.FloatField()
    detour_miles_each_way = serializers.FloatField()
    price_per_gallon = serializers.FloatField()
    gallons_purchased = serializers.FloatField()
    cost = serializers.FloatField()
    range_on_arrival_miles = serializers.FloatField()
    remaining_range_miles = serializers.FloatField()


class FinalLegSerializer(serializers.Serializer):
    distance_miles = serializers.FloatField()
    remaining_range_miles = serializers.FloatField()


class MetaSerializer(serializers.Serializer):
    routing_provider = serializers.CharField()
    external_routing_api_calls = serializers.IntegerField()
    route_from_cache = serializers.BooleanField()
    external_geocoding_api_calls = serializers.IntegerField()
    candidate_stations = serializers.IntegerField()
    local_processing_ms = serializers.FloatField()
    total_processing_ms = serializers.FloatField()
    attribution = serializers.CharField()


class RouteResponseSerializer(serializers.Serializer):
    success = serializers.BooleanField()
    start = PlaceSerializer()
    destination = PlaceSerializer()
    route = RouteSerializer()
    vehicle = VehicleSerializer()
    fuel_summary = FuelSummarySerializer()
    fuel_stops = FuelStopSerializer(many=True)
    final_leg = FinalLegSerializer()
    assumptions = serializers.ListField(child=serializers.CharField())
    meta = MetaSerializer()
