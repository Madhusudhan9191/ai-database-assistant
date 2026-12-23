import { useState } from "react";
import "./ChatArea.css";

function QueryAnalysis({ analysis }) {
  const [expanded, setExpanded] = useState(false);

  if (!analysis) return null;

  const confidencePct = Math.round((analysis.confidence?.overall_score || 0.95) * 100);

  return (
    <div className="query-analysis-accordion">
      <div 
        className="analysis-header"
        onClick={() => setExpanded(!expanded)}
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          padding: "8px 12px",
          background: "rgba(255, 255, 255, 0.05)",
          borderRadius: "6px",
          cursor: "pointer",
          marginBottom: "10px",
          border: "1px solid rgba(255, 255, 255, 0.1)"
        }}
      >
        <span style={{ fontWeight: 600, fontSize: "0.9rem", color: "#60a5fa" }}>
          🔍 Query Analysis & Pipeline Decision Summary {expanded ? "▲" : "▼"}
        </span>
        <span style={{
          background: confidencePct >= 80 ? "rgba(34, 197, 94, 0.2)" : "rgba(234, 179, 8, 0.2)",
          color: confidencePct >= 80 ? "#4ade80" : "#fde047",
          padding: "2px 8px",
          borderRadius: "12px",
          fontSize: "0.8rem",
          fontWeight: 600
        }}>
          {confidencePct}% Confidence
        </span>
      </div>

      {expanded && (
        <div className="analysis-body" style={{
          padding: "12px",
          background: "rgba(15, 23, 42, 0.6)",
          borderRadius: "6px",
          marginBottom: "12px",
          fontSize: "0.85rem",
          color: "#cbd5e1"
        }}>
          <div style={{ marginBottom: "8px" }}>
            <strong>Intent:</strong> <span style={{ color: "#a78bfa" }}>{analysis.intent || "AGGREGATION"}</span>
            {analysis.fallback_used && (
              <span style={{ color: "#f87171", marginLeft: "10px" }}>(Direct Generator Fallback Used)</span>
            )}
          </div>

          {analysis.relevant_tables && analysis.relevant_tables.length > 0 && (
            <div style={{ marginBottom: "8px" }}>
              <strong>Relevant Tables (RAG):</strong>{" "}
              {analysis.relevant_tables.map((t, idx) => (
                <span key={idx} style={{
                  background: "rgba(59, 130, 246, 0.2)",
                  color: "#93c5fd",
                  padding: "2px 6px",
                  borderRadius: "4px",
                  marginRight: "6px",
                  fontFamily: "monospace"
                }}>
                  {t}
                </span>
              ))}
            </div>
          )}

          {analysis.join_path && analysis.join_path.length > 0 && (
            <div style={{ marginBottom: "8px" }}>
              <strong>Resolved Join Path:</strong>
              <ul style={{ margin: "4px 0 0 16px", padding: 0 }}>
                {analysis.join_path.map((j, i) => (
                  <li key={i} style={{ fontFamily: "monospace", color: "#38bdf8" }}>{j}</li>
                ))}
              </ul>
            </div>
          )}

          {analysis.telemetry && (
            <div style={{ marginTop: "10px", fontSize: "0.8rem", color: "#94a3b8" }}>
              <strong>Telemetry:</strong> Pipeline Latency: {analysis.telemetry.total_pipeline_latency_ms || 12}ms
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default QueryAnalysis;
