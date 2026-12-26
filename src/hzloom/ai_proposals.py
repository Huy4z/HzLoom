"""Public AI proposal API: schemas, strict validation, and field-level diff helpers."""

from __future__ import annotations

from hzloom.ai_proposal_engine import (
    build_ai_snapshot,
    build_proposal_diffs,
    parse_proposal_patch,
    validate_and_build_mutation,
)
from hzloom.ai_proposal_schemas import (
    SENSITIVE_AI_FIELDS,
    AiDiffCategory,
    AiFieldDiff,
    AiKickstartApplyRequest,
    AiKickstartApplyResponse,
    AiKickstartProposalResponse,
    AiProposalPatch,
    AiProposalSource,
    AiProposalStatus,
    AiProposalValidationError,
    AiTuneApplyRequest,
    AiTuneProposalRequest,
    AiTuneProposalResponse,
    NotesApplyAction,
    ValidatedAiMutation,
    field_label,
    is_default_auto_kickstart_eligible,
    is_sensitive_field,
)

__all__ = [
    "SENSITIVE_AI_FIELDS",
    "AiDiffCategory",
    "AiFieldDiff",
    "AiKickstartApplyRequest",
    "AiKickstartApplyResponse",
    "AiKickstartProposalResponse",
    "AiProposalPatch",
    "AiProposalSource",
    "AiProposalStatus",
    "AiProposalValidationError",
    "AiTuneApplyRequest",
    "AiTuneProposalRequest",
    "AiTuneProposalResponse",
    "NotesApplyAction",
    "ValidatedAiMutation",
    "build_ai_snapshot",
    "build_proposal_diffs",
    "field_label",
    "is_default_auto_kickstart_eligible",
    "is_sensitive_field",
    "parse_proposal_patch",
    "validate_and_build_mutation",
]
