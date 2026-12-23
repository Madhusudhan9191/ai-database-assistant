import logging
from typing import Dict, Any
from app.models.pipeline_state import PipelineState, ConfidenceBreakdown

logger = logging.getLogger(__name__)


class TelemetryService:
    """Calculates multi-signal confidence scores and compiles execution telemetry for Query Analysis UI."""

    def evaluate_confidence(self, state: PipelineState) -> ConfidenceBreakdown:
        intent_score = 1.0 if state.intent else 0.5
        retrieval_score = 1.0 if len(state.retrieved_documents) > 0 else 0.3
        join_score = 1.0 if len(state.join_path) > 0 or len(state.entities) <= 1 else 0.4
        val_score = 1.0 if state.validation_result and state.validation_result.get("is_valid") else 0.5
        explain_score = 1.0 if state.execution_result and state.execution_result.get("success") else 0.4

        breakdown = ConfidenceBreakdown(
            intent_score=intent_score,
            retrieval_score=retrieval_score,
            join_score=join_score,
            validation_score=val_score,
            explain_score=explain_score
        )
        return breakdown

    def build_query_analysis(self, state: PipelineState) -> Dict[str, Any]:
        """Constructs Query Analysis data dictionary for frontend accordion rendering."""
        breakdown = self.evaluate_confidence(state)
        return {
            "request_id": state.request_id,
            "intent": state.intent or "UNKNOWN",
            "relevant_tables": [d["table_name"] for d in state.retrieved_documents],
            "join_path": state.join_path,
            "schema_hash": state.schema_hash,
            "confidence": {
                "overall_score": breakdown.overall_score,
                "intent_score": breakdown.intent_score,
                "retrieval_score": breakdown.retrieval_score,
                "join_score": breakdown.join_score,
                "validation_score": breakdown.validation_score,
                "explain_score": breakdown.explain_score
            },
            "telemetry": state.telemetry
        }
