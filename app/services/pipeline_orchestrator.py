import time
import logging
from typing import Optional, Dict, Any

from app.models.pipeline_state import PipelineState, ConfidenceBreakdown
from app.services.schema_rag_service import AzureEmbeddingRetriever, build_sample_schema_documents, compute_schema_hash
from app.services.join_graph_service import JoinGraph, build_default_join_graph
from app.services.query_planner_service import QueryPlannerAgent
from app.services.sql_optimizer_service import SQLOptimizerAgent
from app.services.sql_memory_service import SQLMemoryService

logger = logging.getLogger(__name__)


class PipelineOrchestrator:
    """Dependency-injected Multi-Agent Orchestrator controlling PipelineState transitions."""

    def __init__(
        self,
        retriever: Optional[Any] = None,
        join_graph: Optional[JoinGraph] = None,
        planner: Optional[QueryPlannerAgent] = None,
        optimizer: Optional[SQLOptimizerAgent] = None,
        memory_service: Optional[SQLMemoryService] = None
    ):
        self.retriever = retriever or AzureEmbeddingRetriever(build_sample_schema_documents())
        self.join_graph = join_graph or build_default_join_graph()
        self.planner = planner or QueryPlannerAgent()
        self.optimizer = optimizer or SQLOptimizerAgent()
        self.memory_service = memory_service or SQLMemoryService()

    def run_pipeline(self, initial_state: PipelineState) -> PipelineState:
        """Executes the agentic pipeline steps sequentially on PipelineState."""
        start_time = time.time()
        logger.info(f"[ORCHESTRATOR] Starting pipeline for request_id={initial_state.request_id} question='{initial_state.question}'")

        # Step 1: Retrieve relevant schema documents
        t0 = time.time()
        retrieved = self.retriever.retrieve(initial_state.question, top_k=4)
        t1 = time.time()
        retrieval_ms = int((t1 - t0) * 1000)

        table_names = [r["table_name"] for r in retrieved]
        schema_hash = compute_schema_hash({"tables": table_names})

        # Step 2: Resolve FK join graph path
        resolved_edges = self.join_graph.resolve_join_path_for_tables(table_names)
        join_clauses = [e.to_join_clause() for e in resolved_edges]

        # Step 3: Recall SQL Memory examples
        memory_examples = self.memory_service.recall_similar_queries(schema_hash=schema_hash, limit=2)

        # Update state after retrieval & join resolution
        state = initial_state.copy_with(
            retrieved_documents=retrieved,
            join_path=join_clauses,
            schema_hash=schema_hash,
            telemetry={"retrieval_latency_ms": retrieval_ms}
        )

        # Step 4: Execute Query Planner
        t2 = time.time()
        plan = self.planner.generate_plan(state)
        t3 = time.time()
        planning_ms = int((t3 - t2) * 1000)

        state = state.copy_with(
            intent=plan.intent,
            entities=plan.target_tables,
            execution_plan=plan.model_dump(),
            telemetry={**state.telemetry, "planning_latency_ms": planning_ms, "sql_memory_examples": memory_examples}
        )

        total_ms = int((time.time() - start_time) * 1000)
        state.telemetry["total_pipeline_latency_ms"] = total_ms

        logger.info(f"[ORCHESTRATOR] Pipeline state resolved for request_id={state.request_id} in {total_ms}ms (intent={state.intent})")
        return state