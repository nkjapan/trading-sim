"""Configuration loading helpers.

PyYAML is the supported dependency listed in requirements.txt. A tiny fallback
parser is included so offline smoke tests can run in minimal sandboxes before
installing dependencies. It supports the simple key/value and one-level nested
mapping format used by this project's sample configs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict


def load_yaml_config(path: Path) -> Dict[str, Any]:
    """Load a YAML config file, using PyYAML when available."""

    try:
        import yaml  # type: ignore
    except ModuleNotFoundError:
        return _load_simple_yaml(path)

    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _load_simple_yaml(path: Path) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    current_map_key: str | None = None
    with path.open("r", encoding="utf-8") as f:
        for raw_line in f:
            line = _strip_comment(raw_line.rstrip("\n"))
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()
            if ":" not in stripped:
                continue
            key, value = stripped.split(":", 1)
            key = key.strip()
            value = value.strip()
            if indent == 0:
                if value == "":
                    result[key] = {}
                    current_map_key = key
                else:
                    result[key] = _parse_scalar(value)
                    current_map_key = None
            elif current_map_key is not None:
                nested = result.setdefault(current_map_key, {})
                if isinstance(nested, dict):
                    nested[key] = _parse_scalar(value)
    return result


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:i].rstrip()
    return line.rstrip()


def _parse_scalar(value: str) -> Any:
    if value in {"true", "True"}:
        return True
    if value in {"false", "False"}:
        return False
    if value in {"null", "None", "~"}:
        return None
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        if any(ch in value for ch in [".", "e", "E"]):
            return float(value)
        return int(value)
    except ValueError:
        return value
