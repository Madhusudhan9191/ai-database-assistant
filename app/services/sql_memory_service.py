import logging
from typing import List, Dict, Any, Optional
from app.db.metadata_db import save_sql_memory, get_sql_memory_examples

logger = logging.getLogger(__name__)


class SQLMemoryService:
    """Service to handle SHA256 fingerprinted SQL Memory recall and persistence."""

    def remember_query(
        self,
        schema_hash: str,
        question: str,
        generated_sql: str,
        execution_time_ms: int = 0,
        confidence_score: float = 1.0
    ):
        """Persists a verified question-SQL pair associated with a specific schema fingerprint."""
        if not schema_hash or not generated_sql:
            return
        save_sql_memory(
            schema_hash=schema_hash,
            question=question,
            generated_sql=generated_sql,
            execution_time_ms=execution_time_ms,
            confidence_score=confidence_score
        )
        logger.info(f"Persisted SQL Memory for schema_hash={schema_hash[:8]}... question='{question[:30]}...'")

    def recall_similar_queries(self, schema_hash: str, limit: int = 3) -> List[Dict[str, Any]]:
        """Recalls historical verified SQL queries matching the active database's SHA256 schema hash."""
        if not schema_hash:
            return []
        examples = get_sql_memory_examples(schema_hash=schema_hash, limit=limit)
        return examples
