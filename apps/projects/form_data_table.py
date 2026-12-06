"""Display-only formatting for submission tables."""

import ast
import json
import math
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from django.conf import settings


def structured_value(value):
    if isinstance(value, str) and len(value) <= 20000 and value.strip().startswith(("[", "{", "(")):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            try:
                result = ast.literal_eval(value)
                return result if isinstance(result, (list, tuple, dict)) else value
            except (ValueError, SyntaxError, TypeError, RecursionError):
                pass
    return value


def coordinates(value):
    value = structured_value(value)
    if isinstance(value, dict):
        if value.get("type") == "Point" and isinstance(value.get("coordinates"), (list, tuple)):
            pair = value["coordinates"]
            value = [pair[1], pair[0]] if len(pair) >= 2 else []
        else:
            value = [value.get("latitude", value.get("lat")), value.get("longitude", value.get("lng", value.get("lon")))]
    elif isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, (list, tuple)) or len(value) < 2 or any(isinstance(item, bool) or item in (None, "") for item in value[:2]):
        return None
    try:
        lat, lon = map(float, value[:2])
    except (ValueError, TypeError, OverflowError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return ", ".join(f"{item:.6f}".rstrip("0").rstrip(".") if item else "0" for item in (lat, lon))


def display_value(value, field=None):
    field = field or {}
    value = structured_value(value)
    if field.get("type") in {"geopoint", "gps", "location"}:
        location = coordinates(value)
        if location is not None:
            return location
    if isinstance(value, dict):
        location = coordinates(value)
        return location if location is not None else json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return ", ".join(str(display_value(item)) for item in value if item not in (None, ""))
    if field.get("is_select_multiple") and isinstance(value, str):
        # Mobile select-multiple submissions may store space-separated choice codes.
        codes = {str(option["value"]) for option in field.get("options", [])}
        parts = value.replace(";", " ").split()
        if len(parts) > 1 and all(part in codes for part in parts):
            return ", ".join(parts)
    return "" if value is None else value


def image_url(value, declared_image=False):
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        return None
    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme and (parts.scheme not in {"http", "https"} or not parts.netloc):
        return None
    if parts.username or parts.password or value.startswith("//"):
        return None
    decoded_path = unquote(parts.path)
    if any(part == ".." for part in decoded_path.split("/")):
        return None
    filename = decoded_path.rsplit("/", 1)[-1]
    extension = filename.rsplit(".", 1)[-1].lower()
    if extension not in {"jpg", "jpeg", "png", "gif", "webp", "avif", "bmp"} and (not declared_image or "." in filename):
        return None
    if parts.scheme:
        return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%:@"), parts.query, ""))
    media = settings.MEDIA_URL.rstrip("/") + "/"
    path = parts.path.lstrip("/")
    media_path = urlsplit(media).path.lstrip("/")
    if media_path and path.startswith(media_path):
        path = path[len(media_path):]
    elif parts.path.startswith("/") and not path.startswith("uploads/"):
        return None
    if not path.startswith("uploads/"):
        path = "uploads/" + path
    return media + quote(path, safe="/%:@") + ("?" + parts.query if parts.query else "")


def images_from_value(value, declared_image=False):
    value = structured_value(value)
    if isinstance(value, dict):
        value = value.get("url") or value.get("path") or value.get("filename")
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(url for item in value for url in images_from_value(item, declared_image)))
    url = image_url(value, declared_image)
    return [url] if url else []
