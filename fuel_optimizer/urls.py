from django.urls import path

from fuel_optimizer.views import OptimizeRouteView

urlpatterns = [
    path("route/optimize/", OptimizeRouteView.as_view(), name="route-optimize"),
]
