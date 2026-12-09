"""Shared dcc.Dropdown options for picking a registered table.

Full names share a long prefix (catalog.schema.bronze_...), so in a narrow
dropdown every option is cut off at the same place and the tables can't be
told apart. Options therefore show the table name only; the full name stays the
value, is shown on hover (``title``) and is searchable (``search``), so typing
any part of it filters the list. Both keys need Dash >= 2.1 (pinned < 4).
"""
from __future__ import annotations

from typing import Dict, Iterable, List

ALL_VALUE = "ALL"
INACTIVE_SUFFIX = " (inactive)"


def table_option(fqn: str, inactive: bool = False) -> Dict[str, str]:
    fqn = str(fqn or "").strip()
    suffix = INACTIVE_SUFFIX if inactive else ""
    short = fqn.rsplit(".", 1)[-1] if fqn else fqn
    return {
        "label": f"{short}{suffix}",
        "value": fqn,
        "title": f"{fqn}{suffix}",
        "search": f"{fqn}{suffix}",
    }


def disambiguate_table_labels(options: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Use schema.table for tables that share the same table name."""

    def _short(opt: Dict[str, str]) -> str:
        return str(opt.get("value") or "").rsplit(".", 1)[-1].lower()

    counts: Dict[str, int] = {}
    for opt in options:
        if opt.get("value") != ALL_VALUE:
            counts[_short(opt)] = counts.get(_short(opt), 0) + 1
    out = []
    for opt in options:
        item = dict(opt)
        if item.get("value") != ALL_VALUE and counts.get(_short(item), 0) > 1:
            parts = str(item.get("value") or "").split(".")
            suffix = INACTIVE_SUFFIX if str(item.get("label", "")).endswith(INACTIVE_SUFFIX) else ""
            item["label"] = ".".join(parts[-2:]) + suffix
        out.append(item)
    return out


def table_options(fqns: Iterable[str]) -> List[Dict[str, str]]:
    """Options for a list of full table names, sorted by the shown label."""
    seen = set()
    options = []
    for fqn in fqns:
        fqn = str(fqn or "").strip()
        if not fqn or fqn.lower() in seen:
            continue
        seen.add(fqn.lower())
        options.append(table_option(fqn))
    options.sort(key=lambda item: str(item.get("label") or "").lower())
    return disambiguate_table_labels(options)
