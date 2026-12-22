import hashlib
import json
import math
import os
import re
import logging
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

import numpy as np

logger = logging.getLogger(__name__)


class TableDocument(BaseModel):
    table_name: str
    description: str
    columns: List[str]
    relationships: List[str] = Field(default_factory=list)
    business_rules: List[str] = Field(default_factory=list)
    common_metrics: List[str] = Field(default_factory=list)
    example_questions: List[str] = Field(default_factory=list)

    def to_searchable_text(self) -> str:
        """Flattens table document into rich searchable text for semantic vector matching."""
        cols_text = ", ".join(self.columns)
        rels_text = "; ".join(self.relationships)
        rules_text = "; ".join(self.business_rules)
        metrics_text = "; ".join(self.common_metrics)
        questions_text = "; ".join(self.example_questions)
        
        return (
            f"Table: {self.table_name}. "
            f"Description: {self.description}. "
            f"Columns: {cols_text}. "
            f"Relationships: {rels_text}. "
            f"Business Rules: {rules_text}. "
            f"Metrics: {metrics_text}. "
            f"Example Questions: {questions_text}"
        )


def compute_schema_hash(schema_dict: Dict[str, Any]) -> str:
    """Computes a SHA256 fingerprint hash for a given database schema structure."""
    canonical_str = json.dumps(schema_dict, sort_keys=True)
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


class VectorRetriever:
    """TF-IDF / Cosine Similarity Vector Retriever for Table Knowledge Documents."""

    def __init__(self, documents: List[TableDocument]):
        self.documents = documents
        self.vocab: Dict[str, int] = {}
        self.doc_vectors: List[Dict[str, float]] = []
        self._build_index()

    def _tokenize(self, text: str) -> List[str]:
        words = re.findall(r"\b[a-zA-Z0-9_]+\b", text.lower())
        return [w for w in words if len(w) > 1]

    def _build_index(self):
        tokenized_docs = [self._tokenize(doc.to_searchable_text()) for doc in self.documents]
        
        # Calculate term frequencies & document frequencies
        doc_freqs: Dict[str, int] = {}
        for tokens in tokenized_docs:
            unique_tokens = set(tokens)
            for token in unique_tokens:
                doc_freqs[token] = doc_freqs.get(token, 0) + 1

        num_docs = len(self.documents) or 1
        
        # Build TF-IDF vectors for documents
        for tokens in tokenized_docs:
            tf: Dict[str, int] = {}
            for t in tokens:
                tf[t] = tf.get(t, 0) + 1
            
            vec: Dict[str, float] = {}
            length_sq = 0.0
            for t, freq in tf.items():
                idf = math.log((num_docs + 1) / (doc_freqs.get(t, 1) + 1)) + 1.0
                val = freq * idf
                vec[t] = val
                length_sq += val * val

            norm = math.sqrt(length_sq) or 1.0
            for t in vec:
                vec[t] /= norm

            self.doc_vectors.append(vec)

    def retrieve(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Retrieves the top-k most relevant TableDocuments matching the user query."""
        query_tokens = self._tokenize(query)
        if not query_tokens:
            return [{"table_name": doc.table_name, "score": 0.5, "doc": doc} for doc in self.documents[:top_k]]

        q_tf: Dict[str, int] = {}
        for t in query_tokens:
            q_tf[t] = q_tf.get(t, 0) + 1

        q_vec: Dict[str, float] = {}
        length_sq = 0.0
        for t, freq in q_tf.items():
            q_vec[t] = float(freq)
            length_sq += float(freq * freq)

        norm = math.sqrt(length_sq) or 1.0
        for t in q_vec:
            q_vec[t] /= norm

        results = []
        for idx, doc_vec in enumerate(self.doc_vectors):
            similarity = 0.0
            for token, val in q_vec.items():
                if token in doc_vec:
                    similarity += val * doc_vec[token]

            # Boost if table name matches token directly
            table_name = self.documents[idx].table_name.lower()
            for token in query_tokens:
                if token == table_name or token in table_name:
                    similarity += 0.35

            results.append({
                "table_name": self.documents[idx].table_name,
                "score": round(similarity, 3),
                "document": self.documents[idx].model_dump()
            })

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]


class AzureEmbeddingRetriever:
    """Dense-embedding retriever using Azure OpenAI embeddings, with the same
    .retrieve() interface as VectorRetriever -- a drop-in replacement.

    Automatically falls back to the TF-IDF VectorRetriever if Azure OpenAI
    credentials aren't configured (AZURE_OPENAI_API_KEY / AZURE_OPENAI_ENDPOINT
    env vars) or if any embedding API call fails. This means it's safe to wire
    in as the default retriever right now, even before Azure resources are
    provisioned -- retrieval quality just won't improve until the env vars
    are set, but nothing breaks.

    Required env vars once you have an Azure OpenAI resource:
      AZURE_OPENAI_API_KEY
      AZURE_OPENAI_ENDPOINT           e.g. https://your-resource.openai.azure.com
      AZURE_OPENAI_EMBEDDING_DEPLOYMENT   deployment name for your embedding model
                                            (default: "text-embedding-3-small")
      AZURE_OPENAI_API_VERSION        (default: "2024-02-01")
    """

    def __init__(self, documents: List[TableDocument], deployment_name: Optional[str] = None):
        self.documents = documents
        self.deployment_name = deployment_name or os.getenv(
            "AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small"
        )
        self._fallback: Optional[VectorRetriever] = None
        self._doc_embeddings: Optional[np.ndarray] = None
        self._client = None

        try:
            self._client = self._build_client()
            texts = [doc.to_searchable_text() for doc in documents]
            self._doc_embeddings = np.array(self._embed(texts))
            logger.info(
                f"AzureEmbeddingRetriever: loaded {len(documents)} table docs "
                f"using deployment '{self.deployment_name}'."
            )
        except Exception as exc:
            logger.warning(
                f"AzureEmbeddingRetriever: Azure OpenAI unavailable ({exc}). "
                f"Falling back to TF-IDF VectorRetriever."
            )
            self._fallback = VectorRetriever(documents)

    def _build_client(self):
        from openai import AzureOpenAI

        api_key = os.environ["AZURE_OPENAI_API_KEY"]
        endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
        api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-02-01")
        return AzureOpenAI(api_key=api_key, azure_endpoint=endpoint, api_version=api_version)

    def _embed(self, texts: List[str]) -> List[List[float]]:
        response = self._client.embeddings.create(model=self.deployment_name, input=texts)
        return [item.embedding for item in response.data]

    def retrieve(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        if self._fallback is not None:
            return self._fallback.retrieve(query, top_k=top_k)

        try:
            q_emb = np.array(self._embed([query])[0])
        except Exception as exc:
            logger.warning(f"AzureEmbeddingRetriever: query embedding failed ({exc}). Falling back to TF-IDF.")
            self._fallback = VectorRetriever(self.documents)
            return self._fallback.retrieve(query, top_k=top_k)

        doc_norms = np.linalg.norm(self._doc_embeddings, axis=1)
        q_norm = np.linalg.norm(q_emb) or 1e-8
        similarities = (self._doc_embeddings @ q_emb) / (doc_norms * q_norm + 1e-8)

        results = []
        for idx, score in enumerate(similarities):
            results.append({
                "table_name": self.documents[idx].table_name,
                "score": round(float(score), 3),
                "document": self.documents[idx].model_dump(),
            })

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]


def build_sample_schema_documents() -> List[TableDocument]:
    """Generates standard table-level knowledge documents for the default property management domain."""
    return [
        TableDocument(
            table_name="owners",
            description="Stores property owner details, contact numbers, email addresses, and cities.",
            columns=["owner_id", "owner_name", "phone", "email", "city"],
            relationships=["owners.owner_id -> properties.owner_id"],
            business_rules=["Owners can own multiple properties."],
            common_metrics=["Total owners count"],
            example_questions=["List all property owners in Bangalore", "How many owners do we have?"]
        ),
        TableDocument(
            table_name="properties",
            description="Stores property buildings, PG names, addresses, cities, total rooms, total beds, status, and property type.",
            columns=["property_id", "owner_id", "property_name", "address", "city", "total_rooms", "total_beds", "status", "property_type"],
            relationships=["properties.owner_id -> owners.owner_id", "properties.property_id -> rooms.property_id", "properties.property_id -> expenses.property_id"],
            business_rules=["Property type can be Men, Women, or Co-Living.", "Status is Active or Inactive."],
            common_metrics=["Total properties", "Total beds capacity"],
            example_questions=["Show properties in Hyderabad", "Which PG has the most rooms?"]
        ),
        TableDocument(
            table_name="rooms",
            description="Stores room details within properties, room numbers, sharing types, capacity, occupied beds, rent per bed, and occupancy status.",
            columns=["room_id", "property_id", "room_no", "sharing_type", "capacity", "occupied_beds", "rent_per_bed", "status"],
            relationships=["rooms.property_id -> properties.property_id", "rooms.room_id -> tenants.room_id"],
            business_rules=["Rent per bed depends on sharing type.", "Status is Occupied or Vacant."],
            common_metrics=["Occupancy rate", "Average rent per bed"],
            example_questions=["List vacant rooms in Sunrise PG", "What is the average rent per bed?"]
        ),
        TableDocument(
            table_name="tenants",
            description="Stores resident tenant information, assigned room, joining date, leaving date, status, emergency contact, and occupation.",
            columns=["tenant_id", "tenant_name", "phone", "room_id", "joining_date", "leaving_date", "status", "emergency_contact", "occupation"],
            relationships=["tenants.room_id -> rooms.room_id", "tenants.tenant_id -> payments.tenant_id"],
            business_rules=["Tenant status can be Active, Notice Period, or Vacated.", "Tenants link to rooms."],
            common_metrics=["Active tenant count"],
            example_questions=["How many active tenants are there?", "Show tenants who joined in 2025"]
        ),
        TableDocument(
            table_name="payments",
            description="Stores monthly rent payment transactions collected from tenants, payment month, payment year, amount, payment date, payment status, and late fees.",
            columns=["payment_id", "tenant_id", "payment_month", "payment_year", "amount", "payment_date", "payment_status", "late_fee"],
            relationships=["payments.tenant_id -> tenants.tenant_id"],
            business_rules=["Payments never contain property_id directly; join via tenants -> rooms -> properties.", "Payment status can be Paid, Pending, Overdue, or Partially Paid."],
            common_metrics=["Total Revenue = SUM(amount)", "Total Late Fees = SUM(late_fee)"],
            example_questions=["Show total revenue for 2025", "How much rent was collected by property?", "List pending payments"]
        ),
        TableDocument(
            table_name="expenses",
            description="Stores property operational expenses, cost categories (electricity, water, repairs, cleaning), expense date, amount, and descriptions.",
            columns=["expense_id", "property_id", "category", "amount", "expense_date", "description"],
            relationships=["expenses.property_id -> properties.property_id"],
            business_rules=["Net Income = SUM(payments.amount) - SUM(expenses.amount)."],
            common_metrics=["Total Expenses = SUM(amount)"],
            example_questions=["Show total electricity expenses", "What are the total operational costs by property?"]
        ),
        TableDocument(
            table_name="maintenance_requests",
            description="Stores property maintenance and repair requests logged by tenants, issue type (plumbing, electrical, AC repair), request date, status, priority, and estimated cost.",
            columns=["request_id", "tenant_id", "room_id", "issue_type", "description", "request_date", "status", "priority", "estimated_cost"],
            relationships=["maintenance_requests.tenant_id -> tenants.tenant_id", "maintenance_requests.room_id -> rooms.room_id"],
            business_rules=["Status can be Open, In Progress, Resolved, or Closed."],
            common_metrics=["Total Maintenance Cost = SUM(estimated_cost)", "Open Requests Count"],
            example_questions=["Show open maintenance requests", "Which property has the highest plumbing repair costs?"]
        )
    ]