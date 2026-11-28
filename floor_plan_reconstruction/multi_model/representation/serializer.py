"""Serialization and schema validation for Creston Building Representation (CBR)."""

from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .models import Project


class CBRSerializer:
    """Serializes and deserializes canonical CBR Project models to/from JSON."""

    SCHEMA_VERSION = "1.0.0"

    @classmethod
    def to_json(cls, project: Project, indent: int = 2) -> str:
        return json.dumps(project.to_dict(), indent=indent)

    @classmethod
    def to_file(cls, project: Project, file_path: str | Path, indent: int = 2) -> None:
        p = Path(file_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(cls.to_json(project, indent=indent))

    @classmethod
    def from_json(cls, json_str: str) -> Project:
        data = json.loads(json_str)
        is_valid, errors = cls.validate_data(data)
        if not is_valid:
            raise ValueError(f"Invalid CBR schema: {'; '.join(errors)}")
        return Project.from_dict(data)

    @classmethod
    def from_file(cls, file_path: str | Path) -> Project:
        with open(file_path, "r", encoding="utf-8") as f:
            return cls.from_json(f.read())

    @classmethod
    def validate_data(cls, data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        errors: List[str] = []
        if not isinstance(data, dict):
            return False, ["Root object must be a dictionary"]

        if "id" not in data or not data["id"]:
            errors.append("Project 'id' is required")
        if "name" not in data or not data["name"]:
            errors.append("Project 'name' is required")
        if "schema_version" not in data:
            errors.append("Project 'schema_version' is required")

        return len(errors) == 0, errors
