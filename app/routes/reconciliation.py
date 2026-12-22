"""Authenticated, owner-scoped routes for deterministic reconciliation, exports, reports, and grounded Q&A."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app.services.auth_service import get_current_user
from app.services.reconciliation_engine import DEFAULT_RULE_VERSION
from app.services.reconciliation_service import (
    KPI_DEFINITIONS,
    apply_review_decision,
    create_reconciliation_run,
    export_run_xlsx,
    get_reconciliation_report,
    get_run_detail,
    list_reconciliation_reports,
    list_runs,
    save_reconciliation_report,
)

router = APIRouter(prefix="/reconciliation", tags=["reconciliation"])


class RunCreateRequest(BaseModel):
    name: str = "Reconciliation Run"
    claims_version_id: str
    remittances_version_id: str
    currency: str = "USD"
    rule_version: str = DEFAULT_RULE_VERSION


class ReviewDecisionRequest(BaseModel):
    action: str  # confirm | reject | split
    target_source_line_id: str
    reviewer: str
    reason: str
    allocations: Optional[list[dict]] = None


class ReportCreateRequest(BaseModel):
    run_id: str
    name: str
    notes: str = ""


class RunAskRequest(BaseModel):
    question: str


@router.get("/kpi-definitions")
def get_kpi_definitions(user: dict = Depends(get_current_user)):
    return {"kpis": KPI_DEFINITIONS}


@router.get("/runs")
def get_my_runs(user: dict = Depends(get_current_user)):
    return list_runs(user["id"])


@router.post("/runs", status_code=201)
def create_my_run(body: RunCreateRequest, user: dict = Depends(get_current_user)):
    try:
        return create_reconciliation_run(
            owner_id=user["id"],
            name=body.name,
            claims_version_id=body.claims_version_id,
            remittances_version_id=body.remittances_version_id,
            currency=body.currency,
            rule_version=body.rule_version,
        )
    except LookupError as err:
        raise HTTPException(404, str(err))
    except ValueError as err:
        raise HTTPException(422, str(err))


@router.get("/runs/{run_id}")
def get_my_run(run_id: str, user: dict = Depends(get_current_user)):
    run = get_run_detail(user["id"], run_id)
    if not run:
        raise HTTPException(404, "Reconciliation run not found.")
    return run


@router.post("/runs/{run_id}/decisions", status_code=201)
def submit_decision(run_id: str, body: ReviewDecisionRequest, user: dict = Depends(get_current_user)):
    try:
        updated = apply_review_decision(
            owner_id=user["id"],
            run_id=run_id,
            action=body.action,
            target_source_line_id=body.target_source_line_id,
            reviewer=body.reviewer,
            reason=body.reason,
            allocations=body.allocations,
        )
    except LookupError as err:
        raise HTTPException(404, str(err))
    except ValueError as err:
        raise HTTPException(422, str(err))
    if not updated:
        raise HTTPException(404, "Reconciliation run not found.")
    return updated


@router.get("/runs/{run_id}/export")
def export_my_run(run_id: str, user: dict = Depends(get_current_user)):
    data = export_run_xlsx(user["id"], run_id)
    if data is None:
        raise HTTPException(404, "Reconciliation run not found.")
    safe_id = run_id[:8]
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="reconciliation_{safe_id}.xlsx"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/reports")
def get_my_reports(user: dict = Depends(get_current_user)):
    return list_reconciliation_reports(user["id"])


@router.post("/reports", status_code=201)
def create_my_report(body: ReportCreateRequest, user: dict = Depends(get_current_user)):
    rep = save_reconciliation_report(user["id"], body.run_id, body.name, body.notes)
    if not rep:
        raise HTTPException(404, "Reconciliation run not found.")
    return rep


@router.get("/reports/{report_id}")
def get_my_report(report_id: str, user: dict = Depends(get_current_user)):
    rep = get_reconciliation_report(user["id"], report_id)
    if not rep:
        raise HTTPException(404, "Report not found.")
    return rep


@router.post("/runs/{run_id}/ask")
def ask_my_run(run_id: str, body: RunAskRequest, user: dict = Depends(get_current_user)):
    from app.services.run_qa_service import answer_run_question

    result = answer_run_question(owner_id=user["id"], run_id=run_id, question=body.question)
    if result is None:
        raise HTTPException(404, "Reconciliation run not found.")
    return result
