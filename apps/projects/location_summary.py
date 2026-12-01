"""Aggregate form answers against bundled Tanzania administrative boundaries."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import unicodedata

from django.conf import settings

from .models import FormData
from .web_form_service import WebFormDefinitionService


def normalized_location(value, level):
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().lower()
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    if level == "region":
        value = re.sub(r"\b(region|mkoa)\b", "", value).strip()
    else:
        value = re.sub(r"\b(district council|district|wilaya|dc)\b", "", value).strip()
        value = re.sub(r"\b(municipal council|municipality|municipal|mc|city council|cc)\b", "urban", value)
        value = re.sub(r"\b(town council|tc)\b", "town", value)
    return " ".join(value.split())


@lru_cache(maxsize=2)
def boundary_index(level):
    filename = "tanzania-regions.geojson" if level == "region" else "tanzania-districts.geojson"
    with (Path(settings.BASE_DIR) / "assets" / "mappings" / filename).open() as source:
        features = json.load(source)["features"]
    index = defaultdict(list)
    for feature in features:
        properties = feature["properties"]
        index[normalized_location(properties["shapeName"], level)].append(properties)
    return filename, index


def location_fields(form):
    fields = []
    for field in WebFormDefinitionService(form).fields():
        if field["is_note"] or field["is_file"] or field["is_select_multiple"] or field["calculation"] or field["type"] == "calculate":
            continue
        tokens = set(re.findall(r"[a-z]+|\d+", field["name"].lower().replace("_", " ") + " " + field["label"].lower()))
        level = "district" if tokens & {"district", "districts", "wilaya"} else "region" if tokens & {"region", "regions", "mkoa"} else None
        if not level:
            name = field["name"].lower()
            level = {"administrative_level_1": "region", "administrative_level_2": "district"}.get(name)
        if level:
            fields.append({**field, "level": level})
    return fields


def wilson_interval(count, total):
    """Two-sided 95% Wilson score interval, expressed as percentages."""
    if not total:
        return None, None
    proportion = count / total
    z = 1.959963984540054
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total)) / denominator
    return max(0, (center - margin) * 100), min(100, (center + margin) * 100)


def result_fields(form):
    location_names = {field["name"] for field in location_fields(form)}
    return [{"name": field["name"], "label": field["label"], "numeric": field["type"] in {"integer", "int", "decimal", "float"}, "options": [{"value": str(option["value"]), "label": option["label"]} for option in field["options"]]} for field in WebFormDefinitionService(form).fields()
            if field["name"] not in location_names and not field["is_note"] and not field["is_file"] and not field["is_select_multiple"]
            and field["type"] in {"text", "string", "integer", "int", "decimal", "float", "select_one", "select", "select_db", "calculate"} and len(field["options"]) <= 40]


def normalized_result(value, numeric=False):
    if not isinstance(value, (str, int, float, bool)):
        return None
    value = str(value).strip().casefold()
    if not numeric:
        return value
    try:
        number = Decimal(value)
        if not number.is_finite() or abs(number.adjusted()) > 1000:
            return None
        if number == 0:
            return "0"
        text = format(number, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    except InvalidOperation:
        return None


def parse_result_mapping(parameters, fields):
    field = next((field for field in fields if field["name"] == parameters.get("result_field")), None)
    if not field:
        raise ValueError("Select the test-result field before calculating prevalence.")
    numeric = field.get("numeric", False)
    values = {name: normalized_result(parameters.get(name, ""), numeric) for name in ("positive", "negative", "doubtful")}
    if not values["positive"] or not values["negative"]:
        raise ValueError("Specify both the positive and negative result values.")
    if parameters.get("doubtful") and values["doubtful"] is None:
        raise ValueError("Specify a valid doubtful result value.")
    configured = [value for value in values.values() if value]
    if len(set(configured)) != len(configured):
        raise ValueError("Positive, negative and doubtful values must be different.")
    allowed = {option["value"].strip().casefold() for option in field["options"]}
    if allowed and any(value not in allowed for value in configured):
        raise ValueError("Use result codes from the selected field's choices.")
    return {"field": field["name"], "label": field["label"], "numeric": numeric, **values}


def summarize_locations(form, field, result_mapping=None):
    filename, boundaries = boundary_index(field["level"])
    options = defaultdict(set)
    for option in field["options"]:
        options[str(option["value"])].add(str(option["label"]))
    counts = Counter()
    positives = Counter()
    outcomes = Counter()
    total = missing = 0
    unit_field = result_mapping.get("unit_field") if result_mapping else None
    unit_missing = duplicate_units = 0
    seen_units = set()
    records = FormData.objects.filter(form=form, deleted=0)
    if unit_field:
        records = records.order_by("-submitted_at", "-pk")
    for data in records.values_list("form_data", flat=True).iterator(chunk_size=1000):
        total += 1
        if unit_field:
            identifier = data.get(unit_field) if isinstance(data, dict) else None
            identifier = str(identifier).strip() if isinstance(identifier, (str, int)) and not isinstance(identifier, bool) else ""
            if not identifier:
                unit_missing += 1
                continue
            if identifier in seen_units:
                duplicate_units += 1
                continue
            seen_units.add(identifier)
        outcome = None
        if result_mapping:
            raw_result = data.get(result_mapping["field"]) if isinstance(data, dict) else None
            result = normalized_result(raw_result, result_mapping.get("numeric", False))
            outcome = next((name for name in ("positive", "negative", "doubtful") if result_mapping[name] and result == result_mapping[name]), "excluded")
            outcomes[outcome] += 1
            if outcome not in {"positive", "negative"}:
                continue
        value = data.get(field["name"]) if isinstance(data, dict) else None
        if value is None or value == "":
            missing += 1
            continue
        if not isinstance(value, (str, int, float)):
            counts["Invalid location value"] += 1
            positives["Invalid location value"] += outcome == "positive"
            continue
        labels = options.get(str(value), set())
        label = next(iter(labels)) if len(labels) == 1 else str(value)
        counts[label] += 1
        positives[label] += outcome == "positive"
    mapped = Counter()
    mapped_positives = Counter()
    groups = {}
    for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        matches = boundaries.get(normalized_location(label, field["level"]), [])
        shape_id = matches[0]["shapeID"] if len(matches) == 1 else None
        if shape_id:
            mapped[shape_id] += count
            mapped_positives[shape_id] += positives[label]
        key = shape_id or ("unmatched", label)
        if key not in groups:
            groups[key] = {"label": label, "count": 0, "positive": 0, "mapped": bool(shape_id), "shape_id": shape_id}
        groups[key]["count"] += count
        groups[key]["positive"] += positives[label]
    rows = list(groups.values())
    for row in rows:
        numerator, denominator = (row["positive"], row["count"]) if result_mapping else (row["count"], total)
        row["percentage"] = numerator * 100 / denominator if denominator else 0
        row["ci_lower"], row["ci_upper"] = wilson_interval(numerator, denominator)
    rows.sort(key=lambda row: (-row["percentage"], -row["count"], row["label"]))
    mapped_count = sum(mapped.values())
    mapped_ci_lower, mapped_ci_upper = wilson_interval(mapped_count, total)
    highest = next((row for row in rows if row["mapped"]), None)
    axis_max = min(100, max(10, math.ceil(max((row["ci_upper"] for row in rows), default=0) / 10) * 10))
    tested = outcomes["positive"] + outcomes["negative"]
    pooled_lower, pooled_upper = wilson_interval(outcomes["positive"], tested)
    return {
        "boundary_file": f"mappings/{filename}", "level": field["level"], "field": field["label"],
        "total": total, "missing": missing, "mapped": mapped_count,
        "mapped_percentage": mapped_count * 100 / total if total else None,
        "mapped_ci_lower": mapped_ci_lower, "mapped_ci_upper": mapped_ci_upper,
        "mapped_locations": len(mapped), "highest": highest, "axis_max": axis_max,
        "mode": "prevalence" if result_mapping else "distribution",
        "result_label": result_mapping["label"] if result_mapping else "",
        "tested": tested, "positive": outcomes["positive"], "negative": outcomes["negative"],
        "unit_field": unit_field or "", "unit_missing": unit_missing, "duplicate_units": duplicate_units,
        "doubtful": outcomes["doubtful"], "excluded": outcomes["excluded"],
        "pooled_percentage": outcomes["positive"] * 100 / tested if tested else None,
        "pooled_ci_lower": pooled_lower, "pooled_ci_upper": pooled_upper,
        "values": {shape_id: mapped_positives[shape_id] * 100 / count for shape_id, count in mapped.items()} if result_mapping else {shape_id: count * 100 / total for shape_id, count in mapped.items()},
        "unmatched": sum(row["count"] for row in rows if not row["mapped"]),
        "counts": dict(mapped), "rows": rows,
    }
