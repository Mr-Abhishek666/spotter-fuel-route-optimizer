"""Application errors and the single JSON error format used by the API.

Every failure is returned as::

    {"success": false, "error": {"code": "...", "message": "...", "details": {...}}}
"""
import logging

from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """Base class for expected failures that carry a safe, user-facing message."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    code = "internal_error"

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class LocationNotFound(ServiceError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "location_not_found"


class LocationOutsideUSA(ServiceError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "location_outside_usa"


class AmbiguousLocation(ServiceError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "ambiguous_location"


class SameLocation(ServiceError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "same_location"


class RouteNotFound(ServiceError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "route_not_found"


class NoFeasibleFuelPlan(ServiceError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "no_feasible_fuel_plan"


class ProviderError(ServiceError):
    """An external service failed or answered with something unusable."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "provider_error"


class ProviderTimeout(ProviderError):
    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    code = "provider_timeout"


class StationDataMissing(ServiceError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "station_data_missing"


def error_response(code: str, message: str, details, status_code: int, headers=None) -> Response:
    body = {"success": False, "error": {"code": code, "message": message, "details": details}}
    return Response(body, status=status_code, headers=headers)


def api_exception_handler(exc: Exception, context: dict) -> Response:
    """Convert every exception raised in an API view to the common error format."""
    if isinstance(exc, ServiceError):
        if exc.status_code >= 500:
            logger.warning("%s: %s %s", exc.code, exc.message, exc.details)
        return error_response(exc.code, exc.message, exc.details, exc.status_code)

    response = drf_exception_handler(exc, context)
    if response is None:
        # Unknown failure: log the traceback, tell the client nothing internal.
        logger.exception("Unhandled error in %s", context["view"].__class__.__name__)
        return error_response("internal_error", "An unexpected error occurred.", {}, 500)

    if isinstance(exc, exceptions.ValidationError):
        code, message, details = "invalid_input", "The request is not valid.", response.data
    else:
        code = getattr(exc, "default_code", "error")
        message, details = str(getattr(exc, "detail", exc)), {}
    headers = {key: response[key] for key in ("Retry-After", "Allow") if response.has_header(key)}
    return error_response(code, message, details, response.status_code, headers)
