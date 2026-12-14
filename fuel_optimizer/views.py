from django.shortcuts import render
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fuel_optimizer.serializers import RouteRequestSerializer, RouteResponseSerializer
from fuel_optimizer.services.planner import RoutePlanner


class OptimizeRouteView(APIView):
    """POST a start and destination, get the route and its cheapest fuel plan."""

    def post(self, request: Request) -> Response:
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = RoutePlanner().plan(**serializer.validated_data)
        return Response(RouteResponseSerializer(result).data)


def map_page(request):
    """Small demo page that draws the API response on a Leaflet map."""
    return render(request, "fuel_optimizer/map.html")
