import csv
import io
import json
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from app.services.auth_service import get_current_user
from app.services.cleaning_service import (
    apply_cleaning_operations,
    list_recipes,
    profile_version,
    rerun_recipe,
    save_recipe,
)
from app.services.dataset_parser import (
    MAX_UPLOAD_BYTES,
    OPTIONAL_FIELDS,
    PREVIEW_ROWS,
    REQUIRED_FIELDS,
    parse_dataset_file,
)
from app.services.dataset_service import (
    download_version_original,
    get_dataset_detail,
    get_version_rows,
    import_dataset,
    list_datasets,
)

router = APIRouter(prefix="/datasets", tags=["datasets"])
MAX_BYTES = 1024 * 1024


@router.get("/field-specs")
def get_field_specs(user: dict = Depends(get_current_user)):
    """Return required and optional field names for claims and remittances mapping."""
    return {"required": REQUIRED_FIELDS, "optional": OPTIONAL_FIELDS}


@router.post("/preview/csv")
async def preview_csv(file: UploadFile, user: dict = Depends(get_current_user)):
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "Preview supports CSV files up to 1 MiB.")

    try:
        stream = io.StringIO(content.decode("utf-8-sig"), newline="")
        reader = csv.reader(stream, strict=True)
        columns = next(reader, [])
        if not columns or not any(name.strip() for name in columns):
            raise HTTPException(422, "The CSV needs a header row.")

        normalized_headers = [name.strip().lower() for name in columns]
        if any(not h for h in normalized_headers):
            raise HTTPException(422, "Header names cannot be blank.")
        if len(set(normalized_headers)) != len(normalized_headers):
            raise HTTPException(422, "Duplicate column headers are not allowed.")

        rows = []
        count = 0
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) != len(columns):
                raise HTTPException(422, f"Unexpected column count at line {reader.line_num}.")
            count += 1
            if count <= PREVIEW_ROWS:
                rows.append(row)
    except UnicodeDecodeError:
        raise HTTPException(422, "Use a UTF-8 encoded CSV file.")
    except csv.Error as error:
        raise HTTPException(422, f"Invalid CSV: {error}")

    return {"columns": columns, "rows": rows, "total_rows": count}


@router.post("/preview")
async def preview_dataset(
    file: UploadFile,
    sheet_name: Optional[str] = Form(default=None),
    header_row: int = Form(default=1),
    user: dict = Depends(get_current_user),
):
    """Preview a CSV or .xlsx file with worksheet and header-row selection (does NOT save)."""
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit.")
    try:
        parsed = parse_dataset_file(
            file.filename or "upload.csv",
            content,
            sheet_name=sheet_name or None,
            header_row=header_row,
            allow_missing_header=True,
        )
    except ValueError as err:
        raise HTTPException(422, str(err))

    return {
        "file_type": parsed["file_type"],
        "sheets": parsed["sheets"],
        "selected_sheet": parsed["selected_sheet"],
        "header_row": parsed["header_row"],
        "columns": parsed["columns"],
        "rows": parsed["rows"][:PREVIEW_ROWS],
        "source_row_numbers": parsed["source_row_numbers"][:PREVIEW_ROWS],
        "total_rows": parsed["total_rows"],
        "warnings": parsed["warnings"],
    }


@router.post("/import", status_code=201)
async def save_imported_dataset(
    file: UploadFile,
    name: str = Form(...),
    role: str = Form(...),
    sheet_name: Optional[str] = Form(default=None),
    header_row: int = Form(default=1),
    column_mapping: Optional[str] = Form(default=None),
    currency: str = Form(default="USD"),
    user: dict = Depends(get_current_user),
):
    """Save a private original file and immutable version 1 with stable row references."""
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit.")

    mapping_dict = None
    if column_mapping and column_mapping.strip():
        try:
            mapping_dict = json.loads(column_mapping)
            if not isinstance(mapping_dict, dict):
                raise ValueError("column_mapping must be a JSON object.")
        except Exception as err:
            raise HTTPException(422, f"Invalid column_mapping JSON: {err}")

    try:
        return import_dataset(
            owner_id=user["id"],
            name=name,
            role=role.strip().lower(),
            filename=file.filename or "upload.csv",
            content=content,
            sheet_name=sheet_name or None,
            header_row=header_row,
            column_mapping=mapping_dict,
            currency=currency,
        )
    except ValueError as err:
        raise HTTPException(422, str(err))


@router.get("")
def get_my_datasets(user: dict = Depends(get_current_user)):
    return list_datasets(user["id"])


class CleanRequest(BaseModel):
    operations: list[dict]
    apply: bool = False


class RecipeCreateRequest(BaseModel):
    name: str
    role: str
    operations: list[dict]


class RecipeRerunRequest(BaseModel):
    input_version_id: str


@router.get("/recipes")
def get_my_recipes(user: dict = Depends(get_current_user)):
    return list_recipes(user["id"])


@router.post("/recipes", status_code=201)
def create_my_recipe(body: RecipeCreateRequest, user: dict = Depends(get_current_user)):
    try:
        return save_recipe(user["id"], body.name, body.role.strip().lower(), body.operations)
    except ValueError as err:
        raise HTTPException(422, str(err))


@router.post("/recipes/{recipe_id}/rerun")
def rerun_my_recipe(
    recipe_id: str,
    body: RecipeRerunRequest,
    user: dict = Depends(get_current_user),
):
    result = rerun_recipe(user["id"], recipe_id, body.input_version_id)
    if result is None:
        raise HTTPException(404, "Recipe or input version not found.")
    return result


@router.get("/versions/{version_id}/profile")
def get_my_version_profile(version_id: str, user: dict = Depends(get_current_user)):
    prof = profile_version(user["id"], version_id)
    if not prof:
        raise HTTPException(404, "Dataset version not found.")
    return prof


@router.post("/versions/{version_id}/clean")
def clean_my_version(
    version_id: str,
    body: CleanRequest,
    user: dict = Depends(get_current_user),
):
    try:
        res = apply_cleaning_operations(
            owner_id=user["id"],
            version_id=version_id,
            operations=body.operations,
            apply_changes=body.apply,
        )
    except ValueError as err:
        raise HTTPException(422, str(err))
    if not res:
        raise HTTPException(404, "Dataset version not found.")
    return res


@router.get("/{dataset_id}")
def get_my_dataset(dataset_id: str, user: dict = Depends(get_current_user)):
    detail = get_dataset_detail(user["id"], dataset_id)
    if not detail:
        raise HTTPException(404, "Dataset not found.")
    return detail


@router.get("/{dataset_id}/versions/{version_id}/rows")
def get_my_version_rows(
    dataset_id: str,
    version_id: str,
    limit: int = Query(default=100, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    result = get_version_rows(
        owner_id=user["id"],
        version_id=version_id,
        dataset_id=dataset_id,
        limit=limit,
        offset=offset,
    )
    if not result:
        raise HTTPException(404, "Dataset version not found.")
    return result


@router.get("/{dataset_id}/versions/{version_id}/download")
def download_my_original(
    dataset_id: str,
    version_id: str,
    user: dict = Depends(get_current_user),
):
    item = download_version_original(user["id"], dataset_id, version_id)
    if not item:
        raise HTTPException(404, "Original file not found.")
    data, filename, media_type = item
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
