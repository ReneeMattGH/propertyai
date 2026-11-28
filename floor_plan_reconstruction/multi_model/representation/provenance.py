"""Provenance and verification tracking for Creston Building Representation (CBR).

Enforces strict architectural data integrity rules:
- Every property and element retains its origin and extraction provenance.
- Inferred properties (AI/heuristics) are NEVER automatically upgraded to VERIFIED.
- Human / client confirmation is strictly required to move to CLIENT_CONFIRMED or VERIFIED.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, List, Optional


class VerificationStatus(str, Enum):
    """Status indicating how trustworthy a given piece of data is."""
    VERIFIED = "VERIFIED"                  # Confirmed by physical measurement, architectural survey, or ground truth
    CLIENT_CONFIRMED = "CLIENT_CONFIRMED"  # Confirmed or explicitly entered by the client/architect
    AI_INFERRED = "AI_INFERRED"            # Inferred by an AI model (VLM, segmentation, heuristic)
    UNKNOWN = "UNKNOWN"                    # Placeholder or default value without observation
    CONFLICTING = "CONFLICTING"            # Disagreement between multiple sources (e.g. OCR text vs drawing scale)


class ExtractionMethod(str, Enum):
    """Method used to extract or derive a value."""
    MANUAL_INPUT = "MANUAL_INPUT"
    OCR_DIMENSION = "OCR_DIMENSION"
    VLM_MULTIMODAL = "VLM_MULTIMODAL"
    SEGMENTATION_MASK = "SEGMENTATION_MASK"
    GEOMETRIC_INFERENCE = "GEOMETRIC_INFERENCE"
    HEURISTIC_RULE = "HEURISTIC_RULE"
    EXTERNAL_FILE = "EXTERNAL_FILE"
    DEFAULT_FALLBACK = "DEFAULT_FALLBACK"


@dataclass
class ProvenanceRecord:
    """Detailed provenance tracking for architectural elements and properties."""
    status: VerificationStatus = VerificationStatus.UNKNOWN
    method: ExtractionMethod = ExtractionMethod.DEFAULT_FALLBACK
    source_document: Optional[str] = None
    confidence: float = 0.0
    extracted_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    notes: Optional[str] = None
    conflicting_values: List[Any] = field(default_factory=list)

    def is_trusted(self) -> bool:
        """True if the data has been verified or confirmed by a client/human."""
        return self.status in (VerificationStatus.VERIFIED, VerificationStatus.CLIENT_CONFIRMED)

    def mark_confirmed(self, notes: Optional[str] = None) -> ProvenanceRecord:
        """Promote to CLIENT_CONFIRMED. Allowed from any status."""
        return ProvenanceRecord(
            status=VerificationStatus.CLIENT_CONFIRMED,
            method=ExtractionMethod.MANUAL_INPUT,
            source_document=self.source_document,
            confidence=1.0,
            extracted_at=datetime.now(timezone.utc).isoformat(),
            notes=notes or f"Promoted to CLIENT_CONFIRMED from {self.status.value}",
            conflicting_values=self.conflicting_values,
        )

    def mark_conflict(self, alternate_value: Any, notes: Optional[str] = None) -> ProvenanceRecord:
        """Mark as conflicting when two sources provide divergent measurements."""
        new_conflicts = list(self.conflicting_values)
        new_conflicts.append(alternate_value)
        return ProvenanceRecord(
            status=VerificationStatus.CONFLICTING,
            method=self.method,
            source_document=self.source_document,
            confidence=min(self.confidence, 0.4),
            extracted_at=datetime.now(timezone.utc).isoformat(),
            notes=notes or f"Conflict detected with alternate value: {alternate_value}",
            conflicting_values=new_conflicts,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "method": self.method.value,
            "source_document": self.source_document,
            "confidence": round(self.confidence, 4),
            "extracted_at": self.extracted_at,
            "notes": self.notes,
            "conflicting_values": self.conflicting_values,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProvenanceRecord:
        return cls(
            status=VerificationStatus(data.get("status", VerificationStatus.UNKNOWN.value)),
            method=ExtractionMethod(data.get("method", ExtractionMethod.DEFAULT_FALLBACK.value)),
            source_document=data.get("source_document"),
            confidence=float(data.get("confidence", 0.0)),
            extracted_at=data.get("extracted_at", datetime.now(timezone.utc).isoformat()),
            notes=data.get("notes"),
            conflicting_values=data.get("conflicting_values", []),
        )
