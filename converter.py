from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple, Union

def _to_snake_lower(s: str) -> str:
    """Normalize a column/field name: strip non-alphanum, collapse spaces, lower_snake."""
    # remove anything that isn't letter/number/underscore/space
    cleaned = re.sub(r"[^A-Za-z0-9_ ]+", "", s or "")
    # collapse multiple spaces/underscores
    cleaned = re.sub(r"[\s]+", "_", cleaned.strip())
    cleaned = re.sub(r"__+", "_", cleaned)
    return cleaned.lower()

def _normalize_value(v: Any) -> Any:
    """Make values safe for JSON/ES. Datetime/date -> ISO; Decimal -> float."""
    if isinstance(v, datetime):
        # keep timezone-naive ISO; ES can parse if mapped as date, else it's a plain string
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v

def _build_table_column_sets(oracletablestoelastic: Dict[str, List[Dict[str, Any]]]) -> Dict[str, set]:
    """table -> set of normalized column names derived from schema"""
    tbl_cols = {}
    for tname, cols in oracletablestoelastic.items():
        norm_tname = _to_snake_lower(tname)
        tbl_cols[norm_tname] = { _to_snake_lower(c["name"]) for c in cols }
    return tbl_cols

def _extract_root_table(oracletablesjoin: List[Dict[str, Any]]) -> str:
    """Find a root table: a parent that never appears as a child. Assumes single-root graph."""
    parents = { _to_snake_lower(j["parentTable"]) for j in oracletablesjoin }
    children = { _to_snake_lower(j["childTable"]) for j in oracletablesjoin }
    roots = list(parents - children)
    # fallback: if none (cycle), pick an arbitrary parent
    return roots[0] if roots else (list(parents)[0] if parents else None)

def _nested_field_name_for_child(es_mapping: Dict[str, Any], child_table_snake: str) -> str:
    """
    Decide which ES field to use for a child nested table.
    Prefers a nested field whose name includes the child table name, otherwise child_table + '_items'.
    """
    props = (es_mapping or {}).get("mappings", {}).get("properties", {})
    # collect nested fields
    candidates = [name for name, spec in props.items() if isinstance(spec, dict) and spec.get("type") == "nested"]
    # try exact or contains matches
    for name in candidates:
        if child_table_snake in name:
            return name
    # fallback
    return f"{child_table_snake}_items"

def _first_id_key(table_cols: set) -> str:
    """Choose a likely id field from a set of columns."""
    # prefer exact matches ending with _id
    ids = [c for c in table_cols if c.endswith("_id")]
    return sorted(ids)[0] if ids else None

def rows_to_es_docs(
        oracle_rows: Iterable[Dict[str, Any]],
        oracletables: List[str],
        oracletablesjoin: List[Dict[str, Any]],
        oracletablestoelastic: Dict[str, List[Dict[str, Any]]],
        es_mapping: Dict[str, Any],
        root_table: str = None,
        id_field_name: Union[str, Sequence[str], None] = "customer_id",  # << use this column for ES _id (case-insensitive)
) -> List[Dict[str, Any]]:
    """
    Convert denormalized Oracle rows (join of customers + child tables) into
    1 ES doc per root entity with nested child arrays (per mapping/joins).
    Adds `_id` to each doc from `id_field_name` (default: customer_id).
    """
    oracle_tables_norm = { _to_snake_lower(t) for t in oracletables }
    table_cols = _build_table_column_sets(oracletablestoelastic)

    root_table_snake = _to_snake_lower(root_table) if root_table else _extract_root_table(oracletablesjoin)
    if not root_table_snake:
        raise ValueError("Unable to infer root table from joins; please provide root_table.")

    child_specs = {}
    for j in oracletablesjoin:
        p = _to_snake_lower(j["parentTable"])
        c = _to_snake_lower(j["childTable"])
        if p == root_table_snake and j.get("type", "").lower() == "nested":
            child_specs[c] = {
                "parentField": _to_snake_lower(j["parentField"]),
                "childField": _to_snake_lower(j["childField"]),
                "type": "nested",
            }

    # Determine root key field
    if child_specs:
        root_key_candidates = { spec["parentField"] for spec in child_specs.values() if spec.get("parentField") }
        root_key_field = sorted(root_key_candidates)[0]
    else:
        root_key_field = _first_id_key(table_cols.get(root_table_snake, set())) or "id"

    # Override with explicit id field if provided (supports single or multi-column IDs)
    normalized_id_fields: List[str] = []

    def _add_id_field(field: Any) -> None:
        if isinstance(field, str):
            trimmed = field.strip()
            if not trimmed:
                return
            normalized = _to_snake_lower(trimmed)
            if normalized not in normalized_id_fields:
                normalized_id_fields.append(normalized)

    if isinstance(id_field_name, str):
        _add_id_field(id_field_name)
    elif isinstance(id_field_name, (list, tuple, set)):
        for field in id_field_name:
            _add_id_field(field)

    if normalized_id_fields:
        root_key_field = normalized_id_fields[0]

    child_to_nested_field = {
        child: _nested_field_name_for_child(es_mapping, child) for child in child_specs.keys()
    }

    docs_by_root: Dict[Any, Dict[str, Any]] = {}
    dedupe_index: Dict[Any, Dict[str, Dict[Tuple, bool]]] = defaultdict(lambda: defaultdict(dict))
    child_id_field_by_table = { child: _first_id_key(table_cols.get(child, set())) for child in child_specs.keys() }
    table_cols_cache = { t: table_cols.get(t, set()) for t in oracle_tables_norm }

    for raw in oracle_rows:
        row = { _to_snake_lower(k): _normalize_value(v) for k, v in raw.items() }

        per_table_values: Dict[str, Dict[str, Any]] = { t: {} for t in oracle_tables_norm }
        for t in table_cols:
            if t not in per_table_values:
                per_table_values[t] = {}

        for col, val in row.items():
            for t, cols in table_cols_cache.items():
                if col in cols:
                    per_table_values[t][col] = val
                    break
            else:
                for t, cols in table_cols.items():
                    if col in cols:
                        per_table_values[t][col] = val
                        break

        root_vals = per_table_values.get(root_table_snake, {})
        if normalized_id_fields:
            if len(normalized_id_fields) == 1:
                root_id = root_vals.get(root_key_field) or row.get(root_key_field)
            else:
                composite_parts = []
                missing_component = False
                for field in normalized_id_fields:
                    value = root_vals.get(field)
                    if value is None:
                        value = row.get(field)
                    if value is None:
                        missing_component = True
                        break
                    composite_parts.append(str(value))
                if missing_component:
                    continue
                root_id = "::".join(composite_parts)
        else:
            root_id = root_vals.get(root_key_field) or row.get(root_key_field)
        if root_id is None:
            continue

        doc = docs_by_root.get(root_id)
        if doc is None:
            doc = {}
            for col, val in root_vals.items():
                doc[_to_snake_lower(col)] = val
            for child_tbl, nested_field in child_to_nested_field.items():
                if nested_field not in doc:
                    doc[nested_field] = []
            doc["_id"] = root_id            # << set ES doc id here
            docs_by_root[root_id] = doc
        else:
            for col, val in root_vals.items():
                if val is not None:
                    doc[_to_snake_lower(col)] = val

        for child_tbl, spec in child_specs.items():
            nested_field = child_to_nested_field[child_tbl]
            child_vals_full = per_table_values.get(child_tbl, {})
            if not child_vals_full:
                continue

            child_item = { _to_snake_lower(c): _normalize_value(v) for c, v in child_vals_full.items() if v is not None }

            id_key = child_id_field_by_table.get(child_tbl)
            if id_key and id_key in child_item:
                dedupe_key = (id_key, child_item.get(id_key))
            else:
                dedupe_key = tuple(sorted(child_item.items()))

            if dedupe_key in dedupe_index[root_id][nested_field]:
                continue

            doc[nested_field].append(child_item)
            dedupe_index[root_id][nested_field][dedupe_key] = True

    return list(docs_by_root.values())

