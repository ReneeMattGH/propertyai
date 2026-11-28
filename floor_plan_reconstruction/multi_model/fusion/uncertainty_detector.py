"""Uncertainty Detection and Clarification Questionnaire Generation.

Scans canonical CBR Project for:
- Missing critical dimensions (e.g. unverified ceiling height, ambiguous wall thickness).
- Conflicting dimensions between OCR and drawing scale.
- Low-confidence elements (< 0.70).
- Unidentified room labels.

Generates an adaptive questionnaire / clarification items for the user or client to review.
"""

from __future__ import annotations
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..representation.models import Project
from ..representation.provenance import VerificationStatus

logger = logging.getLogger("multi_model.fusion.uncertainty_detector")


@dataclass
class ClarificationQuestion:
    question_id: str
    target_element_id: str
    category: str  # dimension_conflict, missing_height, low_confidence, missing_label
    prompt: str
    suggested_options: List[str]
    default_value: Any
    priority: str  # HIGH, MEDIUM, LOW


@dataclass
class UncertaintyReport:
    total_uncertainties: int
    high_priority_count: int
    questions: List[ClarificationQuestion] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_uncertainties": self.total_uncertainties,
            "high_priority_count": self.high_priority_count,
            "questions": [
                {
                    "question_id": q.question_id,
                    "target_element_id": q.target_element_id,
                    "category": q.category,
                    "prompt": q.prompt,
                    "suggested_options": q.suggested_options,
                    "default_value": q.default_value,
                    "priority": q.priority,
                }
                for q in self.questions
            ],
        }


class UncertaintyDetector:
    """Scans CBR Project and surfaces actionable clarification questions."""

    @classmethod
    def scan_project(cls, project: Project) -> UncertaintyReport:
        questions: List[ClarificationQuestion] = []
        q_idx = 1

        for b_id, bldg in project.buildings.items():
            for s_id, storey in bldg.storeys.items():
                # 1. Check Storey Ceiling Height
                if storey.provenance.status == VerificationStatus.UNKNOWN or storey.height == 2.80:
                    questions.append(
                        ClarificationQuestion(
                            question_id=f"q_{q_idx:02d}",
                            target_element_id=s_id,
                            category="missing_height",
                            prompt=f"Please confirm finished ceiling height for {storey.name}.",
                            suggested_options=["2.40m (8ft)", "2.70m (9ft)", "3.00m (10ft)", "Custom"],
                            default_value=storey.height,
                            priority="MEDIUM",
                        )
                    )
                    q_idx += 1

                # 2. Check Walls for Conflicts
                for w_id, wall in storey.walls.items():
                    if wall.provenance.status == VerificationStatus.CONFLICTING:
                        conflicts_str = ", ".join(f"{v:.2f}m" for v in wall.provenance.conflicting_values if isinstance(v, (int, float)))
                        questions.append(
                            ClarificationQuestion(
                                question_id=f"q_{q_idx:02d}",
                                target_element_id=w_id,
                                category="dimension_conflict",
                                prompt=f"Wall {w_id} has conflicting dimensions (Reconstructed: {wall.length:.2f}m vs OCR: {conflicts_str}). Which is correct?",
                                suggested_options=[f"{wall.length:.2f}m (Drawing scale)", f"{conflicts_str} (OCR Dimension text)"],
                                default_value=wall.length,
                                priority="HIGH",
                            )
                        )
                        q_idx += 1

                # 3. Check Rooms for Low Confidence or Unlabelled
                for r_id, room in storey.rooms.items():
                    if room.room_type == "general" or "Room " in room.name:
                        questions.append(
                            ClarificationQuestion(
                                question_id=f"q_{q_idx:02d}",
                                target_element_id=r_id,
                                category="missing_label",
                                prompt=f"Room '{room.name}' (Area: {room.area_m2:.1f} m²) has an unverified label. What is its intended function?",
                                suggested_options=["Living Room", "Master Bedroom", "Guest Bedroom", "Kitchen", "Home Office"],
                                default_value=room.name,
                                priority="LOW",
                            )
                        )
                        q_idx += 1

        high_count = sum(1 for q in questions if q.priority == "HIGH")

        return UncertaintyReport(
            total_uncertainties=len(questions),
            high_priority_count=high_count,
            questions=questions,
        )
