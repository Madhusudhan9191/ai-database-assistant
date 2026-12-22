import logging
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class ConversationTurn(BaseModel):
    conversation_id: str
    last_question: str
    last_sql: str
    last_plan: Dict[str, Any] = Field(default_factory=dict)


class ConversationStateService:
    """Manages multi-turn conversation states and applies query plan deltas for follow-up questions."""

    _sessions: Dict[str, ConversationTurn] = {}

    def get_conversation_context(self, conversation_id: Optional[str]) -> Optional[ConversationTurn]:
        if not conversation_id or conversation_id not in self._sessions:
            return None
        return self._sessions[conversation_id]

    def update_conversation_context(self, conversation_id: str, question: str, sql: str, plan: Dict[str, Any]):
        if not conversation_id:
            return
        self._sessions[conversation_id] = ConversationTurn(
            conversation_id=conversation_id,
            last_question=question,
            last_sql=sql,
            last_plan=plan
        )
        logger.info(f"Updated ConversationState for {conversation_id}: question='{question}'")

    def apply_plan_delta(self, conversation_id: Optional[str], new_question: str, base_plan: Dict[str, Any]) -> Dict[str, Any]:
        """Applies follow-up modification deltas (e.g. 'Only 2025', 'Sort descending') onto previous execution plan."""
        turn = self.get_conversation_context(conversation_id)
        if not turn:
            return base_plan

        q_low = new_question.lower()
        modified_plan = dict(base_plan)

        # Delta Check 1: Year filter follow-up (e.g. "Only for 2025")
        if "only for " in q_low or "in " in q_low:
            words = q_low.split()
            for w in words:
                if w.isdigit() and len(w) == 4:
                    year_val = int(w)
                    filters = modified_plan.get("filters", [])
                    # Append or update year filter
                    filters.append({"column": "payment_year", "operator": "=", "value": year_val})
                    modified_plan["filters"] = filters

        # Delta Check 2: Sort order follow-up (e.g. "Sort descending")
        if "sort desc" in q_low or "descending" in q_low:
            if modified_plan.get("metrics"):
                modified_plan["order_by"] = f"{modified_plan['metrics'][0]} DESC"

        # Delta Check 3: Limit follow-up (e.g. "Top 5")
        if "top " in q_low:
            parts = q_low.split("top ")
            if len(parts) > 1 and parts[1].split()[0].isdigit():
                modified_plan["limit"] = int(parts[1].split()[0])

        return modified_plan
