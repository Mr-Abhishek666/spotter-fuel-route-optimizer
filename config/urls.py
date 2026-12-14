from django.urls import include, path

from fuel_optimizer.views import map_page

urlpatterns = [
    path("", map_page, name="map"),
    path("api/v1/", include("fuel_optimizer.urls")),
]
