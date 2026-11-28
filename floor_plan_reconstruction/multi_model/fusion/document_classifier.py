"""Document Ingestion and Classification for Multi-Document Architectural Bundles."""

from __future__ import annotations
import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("multi_model.fusion.document_classifier")


class DocumentCategory(str, Enum):
    FLOOR_PLAN = "FLOOR_PLAN"
    ELEVATION = "ELEVATION"
    SECTION = "SECTION"
    SITE_PLAN = "SITE_PLAN"
    SCHEDULE = "SCHEDULE"
    REFERENCE_PHOTO = "REFERENCE_PHOTO"
    UNKNOWN = "UNKNOWN"


@dataclass
class ClassifiedDocument:
    file_path: str
    file_name: str
    category: DocumentCategory
    confidence: float
    detected_metadata: Dict[str, Any]


class DocumentClassifier:
    """Classifies input documents into architectural categories."""

    KEYWORDS = {
        DocumentCategory.FLOOR_PLAN: ["floor", "plan", "ground", "first", "level", "storey", "layout"],
        DocumentCategory.ELEVATION: ["elevation", "north", "south", "east", "west", "facade", "front", "rear"],
        DocumentCategory.SECTION: ["section", "cross-section", "longitudinal", "sect"],
        DocumentCategory.SITE_PLAN: ["site", "plot", "boundary", "master"],
        DocumentCategory.SCHEDULE: ["schedule", "door schedule", "window schedule", "finishes"],
    }

    @classmethod
    def classify_file(cls, file_path: str | Path) -> ClassifiedDocument:
        p = Path(file_path)
        name_lower = p.stem.lower()

        best_category = DocumentCategory.UNKNOWN
        best_confidence = 0.5

        for category, keywords in cls.KEYWORDS.items():
            for kw in keywords:
                if kw in name_lower:
                    best_category = category
                    best_confidence = 0.90
                    break
            if best_category != DocumentCategory.UNKNOWN:
                break

        # Default to FLOOR_PLAN if unknown image format
        if best_category == DocumentCategory.UNKNOWN:
            best_category = DocumentCategory.FLOOR_PLAN
            best_confidence = 0.65

        return ClassifiedDocument(
            file_path=str(p),
            file_name=p.name,
            category=best_category,
            confidence=best_confidence,
            detected_metadata={"extension": p.suffix.lower()},
        )

    @classmethod
    def classify_bundle(cls, file_paths: List[str | Path]) -> List[ClassifiedDocument]:
        return [cls.classify_file(fp) for fp in file_paths]
