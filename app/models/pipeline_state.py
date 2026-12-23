import uuid
import time
from datetime import datetime, timezone
from typing import Any, Optional, Dict, List
from pydantic import BaseModel, Field


class ConfidenceBreakdown(BaseModel):
    intent_score: float = 1.0
    retrieval_score: float = 1.0
    join_score: float = 1.0
    validation_score: float = 1.0
    explain_score: float = 1.0

    @property
    def overall_score(self) -> float:
        """Weighted score across all 5 pipeline signals."""
        return round(
            (self.intent_score * 0.20) +
            (self.retrieval_score * 0.20) +
            (self.join_score * 0.20) +
            (self.validation_score * 0.20) +
            (self.explain_score * 0.20),
            2
        )


class PipelineState(BaseModel):
    """Central PipelineState context object flowing through every stage of the agentic pipeline."""
    request_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    conversation_id: Optional[str] = None
    user_id: Optional[int] = None
    question: str
    database_type: str = "postgres"
    schema_hash: Optional[str] = None
    
    intent: Optional[str] = None
    entities: List[str] = Field(default_factory=list)
    retrieved_documents: List[Dict[str, Any]] = Field(default_factory=list)
    join_path: List[str] = Field(default_factory=list)
    execution_plan: Optional[Dict[str, Any]] = None
    
    generated_sql: Optional[str] = None
    optimized_sql: Optional[str] = None
    
    validation_result: Optional[Dict[str, Any]] = None
    execution_result: Optional[Dict[str, Any]] = None
    
    confidence: ConfidenceBreakdown = Field(default_factory=ConfidenceBreakdown)
    telemetry: Dict[str, Any] = Field(default_factory=dict)
    
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def copy_with(self, **kwargs) -> "PipelineState":
        """Returns a new PipelineState with updated fields, preserving immutability patterns."""
        data = self.model_dump()
        data.update(kwargs)
        return PipelineState(**data)
