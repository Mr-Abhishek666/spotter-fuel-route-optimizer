"""Django settings. Everything environment-specific comes from variables or .env."""
import os
from decimal import Decimal
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise ImproperlyConfigured(f"Set the {name} environment variable (see .env.example).")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


# --- Core -------------------------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "rest_framework",
    "fuel_optimizer",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",  # route geometry compresses well
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    }
]

# --- Database: XAMPP MariaDB (there is deliberately no SQLite fallback) -------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": env("DB_NAME"),
        "USER": env("DB_USER"),
        "PASSWORD": env("DB_PASSWORD", ""),
        "HOST": env("DB_HOST", "127.0.0.1"),
        "PORT": env("DB_PORT", "3306"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"charset": "utf8mb4", "connect_timeout": 5},
        "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Holds recently computed routes and the rate-limit counters.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-optimizer",
        "OPTIONS": {"MAX_ENTRIES": 200},
    }
}

# --- API ----------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle"],
    # Protects the free upstream services from a runaway client.
    "DEFAULT_THROTTLE_RATES": {"anon": env("API_RATE_LIMIT", "30/min")},
    "EXCEPTION_HANDLER": "fuel_optimizer.exceptions.api_exception_handler",
}

# --- Project data -------------------------------------------------------------
FUEL_CSV_PATH = BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv"
GEODATA_CACHE_DIR = BASE_DIR / "data" / "cache"
PROCESSED_DATA_DIR = BASE_DIR / "data" / "processed"
REPORTS_DIR = BASE_DIR / "docs" / "reports"

# --- Vehicle and optimizer ------------------------------------------------------
VEHICLE_RANGE_MILES = Decimal(env("VEHICLE_RANGE_MILES", "500"))
VEHICLE_MPG = Decimal(env("VEHICLE_MPG", "10"))
# Stations farther than this (straight line) from the route are not considered.
ROUTE_CORRIDOR_MILES = float(env("ROUTE_CORRIDOR_MILES", "10"))
# Straight-line offset times this factor estimates the road distance to the pump.
DETOUR_ROAD_FACTOR = float(env("DETOUR_ROAD_FACTOR", "1.3"))
# Maximum deviation of the returned map line from the provider's full geometry.
ROUTE_SIMPLIFY_METERS = float(env("ROUTE_SIMPLIFY_METERS", "25"))

# --- External services ------------------------------------------------------------
HTTP_USER_AGENT = env("HTTP_USER_AGENT", "fuel-route-optimizer/1.0")
OSRM_BASE_URL = env("OSRM_BASE_URL", "https://router.project-osrm.org")
OSRM_TIMEOUT_SECONDS = float(env("OSRM_TIMEOUT_SECONDS", "20"))
ROUTE_CACHE_SECONDS = int(env("ROUTE_CACHE_SECONDS", "3600"))
NOMINATIM_BASE_URL = env("NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org")
NOMINATIM_TIMEOUT_SECONDS = float(env("NOMINATIM_TIMEOUT_SECONDS", "10"))
# Nominatim's usage policy allows at most one request per second.
NOMINATIM_MIN_INTERVAL_SECONDS = float(env("NOMINATIM_MIN_INTERVAL_SECONDS", "1.1"))
# Optional source of exact highway exits. Empty by default because the public Overpass
# servers are not meant for automated jobs. Point this at your own instance to use it.
OVERPASS_URLS = env_list("OVERPASS_URLS")
CENSUS_GEOCODER_URL = env(
    "CENSUS_GEOCODER_URL", "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
)
CENSUS_GAZETTEER_URL = env(
    "CENSUS_GAZETTEER_URL",
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer",
)

# --- Internationalization, static files, security, logging --------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_TZ = True
STATIC_URL = "static/"

SECURE_CONTENT_TYPE_NOSNIFF = True
# OpenStreetMap's tile servers require a Referer header from the map page.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "loggers": {
        "fuel_optimizer": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    },
}
