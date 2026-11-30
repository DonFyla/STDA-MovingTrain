import logging
from functools import lru_cache
from ipaddress import ip_address

from django.conf import settings
from django.contrib.gis.geoip2 import GeoIP2, GeoIP2Exception
from geoip2.errors import GeoIP2Error
from maxminddb.errors import InvalidDatabaseError


logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _country_database(path):
    try:
        return GeoIP2(path=path)
    except (GeoIP2Exception, InvalidDatabaseError, OSError):
        logger.warning("Could not open the checkout GeoIP database. Using the default currency.")
        return None


def checkout_country(request):
    """Return an approximate country for the checkout currency suggestion."""
    if not settings.GEOIP_PATH:
        return None

    # Production Nginx sets X-Real-IP from the connection address.
    client_ip = request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")
    try:
        address = ip_address(client_ip)
    except ValueError:
        return None
    if not address.is_global:
        return None

    database = _country_database(settings.GEOIP_PATH)
    if database is None:
        return None
    try:
        return database.country_code(address)
    except (GeoIP2Error, GeoIP2Exception, InvalidDatabaseError, OSError, ValueError):
        return None
