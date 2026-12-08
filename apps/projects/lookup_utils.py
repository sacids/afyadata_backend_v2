import re
import logging

logger = logging.getLogger(__name__)

# Tokens: field name, operator (optional), value (quoted or bare)
# Field names: letters, digits, underscores, dots, __ (Django path style)
_FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")

# Split on AND/OR at word boundaries, preserving the connector.
# We tokenize left-to-right so quoted values can contain 'and'/'or'.
_LOOKUP_RE = re.compile(r"^\[lookup\((.*)\)\](.+)$", re.DOTALL)


def _tokenize_filter(expr: str):
    """
    Tokenize an expression like:  title='james' and status="active" or x=1
    Yields ('clause', (field, value)) and ('op', 'AND'|'OR').
    Raises ValueError on malformed input.
    """
    tokens = []
    i, n = 0, len(expr)
    expecting_clause = True
    while i < n:
        # skip whitespace
        while i < n and expr[i].isspace():
            i += 1
        if i >= n:
            break

        if expecting_clause:
            m = _FIELD_RE.match(expr, i)
            if not m:
                raise ValueError(f"Expected field name at position {i} in {expr!r}")
            field = m.group(0)
            i = m.end()

            # optional whitespace, then '='
            while i < n and expr[i].isspace():
                i += 1
            if i >= n or expr[i] != "=":
                raise ValueError(f"Expected '=' after field {field!r} in {expr!r}")
            i += 1

            # optional whitespace, then value
            while i < n and expr[i].isspace():
                i += 1
            if i >= n:
                raise ValueError(f"Missing value for field {field!r} in {expr!r}")

            if expr[i] in ("'", '"'):
                quote = expr[i]
                i += 1
                start = i
                # naive: no escaped quotes inside; ODK users rarely need them
                end = expr.find(quote, i)
                if end == -1:
                    raise ValueError(f"Unterminated quote in {expr!r}")
                value = expr[start:end]
                i = end + 1
            else:
                # bare value: read until whitespace or AND/OR
                start = i
                while i < n and not expr[i].isspace():
                    i += 1
                value = expr[start:i]

            tokens.append(("clause", (field, value)))
            expecting_clause = False
        else:
            # expect AND / OR
            rest = expr[i:].lstrip()
            upper = rest[:3].upper()
            if upper == "AND":
                tokens.append(("op", "AND"))
                i += len(rest) - len(rest.lstrip()) + 3
            elif rest[:2].upper() == "OR":
                tokens.append(("op", "OR"))
                i += len(rest) - len(rest.lstrip()) + 2
            else:
                raise ValueError(f"Expected AND/OR at position {i} in {expr!r}")
            expecting_clause = True

    if expecting_clause and tokens:
        raise ValueError(f"Expression ends with operator in {expr!r}")
    if not tokens:
        raise ValueError(f"Empty filter expression in {expr!r}")
    return tokens


def _build_q(tokens):
    """
    Build a Django Q object from tokens with standard precedence:
    AND binds tighter than OR.
    """
    from django.db.models import Q

    # Split into OR-groups of AND-clauses
    groups = [[]]  # list of lists of (field, value)
    for kind, payload in tokens:
        if kind == "op" and payload == "OR":
            groups.append([])
        elif kind == "clause":
            groups[-1].append(payload)

    q = Q()
    for group in groups:
        group_q = Q()
        for field, value in group:
            orm_field = field
            if orm_field.startswith("form_data__"):
                # already correct; kept explicit for clarity
                pass
            group_q &= Q(**{f"{orm_field}__iexact": value})
        q |= group_q
    return q


def _normalize_return_path(return_field: str):
    """
    Returns (is_json_path, path_parts_or_attr).
    Supports nested JSON paths like form_data__owner__name.
    """
    if return_field.startswith("form_data__"):
        return True, return_field[len("form_data__"):].split("__")
    return False, return_field


class _LookupEvaluator:
    """
    Bound to a base_query + logger; extracted so the logic is testable
    without a full FormData instance.
    """

    def __init__(self, base_query, logger=logger):
        self.base_query = base_query
        self.logger = logger

    def evaluate(self, form_data_dict):
        evaluated = {}
        for key, value in form_data_dict.items():
            if isinstance(value, str):
                stripped = value.strip()
                m = _LOOKUP_RE.match(stripped)
                if m:
                    evaluated[key] = self._resolve(
                        filter_expr=m.group(1).strip(),
                        return_field=m.group(2).strip(),
                        original=value,
                    )
                    continue
            evaluated[key] = value
            
        print(f"Evaluated form_data: {evaluated}")
        return evaluated

    def _resolve(self, filter_expr, return_field, original):
        try:
            tokens = _tokenize_filter(filter_expr)
            q = _build_q(tokens)
            record = (
                self.base_query.filter(q)
                .order_by("-created_at")
                .first()
            )
        except Exception as e:
            self.logger.error(
                "Failed to evaluate lookup expression %r: %s", original, e
            )
            return None

        if record is None:
            return None

        is_json, path = _normalize_return_path(return_field)
        if is_json:
            node = record.form_data or {}
            for part in path:
                if not isinstance(node, dict):
                    return None
                node = node.get(part)
            return node
        return getattr(record, return_field, None)