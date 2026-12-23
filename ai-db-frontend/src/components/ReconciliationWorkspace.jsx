import { useState, useEffect, useCallback } from "react";
import { API_BASE_URL } from "../config";
import { authFetch } from "../utils/api";
import "./ReconciliationWorkspace.css";

const DEFAULT_REQUIRED = {
  claims: ["claim_id", "payer", "expected_amount"],
  remittances: ["source_line_id", "payer", "signed_amount"],
};

const DEFAULT_OPTIONAL = {
  claims: ["billed_amount", "service_date", "currency", "status"],
  remittances: [
    "claim_id",
    "payment_ref",
    "check_header_total",
    "event_type",
    "original_payment_ref",
    "payment_date",
    "reason_code",
    "currency",
  ],
};

function fmtCents(cents, currency = "USD") {
  if (cents === null || cents === undefined) return "—";
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  return `${sign}${currency} ${(abs / 100).toFixed(2)}`;
}

export default function ReconciliationWorkspace({ token, onLogout, onTokenRefresh }) {
  const [subtab, setSubtab] = useState("import");
  const [statusMsg, setStatusMsg] = useState("");
  const [errorMsg, setErrorMsg] = useState("");

  // Shared datasets + expanded version catalog for dropdown pickers
  const [datasets, setDatasets] = useState([]);
  const [versionOptions, setVersionOptions] = useState([]);
  const [selectedDataset, setSelectedDataset] = useState(null);

  // Import state
  const [file, setFile] = useState(null);
  const [datasetName, setDatasetName] = useState("");
  const [role, setRole] = useState("claims");
  const [sheetName, setSheetName] = useState("");
  const [headerRow, setHeaderRow] = useState(1);
  const [currency, setCurrency] = useState("USD");
  const [preview, setPreview] = useState(null);
  const [columnMapping, setColumnMapping] = useState({});
  const [fieldSpecs, setFieldSpecs] = useState({ required: DEFAULT_REQUIRED, optional: DEFAULT_OPTIONAL });

  // Clean / profile state
  const [profile, setProfile] = useState(null);
  const [cleanVersionId, setCleanVersionId] = useState("");
  const [dateFormat, setDateFormat] = useState("YYYY-MM-DD");
  const [cleanPreview, setCleanPreview] = useState(null);
  const [recipeName, setRecipeName] = useState("");
  const [recipes, setRecipes] = useState([]);

  // Reconciliation state
  const [claimsVersionId, setClaimsVersionId] = useState("");
  const [remitVersionId, setRemitVersionId] = useState("");
  const [runName, setRunName] = useState("Claims-to-Remittance Run");
  const [runs, setRuns] = useState([]);
  const [activeRun, setActiveRun] = useState(null);

  // Review decision state
  const [decLineId, setDecLineId] = useState("");
  const [decAction, setDecAction] = useState("confirm");
  const [decClaimId, setDecClaimId] = useState("");
  const [decPayer, setDecPayer] = useState("");
  const [decAmountDollars, setDecAmountDollars] = useState("");
  const [decReviewer, setDecReviewer] = useState("demo_reviewer");
  const [decReason, setDecReason] = useState("");

  // Grounded chat state
  const [chatQuestion, setChatQuestion] = useState("");
  const [chatAnswer, setChatAnswer] = useState(null);

  // Reports & KPI definitions state
  const [reports, setReports] = useState([]);
  const [reportName, setReportName] = useState("");
  const [kpiDefs, setKpiDefs] = useState([]);

  const api = useCallback(
    (path, options = {}) => authFetch(`${API_BASE_URL}${path}`, options, token, onLogout, onTokenRefresh),
    [token, onLogout, onTokenRefresh]
  );

  const loadDatasets = useCallback(async () => {
    try {
      const res = await api("/datasets");
      if (!res.ok) return;
      const list = await res.json();
      setDatasets(list);
      const details = await Promise.all(
        list.map(async (ds) => {
          const dRes = await api(`/datasets/${ds.id}`);
          return dRes.ok ? await dRes.json() : null;
        })
      );
      const opts = [];
      for (const d of details.filter(Boolean)) {
        for (const v of d.versions || []) {
          opts.push({
            id: v.id,
            datasetId: d.id,
            name: d.name,
            role: d.role,
            versionNumber: v.version_number,
            operation: v.operation,
            rowCount: v.row_count,
            label: `${d.name} (${d.role}) — v${v.version_number} [${v.operation}, ${v.row_count} rows]`,
          });
        }
      }
      setVersionOptions(opts);
    } catch {
      /* ignore transient fetch errors */
    }
  }, [api]);

  const loadFieldSpecs = useCallback(async () => {
    try {
      const res = await api("/datasets/field-specs");
      if (res.ok) setFieldSpecs(await res.json());
    } catch {
      /* keep defaults */
    }
  }, [api]);

  const loadRunsAndReports = useCallback(async () => {
    try {
      const [runsRes, repsRes, recRes, kpiRes] = await Promise.all([
        api("/reconciliation/runs"),
        api("/reconciliation/reports"),
        api("/datasets/recipes"),
        api("/reconciliation/kpi-definitions"),
      ]);
      if (runsRes.ok) setRuns(await runsRes.json());
      if (repsRes.ok) setReports(await repsRes.json());
      if (recRes.ok) setRecipes(await recRes.json());
      if (kpiRes.ok) {
        const kBody = await kpiRes.json();
        setKpiDefs(kBody.kpis || []);
      }
    } catch {
      /* ignore transient fetch errors */
    }
  }, [api]);

  useEffect(() => {
    loadDatasets();
    loadFieldSpecs();
    loadRunsAndReports();
  }, [loadDatasets, loadFieldSpecs, loadRunsAndReports]);

  const autoMapColumns = (columns, targetRole) => {
    const req = fieldSpecs.required[targetRole] || [];
    const opt = fieldSpecs.optional[targetRole] || [];
    const lowerMap = Object.fromEntries(columns.map((c) => [c.trim().toLowerCase(), c]));
    const next = {};
    for (const f of [...req, ...opt]) {
      if (lowerMap[f]) next[f] = lowerMap[f];
    }
    setColumnMapping(next);
  };

  const handlePreview = async (overrideSheet) => {
    if (!file) {
      setErrorMsg("Choose a .csv or .xlsx file first.");
      return;
    }
    setErrorMsg("");
    setStatusMsg("");
    const fd = new FormData();
    fd.append("file", file);
    const requestedSheet = overrideSheet !== undefined ? overrideSheet : sheetName;
    if (requestedSheet) fd.append("sheet_name", requestedSheet);
    fd.append("header_row", String(headerRow || 1));

    const res = await api("/datasets/preview", { method: "POST", body: fd });
    const body = await res.json();
    if (!res.ok) {
      setPreview(null);
      setErrorMsg(body.detail || "Preview failed.");
      return;
    }
    setPreview(body);
    if (body.selected_sheet) setSheetName(body.selected_sheet);
    autoMapColumns(body.columns || [], role);
    if ((body.warnings || []).some((w) => w.code === "HEADER_ROW_NOT_FOUND")) {
      setStatusMsg(`Switch Worksheet or lower Header Row to load columns.`);
    } else {
      setStatusMsg(`Preview loaded (${body.total_rows} data rows). Not saved yet.`);
    }
  };

  const handleSaveImport = async () => {
    if (!file || !preview) {
      setErrorMsg("Preview the file before saving.");
      return;
    }
    setErrorMsg("");
    setStatusMsg("");
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", datasetName.trim() || file.name.replace(/\.(csv|xlsx)$/i, ""));
    fd.append("role", role);
    if (sheetName) fd.append("sheet_name", sheetName);
    fd.append("header_row", String(headerRow || 1));
    fd.append("currency", currency);
    const cleanedMapping = Object.fromEntries(
      Object.entries(columnMapping).filter(([, src]) => src && src.trim())
    );
    fd.append("column_mapping", JSON.stringify(cleanedMapping));

    const res = await api("/datasets/import", { method: "POST", body: fd });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Import failed.");
      return;
    }
    setStatusMsg(`Saved dataset "${body.dataset.name}" as immutable v${body.version.version_number}.`);
    setPreview(null);
    await loadDatasets();
  };

  const openDataset = async (dsId) => {
    setErrorMsg("");
    const res = await api(`/datasets/${dsId}`);
    if (!res.ok) {
      setErrorMsg("Could not load dataset details.");
      return;
    }
    const detail = await res.json();
    setSelectedDataset(detail);
    if (detail.versions?.length) {
      const latest = detail.versions[detail.versions.length - 1];
      setCleanVersionId(latest.id);
    }
  };

  const handleDownloadOriginal = async (dsId, versionId, filename) => {
    const res = await api(`/datasets/${dsId}/versions/${versionId}/download`);
    if (!res.ok) {
      setErrorMsg("Download failed.");
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleProfile = async () => {
    if (!cleanVersionId) return;
    setErrorMsg("");
    const res = await api(`/datasets/versions/${cleanVersionId}/profile`);
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Profile failed.");
      return;
    }
    setProfile(body);
  };

  const buildStandardOperations = () => [
    { op: "trim_text" },
    { op: "normalize_amounts", fields: selectedDataset?.role === "claims" ? ["expected_amount", "billed_amount"] : ["signed_amount", "check_header_total"] },
    { op: "parse_dates", fields: selectedDataset?.role === "claims" ? ["service_date"] : ["payment_date"], format: dateFormat },
  ];

  const handleCleanPreviewOrApply = async (applyChanges) => {
    if (!cleanVersionId) return;
    setErrorMsg("");
    setStatusMsg("");
    const res = await api(`/datasets/versions/${cleanVersionId}/clean`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        operations: buildStandardOperations(),
        apply: applyChanges,
      }),
    });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Cleaning failed.");
      return;
    }
    setCleanPreview(body);
    if (applyChanges && body.new_version) {
      setStatusMsg(`Created derived version v${body.new_version.version_number} (${body.changed_rows} changed, ${body.failed_rows} rejected).`);
      if (selectedDataset) await openDataset(selectedDataset.id);
      await loadDatasets();
    } else {
      setStatusMsg(`Dry-run preview: ${body.changed_rows} rows would change, ${body.failed_rows} failures.`);
    }
  };

  const handleSaveRecipe = async () => {
    if (!recipeName.trim()) {
      setErrorMsg("Enter a recipe name first.");
      return;
    }
    const targetRole =
      selectedDataset?.role ||
      versionOptions.find((v) => v.id === cleanVersionId)?.role ||
      "claims";
    const res = await api("/datasets/recipes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: recipeName.trim(),
        role: targetRole,
        operations: buildStandardOperations(),
      }),
    });
    if (res.ok) {
      setRecipeName("");
      setStatusMsg("Cleaning recipe saved.");
      await loadRunsAndReports();
    }
  };

  const handleRerunRecipe = async (recipeId) => {
    if (!cleanVersionId) {
      setErrorMsg("Select a dataset version to rerun this recipe on.");
      return;
    }
    setErrorMsg("");
    setStatusMsg("");
    const res = await api(`/datasets/recipes/${recipeId}/rerun`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input_version_id: cleanVersionId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Recipe rerun failed.");
      return;
    }
    setStatusMsg(`Recipe rerun ${body.status}: created version ${body.output_version_id?.slice(0, 8) || "none"}.`);
    await loadDatasets();
    if (selectedDataset) await openDataset(selectedDataset.id);
  };

  const handleSubmitDecision = async () => {
    if (!activeRun || !decLineId.trim() || !decReviewer.trim() || !decReason.trim()) {
      setErrorMsg("Enter source line ID, reviewer, and reason.");
      return;
    }
    setErrorMsg("");
    setStatusMsg("");
    const payload = {
      action: decAction,
      target_source_line_id: decLineId.trim(),
      reviewer: decReviewer.trim(),
      reason: decReason.trim(),
    };
    if (decAction === "confirm") {
      const cents = Math.round(Number(decAmountDollars) * 100);
      if (!decClaimId.trim() || !Number.isFinite(cents)) {
        setErrorMsg("Confirm requires claim ID and numeric dollar amount.");
        return;
      }
      payload.allocations = [
        { claim_id: decClaimId.trim(), payer: decPayer.trim(), amount_cents: cents },
      ];
    }
    const res = await api(`/reconciliation/runs/${activeRun.id}/decisions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Review decision failed.");
      return;
    }
    setActiveRun(body);
    setDecReason("");
    setStatusMsg(`Applied ${decAction} decision on ${decLineId.trim()}; opened new reviewed run.`);
    await loadRunsAndReports();
  };

  const handleRunReconciliation = async () => {
    if (!claimsVersionId || !remitVersionId) {
      setErrorMsg("Select both a claims version and a remittance version.");
      return;
    }
    setErrorMsg("");
    setStatusMsg("");
    const res = await api("/reconciliation/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: runName.trim() || "Reconciliation Run",
        claims_version_id: claimsVersionId,
        remittances_version_id: remitVersionId,
        currency,
      }),
    });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Reconciliation failed.");
      return;
    }
    setActiveRun(body);
    setStatusMsg(`Run completed: balanced=${body.balanced}, fully_resolved=${body.fully_resolved}`);
    await loadRunsAndReports();
  };

  const openRun = async (runId) => {
    const res = await api(`/reconciliation/runs/${runId}`);
    if (res.ok) setActiveRun(await res.json());
  };

  const handleExportWorkbook = async (runId) => {
    const res = await api(`/reconciliation/runs/${runId}/export`);
    if (!res.ok) {
      setErrorMsg("Export failed.");
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `reconciliation_${runId.slice(0, 8)}.xlsx`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleAskRun = async () => {
    if (!activeRun || !chatQuestion.trim()) return;
    setErrorMsg("");
    const res = await api(`/reconciliation/runs/${activeRun.id}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: chatQuestion.trim() }),
    });
    const body = await res.json();
    if (!res.ok) {
      setErrorMsg(body.detail || "Question failed.");
      return;
    }
    setChatAnswer(body);
  };

  const handleSaveReport = async () => {
    if (!activeRun) return;
    const res = await api("/reconciliation/reports", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: activeRun.id,
        name: reportName.trim() || `${activeRun.name} Report`,
      }),
    });
    if (res.ok) {
      setReportName("");
      setStatusMsg("Saved run-linked report.");
      await loadRunsAndReports();
    }
  };

  const requiredCols = fieldSpecs.required[role] || [];
  const optionalCols = fieldSpecs.optional[role] || [];

  return (
    <div className="recon-workspace">
      <div className="recon-header">
        <div>
          <h2 style={{ margin: 0 }}>Claims-to-Remittance Reconciliation</h2>
          <small style={{ opacity: 0.75 }}>Synthetic data only • Originals stay immutable</small>
        </div>
        <div className="recon-subtabs">
          {[
            ["import", "1. Import"],
            ["clean", "2. Profile & Clean"],
            ["reconcile", "3. Reconcile"],
            ["ask", "4. Ask Run & Reports"],
          ].map(([id, label]) => (
            <button
              key={id}
              className={`recon-subtab ${subtab === id ? "active" : ""}`}
              onClick={() => setSubtab(id)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {errorMsg && <div className="recon-banner error">{errorMsg}</div>}
      {statusMsg && <div className="recon-banner ok">{statusMsg}</div>}

      {subtab === "import" && (
        <>
          <div className="recon-card">
            <h3 style={{ margin: 0 }}>Preview & Import Dataset (.csv or .xlsx)</h3>
            <div className="recon-row">
              <div className="recon-field">
                <label>File</label>
                <input
                  type="file"
                  accept=".csv,.xlsx"
                  onChange={(e) => {
                    setFile(e.target.files?.[0] || null);
                    setSheetName("");
                    setPreview(null);
                    setErrorMsg("");
                    setStatusMsg("");
                  }}
                />
              </div>
              <div className="recon-field">
                <label>Role</label>
                <select
                  value={role}
                  onChange={(e) => {
                    setRole(e.target.value);
                    if (preview) autoMapColumns(preview.columns || [], e.target.value);
                  }}
                >
                  <option value="claims">claims</option>
                  <option value="remittances">remittances</option>
                </select>
              </div>
              <div className="recon-field">
                <label>Header Row (1-based)</label>
                <input
                  type="number"
                  min={1}
                  value={headerRow}
                  onChange={(e) => setHeaderRow(Number(e.target.value) || 1)}
                />
              </div>
              {preview?.sheets?.length > 0 && (
                <div className="recon-field">
                  <label>Worksheet</label>
                  <select
                    value={sheetName}
                    onChange={(e) => {
                      setSheetName(e.target.value);
                      handlePreview(e.target.value);
                    }}
                  >
                    {preview.sheets.map((s) => (
                      <option key={s} value={s}>{s}</option>
                    ))}
                  </select>
                </div>
              )}
              <button className="recon-btn secondary" onClick={() => handlePreview()}>
                Preview (No Save)
              </button>
            </div>

            {preview && (
              <>
                {preview.warnings?.length > 0 && (
                  <div className="recon-banner warn">
                    <strong>Warnings:</strong>
                    <ul style={{ margin: "6px 0 0 18px" }}>
                      {preview.warnings.map((w, i) => (
                        <li key={i}>[{w.code}] {w.message}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <div className="recon-row">
                  <div className="recon-field" style={{ minWidth: 220 }}>
                    <label>Dataset Name</label>
                    <input
                      value={datasetName}
                      placeholder={file?.name || "Synthetic dataset"}
                      onChange={(e) => setDatasetName(e.target.value)}
                    />
                  </div>
                  <div className="recon-field">
                    <label>Currency</label>
                    <input value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} />
                  </div>
                  <button className="recon-btn" onClick={handleSaveImport}>
                    Save Immutable v1
                  </button>
                </div>

                <div>
                  <strong>Map Columns to {role} fields</strong>
                  <div className="recon-row" style={{ marginTop: 8 }}>
                    {[...requiredCols, ...optionalCols].map((target) => (
                      <div key={target} className="recon-field">
                        <label>{target}{requiredCols.includes(target) ? " *" : ""}</label>
                        <select
                          value={columnMapping[target] || ""}
                          onChange={(e) =>
                            setColumnMapping((prev) => ({ ...prev, [target]: e.target.value }))
                          }
                        >
                          <option value="">— unmapped —</option>
                          {preview.columns.map((c) => (
                            <option key={c} value={c}>{c}</option>
                          ))}
                        </select>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="recon-table-wrap">
                  <table className="recon-table">
                    <thead>
                      <tr>
                        <th>Row #</th>
                        {preview.columns.map((c) => <th key={c}>{c}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {preview.rows.map((r, i) => (
                        <tr key={i}>
                          <td>{preview.source_row_numbers?.[i] ?? i + 1}</td>
                          {r.map((cell, ci) => <td key={ci}>{cell}</td>)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>

          <div className="recon-card">
            <h3 style={{ margin: 0 }}>My Saved Datasets</h3>
            <div className="recon-table-wrap">
              <table className="recon-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Role</th>
                    <th>File</th>
                    <th>Versions</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {datasets.length === 0 && (
                    <tr><td colSpan={5}>No datasets saved yet.</td></tr>
                  )}
                  {datasets.map((ds) => (
                    <tr key={ds.id}>
                      <td>{ds.name}</td>
                      <td>{ds.role}</td>
                      <td>{ds.original_filename}</td>
                      <td>{ds.version_count} (latest v{ds.latest_version_number})</td>
                      <td>
                        <button className="recon-btn secondary" onClick={() => openDataset(ds.id)}>
                          Inspect Versions
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {selectedDataset && (
              <div>
                <strong>{selectedDataset.name} — Version History</strong>
                <div className="recon-table-wrap" style={{ marginTop: 6 }}>
                  <table className="recon-table">
                    <thead>
                      <tr>
                        <th>Version</th>
                        <th>Operation</th>
                        <th>Rows</th>
                        <th>Columns</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedDataset.versions.map((v) => (
                        <tr key={v.id}>
                          <td>v{v.version_number}</td>
                          <td>{v.operation}</td>
                          <td>{v.row_count}</td>
                          <td>{v.columns.join(", ")}</td>
                          <td style={{ display: "flex", gap: 6 }}>
                            {v.operation === "import" && (
                              <button
                                className="recon-btn secondary"
                                onClick={() => handleDownloadOriginal(selectedDataset.id, v.id, selectedDataset.original_filename)}
                              >
                                Download Original
                              </button>
                            )}
                            <button
                              className="recon-btn secondary"
                              onClick={() => {
                                setCleanVersionId(v.id);
                                setSubtab("clean");
                              }}
                            >
                              Select for Clean
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </>
      )}

      {subtab === "clean" && (
        <div className="recon-card">
          <h3 style={{ margin: 0 }}>Profile & Clean (Creates Derived Version)</h3>
          <div className="recon-row">
            <div className="recon-field" style={{ minWidth: 300 }}>
              <label>Dataset Version</label>
              <select value={cleanVersionId} onChange={(e) => setCleanVersionId(e.target.value)}>
                <option value="">— Select dataset version —</option>
                {versionOptions.map((v) => (
                  <option key={v.id} value={v.id}>{v.label}</option>
                ))}
              </select>
            </div>
            <div className="recon-field">
              <label>Date Format</label>
              <select value={dateFormat} onChange={(e) => setDateFormat(e.target.value)}>
                <option value="YYYY-MM-DD">YYYY-MM-DD</option>
                <option value="MM/DD/YYYY">MM/DD/YYYY</option>
                <option value="DD/MM/YYYY">DD/MM/YYYY</option>
              </select>
            </div>
            <button className="recon-btn secondary" onClick={handleProfile}>Profile</button>
            <button className="recon-btn secondary" onClick={() => handleCleanPreviewOrApply(false)}>Preview Cleaning</button>
            <button className="recon-btn" onClick={() => handleCleanPreviewOrApply(true)}>Apply → New Version</button>
          </div>
          {profile && (
            <div className="recon-kpi-grid">
              <div className="recon-kpi"><div className="recon-kpi-label">Rows</div><div className="recon-kpi-value">{profile.row_count}</div></div>
              <div className="recon-kpi"><div className="recon-kpi-label">Duplicate Candidates</div><div className="recon-kpi-value">{profile.duplicate_candidates}</div></div>
              <div className="recon-kpi"><div className="recon-kpi-label">Invalid Dates</div><div className="recon-kpi-value">{profile.invalid_dates}</div></div>
              <div className="recon-kpi"><div className="recon-kpi-label">Invalid Amounts</div><div className="recon-kpi-value">{profile.invalid_amounts}</div></div>
            </div>
          )}
          {cleanPreview && (
            <div>
              <strong>Changes: {cleanPreview.changed_rows} | Failures: {cleanPreview.failed_rows}</strong>
              {cleanPreview.failures?.length > 0 && (
                <div className="recon-banner warn" style={{ marginTop: 6 }}>
                  {cleanPreview.failures.slice(0, 5).map((f, i) => (
                    <div key={i}>{f.row_ref}: {f.field} — {f.reason}</div>
                  ))}
                </div>
              )}
            </div>
          )}
          <div className="recon-row">
            <div className="recon-field">
              <label>Save as Recipe</label>
              <input value={recipeName} placeholder="e.g. Standard Claims Cleanup" onChange={(e) => setRecipeName(e.target.value)} />
            </div>
            <button className="recon-btn secondary" onClick={handleSaveRecipe}>Save Recipe</button>
          </div>
          {recipes.length > 0 && (
            <div className="recon-table-wrap">
              <table className="recon-table">
                <thead><tr><th>Recipe</th><th>Role</th><th>Action</th></tr></thead>
                <tbody>
                  {recipes.map((rec) => (
                    <tr key={rec.id}>
                      <td>{rec.name}</td>
                      <td>{rec.role}</td>
                      <td>
                        <button className="recon-btn secondary" disabled={!cleanVersionId} onClick={() => handleRerunRecipe(rec.id)}>
                          Rerun on Selected Version
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {subtab === "reconcile" && (
        <>
          <div className="recon-card">
            <h3 style={{ margin: 0 }}>Run Deterministic Reconciliation</h3>
            <div className="recon-row">
              <div className="recon-field" style={{ minWidth: 200 }}>
                <label>Run Name</label>
                <input value={runName} onChange={(e) => setRunName(e.target.value)} />
              </div>
              <div className="recon-field" style={{ minWidth: 280 }}>
                <label>Claims Version</label>
                <select value={claimsVersionId} onChange={(e) => setClaimsVersionId(e.target.value)}>
                  <option value="">— Select claims version —</option>
                  {versionOptions.filter((v) => v.role === "claims").map((v) => (
                    <option key={v.id} value={v.id}>{v.label}</option>
                  ))}
                </select>
              </div>
              <div className="recon-field" style={{ minWidth: 280 }}>
                <label>Remittances Version</label>
                <select value={remitVersionId} onChange={(e) => setRemitVersionId(e.target.value)}>
                  <option value="">— Select remittances version —</option>
                  {versionOptions.filter((v) => v.role === "remittances").map((v) => (
                    <option key={v.id} value={v.id}>{v.label}</option>
                  ))}
                </select>
              </div>
              <div className="recon-field" style={{ minWidth: 90 }}>
                <label>Currency</label>
                <input value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} />
              </div>
              <button className="recon-btn" onClick={handleRunReconciliation}>Run Reconciliation</button>
            </div>

            {runs.length > 0 && (
              <div className="recon-table-wrap">
                <table className="recon-table">
                  <thead>
                    <tr><th>Run</th><th>Rule</th><th>Balanced</th><th>Resolved</th><th>Actions</th></tr>
                  </thead>
                  <tbody>
                    {runs.map((r) => (
                      <tr key={r.id}>
                        <td>{r.name}</td>
                        <td>{r.rule_version}</td>
                        <td>{r.balanced ? "Yes" : "No"}</td>
                        <td>{r.fully_resolved ? "Yes" : "No"}</td>
                        <td style={{ display: "flex", gap: 6 }}>
                          <button className="recon-btn secondary" onClick={() => openRun(r.id)}>Open</button>
                          <button className="recon-btn secondary" onClick={() => handleExportWorkbook(r.id)}>Export .xlsx</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {activeRun && (
            <div className="recon-card">
              <h3 style={{ margin: 0 }}>{activeRun.name} — Cash Controls & Claim Bridge</h3>
              <div className="recon-kpi-grid">
                <div className="recon-kpi"><div className="recon-kpi-label">Accepted Signed Cash</div><div className="recon-kpi-value">{fmtCents(activeRun.cash_controls?.accepted_signed_cash_cents, activeRun.currency)}</div></div>
                <div className="recon-kpi"><div className="recon-kpi-label">Allocated Signed Cash</div><div className="recon-kpi-value">{fmtCents(activeRun.cash_controls?.allocated_signed_cash_cents, activeRun.currency)}</div></div>
                <div className="recon-kpi"><div className="recon-kpi-label">Unallocated Signed Cash</div><div className="recon-kpi-value">{fmtCents(activeRun.cash_controls?.unallocated_signed_cash_cents, activeRun.currency)}</div></div>
                <div className="recon-kpi">
                  <div className="recon-kpi-label">Total Remaining (All Claims)</div>
                  <div className="recon-kpi-value">{fmtCents(activeRun.cash_controls?.total_remaining_cents, activeRun.currency)}</div>
                </div>
                <div className="recon-kpi">
                  <div className="recon-kpi-label">Cash Balanced / Review Queue</div>
                  <div className="recon-kpi-value">{activeRun.balanced ? "Balanced" : "Out"} / {activeRun.fully_resolved ? "Resolved" : "Open"}</div>
                  <div style={{ fontSize: "0.72rem", opacity: 0.72, marginTop: 4 }}>
                    Cash balances &amp; review queue clear — does not mean all claims are paid.
                  </div>
                </div>
              </div>

              <strong>Per-Claim Bridge</strong>
              <div className="recon-table-wrap">
                <table className="recon-table">
                  <thead>
                    <tr>
                      <th>Claim ID</th>
                      <th>Payer</th>
                      <th>Expected</th>
                      <th>Payments (+)</th>
                      <th>Reversals (−)</th>
                      <th>Net Paid</th>
                      <th>Remaining</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(activeRun.claim_bridge || []).map((c) => (
                      <tr key={`${c.payer}-${c.claim_id}`}>
                        <td>{c.claim_id}</td>
                        <td>{c.payer}</td>
                        <td>{fmtCents(c.expected_cents, activeRun.currency)}</td>
                        <td>{fmtCents(c.positive_allocated_cents, activeRun.currency)}</td>
                        <td>{fmtCents(c.reversal_cents, activeRun.currency)}</td>
                        <td>{fmtCents(c.net_paid_cents, activeRun.currency)}</td>
                        <td>{fmtCents(c.remaining_cents, activeRun.currency)}</td>
                        <td>{c.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <strong>Exception Queue ({(activeRun.exceptions || []).length})</strong>
              <div className="recon-table-wrap">
                <table className="recon-table">
                  <thead>
                    <tr><th>Reason Code</th><th>Source Line</th><th>Claim ID</th><th>Amount</th><th>Message</th><th>Source Refs</th></tr>
                  </thead>
                  <tbody>
                    {(activeRun.exceptions || []).map((ex) => (
                      <tr key={ex.id}>
                        <td>{ex.reason_code}</td>
                        <td>{ex.source_line_id || "—"}</td>
                        <td>{ex.claim_id || "—"}</td>
                        <td>{fmtCents(ex.amount_cents, activeRun.currency)}</td>
                        <td>{ex.message}</td>
                        <td>{(ex.source_row_refs || []).join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <strong>Submit Audited Review Decision (creates new reviewed run)</strong>
              <div className="recon-row">
                <div className="recon-field" style={{ minWidth: 120 }}>
                  <label>Source Line ID</label>
                  <input value={decLineId} placeholder="e.g. L4" onChange={(e) => setDecLineId(e.target.value)} />
                </div>
                <div className="recon-field" style={{ minWidth: 120 }}>
                  <label>Action</label>
                  <select value={decAction} onChange={(e) => setDecAction(e.target.value)}>
                    <option value="confirm">confirm</option>
                    <option value="reject">reject</option>
                  </select>
                </div>
                {decAction === "confirm" && (
                  <>
                    <div className="recon-field" style={{ minWidth: 120 }}>
                      <label>Claim ID</label>
                      <input value={decClaimId} placeholder="00123" onChange={(e) => setDecClaimId(e.target.value)} />
                    </div>
                    <div className="recon-field" style={{ minWidth: 140 }}>
                      <label>Payer</label>
                      <input value={decPayer} placeholder="Acme Health" onChange={(e) => setDecPayer(e.target.value)} />
                    </div>
                    <div className="recon-field" style={{ minWidth: 110 }}>
                      <label>Amount ($)</label>
                      <input value={decAmountDollars} placeholder="15.00" onChange={(e) => setDecAmountDollars(e.target.value)} />
                    </div>
                  </>
                )}
                <div className="recon-field" style={{ minWidth: 130 }}>
                  <label>Reviewer</label>
                  <input value={decReviewer} onChange={(e) => setDecReviewer(e.target.value)} />
                </div>
                <div className="recon-field" style={{ minWidth: 200, flex: 1 }}>
                  <label>Reason</label>
                  <input value={decReason} placeholder="Audit justification" onChange={(e) => setDecReason(e.target.value)} />
                </div>
                <button className="recon-btn" onClick={handleSubmitDecision}>Apply Decision</button>
              </div>
            </div>
          )}
        </>
      )}

      {subtab === "ask" && (
        <div className="recon-card">
          <h3 style={{ margin: 0 }}>Ask Active Reconciliation Run (Read-Only, Source-Grounded)</h3>
          <div className="recon-row">
            <div className="recon-field" style={{ flex: 1, minWidth: 280 }}>
              <label>Question about {activeRun ? activeRun.name : "(open a run first)"}</label>
              <input
                value={chatQuestion}
                placeholder="e.g. What is the remaining balance for claim 00123? Or show unmatched payments."
                onChange={(e) => setChatQuestion(e.target.value)}
              />
            </div>
            <button className="recon-btn" disabled={!activeRun} onClick={handleAskRun}>Ask Run</button>
          </div>
          {chatAnswer && (
            <div className="recon-banner ok">
              <div><strong>Answer:</strong> {chatAnswer.answer}</div>
              {chatAnswer.source_row_refs?.length > 0 && (
                <div><small><strong>Source refs:</strong> {chatAnswer.source_row_refs.join(", ")}</small></div>
              )}
              <div><small><strong>Mode:</strong> {chatAnswer.mode} • <strong>Run:</strong> {chatAnswer.run_id}</small></div>
            </div>
          )}
          <div className="recon-row">
            <div className="recon-field">
              <label>Save Report for Active Run</label>
              <input value={reportName} placeholder="e.g. Weekly Recon Snapshot" onChange={(e) => setReportName(e.target.value)} />
            </div>
            <button className="recon-btn secondary" disabled={!activeRun} onClick={handleSaveReport}>Save Report</button>
          </div>
          {reports.length > 0 && (
            <div className="recon-table-wrap">
              <table className="recon-table">
                <thead><tr><th>Report</th><th>Run ID</th><th>Collection %</th><th>Created</th></tr></thead>
                <tbody>
                  {reports.map((r) => (
                    <tr key={r.id}>
                      <td>{r.name}</td>
                      <td>{r.run_id}</td>
                      <td>{r.kpis?.collection_rate_pct ?? "—"}</td>
                      <td>{r.created_at}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {kpiDefs.length > 0 && (
            <div>
              <strong>KPI Formula Definitions</strong>
              <div className="recon-table-wrap" style={{ marginTop: 6 }}>
                <table className="recon-table">
                  <thead><tr><th>KPI</th><th>Formula</th><th>Denominator</th><th>Notes</th></tr></thead>
                  <tbody>
                    {kpiDefs.map((k) => (
                      <tr key={k.key}>
                        <td><code>{k.key}</code></td>
                        <td><code>{k.formula}</code></td>
                        <td>{k.denominator}</td>
                        <td>{k.notes}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
