"""提示词模板管理：Jinja2 后台页面 + JSON API。"""

from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import GatewayError
from app.models.prompt import (
    PromptRenderRequest,
    PromptRenderResponse,
    PromptTemplateCreate,
    PromptTemplateOut,
    PromptTemplateUpdate,
)
from app.orm.schemas import PromptTemplate, SessionLocal
from app.services.prompt_service import (
    list_variables,
    render_template_text,
)

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))

pages = APIRouter(prefix="/prompts", tags=["提示词模板-页面"])
api = APIRouter(prefix="/api/prompts", tags=["提示词模板-API"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _get_or_404(db: Session, template_id: str) -> PromptTemplate:
    row = db.query(PromptTemplate).filter(PromptTemplate.id == template_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Prompt 模板不存在")
    return row


def _form_response(
    request: Request,
    *,
    tpl: SimpleNamespace | PromptTemplate | None,
    error: str | None = None,
    status_code: int = 200,
):
    """渲染表单页，出错时保留用户已填写的内容。"""
    return templates.TemplateResponse(
        request,
        "prompts/form.html",
        {"tpl": tpl, "error": error},
        status_code=status_code,
    )


# ─── 页面 ───


@pages.get("")
def prompt_list(request: Request, db: Session = Depends(get_db)):
    rows = (
        db.query(PromptTemplate)
        .order_by(PromptTemplate.name, PromptTemplate.version)
        .all()
    )
    items = []
    for row in rows:
        try:
            variables = list_variables(row.template)
        except GatewayError:
            variables = []
        items.append({"tpl": row, "variables": variables})
    return templates.TemplateResponse(
        request,
        "prompts/list.html",
        {
            "items": items,
            "error": request.query_params.get("error"),
            "message": request.query_params.get("message"),
        },
    )


@pages.get("/new")
def prompt_new(request: Request):
    return _form_response(request, tpl=None)


@pages.post("")
def prompt_create(
    request: Request,
    name: str = Form(...),
    version: str = Form(...),
    description: str = Form(""),
    template: str = Form(...),
    is_active: bool = Form(False),
    db: Session = Depends(get_db),
):
    form = SimpleNamespace(
        id=None, name=name, version=version, description=description,
        template=template, is_active=is_active,
    )
    try:
        list_variables(template)
    except GatewayError as exc:
        return _form_response(request, tpl=form, error=exc.message, status_code=400)

    db.add(
        PromptTemplate(
            name=name,
            version=version,
            description=description or None,
            template=template,
            is_active=is_active,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _form_response(
            request, tpl=form, error="同名同版本的模板已存在", status_code=409
        )
    return RedirectResponse("/prompts?message=模板已创建", status_code=303)


@pages.get("/{template_id}/edit")
def prompt_edit(template_id: str, request: Request, db: Session = Depends(get_db)):
    return _form_response(request, tpl=_get_or_404(db, template_id))


@pages.post("/{template_id}")
def prompt_update(
    template_id: str,
    request: Request,
    description: str = Form(""),
    template: str = Form(...),
    is_active: bool = Form(False),
    db: Session = Depends(get_db),
):
    row = _get_or_404(db, template_id)
    try:
        list_variables(template)
    except GatewayError as exc:
        return _form_response(
            request,
            tpl=SimpleNamespace(
                id=row.id, name=row.name, version=row.version,
                description=description, template=template, is_active=is_active,
            ),
            error=exc.message,
            status_code=400,
        )

    row.description = description or None
    row.template = template
    row.is_active = is_active
    db.commit()
    return RedirectResponse("/prompts?message=模板已更新", status_code=303)


@pages.post("/{template_id}/delete")
def prompt_delete(template_id: str, db: Session = Depends(get_db)):
    row = _get_or_404(db, template_id)
    db.delete(row)
    db.commit()
    return RedirectResponse("/prompts?message=模板已删除", status_code=303)


@pages.get("/{template_id}/preview")
def prompt_preview(template_id: str, request: Request, db: Session = Depends(get_db)):
    row = _get_or_404(db, template_id)
    try:
        variables, error = list_variables(row.template), None
    except GatewayError as exc:
        variables, error = [], exc.message
    return templates.TemplateResponse(
        request,
        "prompts/preview.html",
        {"tpl": row, "variables": variables, "values": {}, "rendered": None, "error": error},
    )


@pages.post("/{template_id}/preview")
async def prompt_preview_render(
    template_id: str, request: Request, db: Session = Depends(get_db)
):
    row = _get_or_404(db, template_id)
    form = await request.form()
    values = {key: str(value) for key, value in form.items()}
    rendered, error = None, None
    try:
        variables = list_variables(row.template)
        rendered = render_template_text(row.template, values)
    except GatewayError as exc:
        variables, error = [], exc.message
    return templates.TemplateResponse(
        request,
        "prompts/preview.html",
        {
            "tpl": row,
            "variables": variables,
            "values": values,
            "rendered": rendered,
            "error": error,
        },
    )


# ─── JSON API ───


@api.get("", response_model=list[PromptTemplateOut])
def api_list(name: str | None = None, db: Session = Depends(get_db)):
    query = db.query(PromptTemplate)
    if name:
        query = query.filter(PromptTemplate.name == name)
    return query.order_by(PromptTemplate.name, PromptTemplate.version).all()


@api.get("/{template_id}", response_model=PromptTemplateOut)
def api_detail(template_id: str, db: Session = Depends(get_db)):
    return _get_or_404(db, template_id)


@api.post("", response_model=PromptTemplateOut, status_code=201)
def api_create(payload: PromptTemplateCreate, db: Session = Depends(get_db)):
    list_variables(payload.template)
    row = PromptTemplate(**payload.model_dump())
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="同名同版本的模板已存在")
    db.refresh(row)
    return row


@api.put("/{template_id}", response_model=PromptTemplateOut)
def api_update(
    template_id: str, payload: PromptTemplateUpdate, db: Session = Depends(get_db)
):
    row = _get_or_404(db, template_id)
    data = payload.model_dump(exclude_unset=True)
    if data.get("template") is not None:
        list_variables(data["template"])
    for key, value in data.items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    return row


@api.delete("/{template_id}", status_code=204)
def api_delete(template_id: str, db: Session = Depends(get_db)):
    row = _get_or_404(db, template_id)
    db.delete(row)
    db.commit()
    return None


@api.post("/render", response_model=PromptRenderResponse)
def api_render(payload: PromptRenderRequest, db: Session = Depends(get_db)):
    row = (
        db.query(PromptTemplate)
        .filter(
            PromptTemplate.name == payload.name,
            PromptTemplate.version == payload.version,
            PromptTemplate.is_active.is_(True),
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Prompt 模板不存在或已停用")
    content = render_template_text(row.template, payload.variables)
    return PromptRenderResponse(
        content=content, variables_used=list_variables(row.template)
    )
