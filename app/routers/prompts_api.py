"""提示词模板 JSON API。后台页面见 `prompts_pages.py`。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.prompt import (
    PromptRenderRequest,
    PromptRenderResponse,
    PromptTemplateCreate,
    PromptTemplateOut,
    PromptTemplateUpdate,
)
from app.orm.database import get_db
from app.orm.models import PromptTemplate
from app.services.prompt_service import (
    get_prompt_or_404,
    list_variables,
    render_template_text,
)

api = APIRouter(prefix="/api/prompts", tags=["提示词模板-API"])


@api.get("", response_model=list[PromptTemplateOut])
def api_list(name: str | None = None, db: Session = Depends(get_db)):
    query = db.query(PromptTemplate)
    if name:
        query = query.filter(PromptTemplate.name == name)
    return query.order_by(PromptTemplate.name, PromptTemplate.version).all()


@api.get("/{template_id}", response_model=PromptTemplateOut)
def api_detail(template_id: str, db: Session = Depends(get_db)):
    return get_prompt_or_404(db, template_id)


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
    row = get_prompt_or_404(db, template_id)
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
    row = get_prompt_or_404(db, template_id)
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
