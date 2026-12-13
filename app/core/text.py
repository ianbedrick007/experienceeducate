"""Text sanitization, date formatting, and local CSV audit-log utilities."""

from __future__ import annotations

import csv
import json
import os
import re
from typing import Any


def sanitize_filename(name: Any) -> str:
    """Strip characters invalid in Windows/POSIX filenames or Drive folder names."""
    if not name:
        return ""
    return re.sub(r'[\\/*?:"<>|]', "", str(name)).strip()


def clean_html(raw_html: Any) -> str:
    """Strip HTML tags from rich-text descriptions."""
    if not raw_html:
        return ""
    return re.sub(r"<.*?>", "", str(raw_html)).strip()


def format_iso_timestamp(date_str: Any) -> str:
    """Format ISO-8601 timestamps into clean 'YYYY-MM-DD HH:MM:SS' strings."""
    if not date_str:
        return ""
    raw = str(date_str).strip()
    if "T" in raw:
        base = raw.split(".")[0].split("+")[0].rstrip("Z")
        return base.replace("T", " ")
    return raw


def summarize_events(events_list: Any) -> str:
    """Render an ApprovalMax audit event array into an arrow-delimited summary."""
    if not events_list or not isinstance(events_list, list):
        return ""
    return " -> ".join(
        str(ev.get("eventType", "unknown")) for ev in events_list if isinstance(ev, dict)
    )


def _flatten_dict(data: dict[str, Any], parent_key: str = "", sep: str = "_") -> dict[str, Any]:
    items: list[tuple[str, Any]] = []
    for key, value in data.items():
        new_key = f"{parent_key}{sep}{key}" if parent_key else key
        if isinstance(value, dict):
            items.extend(_flatten_dict(value, new_key, sep=sep).items())
        elif isinstance(value, list):
            items.append((new_key, json.dumps(value)))
        else:
            items.append((new_key, value))
    return dict(items)


def _sort_csv_by_date(file_path: str, date_column: str = "createdAt") -> None:
    if not os.path.isfile(file_path):
        return
    with open(file_path, mode="r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = list(reader)
    if not rows or not fieldnames:
        return
    rows.sort(key=lambda r: r.get(date_column) or "", reverse=True)
    with open(file_path, mode="w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def append_to_csv_archive(file_path: str, data_dict: dict[str, Any]) -> None:
    """Append a flattened record to a local CSV backup archive and sort newest-first."""
    flat_data = _flatten_dict(data_dict)
    file_exists = os.path.isfile(file_path)

    existing_headers: list[str] = []
    if file_exists:
        with open(file_path, mode="r", newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            existing_headers = next(reader, [])

    all_headers = list(dict.fromkeys(existing_headers + list(flat_data.keys())))

    if file_exists and set(all_headers) == set(existing_headers):
        with open(file_path, mode="a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=existing_headers)
            writer.writerow(flat_data)
    else:
        rows: list[dict[str, Any]] = []
        if file_exists:
            with open(file_path, mode="r", newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        rows.append(flat_data)
        parent = os.path.dirname(os.path.abspath(file_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(file_path, mode="w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=all_headers)
            writer.writeheader()
            writer.writerows(rows)

    _sort_csv_by_date(file_path)
