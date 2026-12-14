from fastapi import FastAPI, HTTPException, Depends, APIRouter
from pydantic import BaseModel
from typing import Optional, List
from sqlalchemy.orm import Session
from starlette import status

from app.cache.redis_cache import invalidate_cache, get_models_from_cache, set_models_to_cache
from app.models.model_setting import (
    ModelSettingCreate,
    ModelSettingOut,
    ModelSettingSummary,
    ModelSettingUpdate,
)
from app.orm.database import get_db
from app.orm.models import ModelSetting
from app.providers import is_provider_registered


# --- API Endpoints ---
router = APIRouter(prefix="/models", tags=["模型配置"])


@router.post("/create", response_model=ModelSettingOut)
def create_model(model: ModelSettingCreate, db: Session = Depends(get_db)):
    """
    新增模型配置
    逻辑：如果设置为 Primary，则将该组内其他模型降级为 Secondary
    """
    if not is_provider_registered(model.provider):
        raise HTTPException(
            status_code=400, detail=f"Unsupported provider: {model.provider}"
        )

    # 1. 如果新增的是主模型，先取消该组内原有的主模型
    if model.is_primary == 1:
        db.query(ModelSetting).filter(
            ModelSetting.model_group == model.model_group,
            ModelSetting.is_primary == 1
        ).update({"is_primary": 0})

    # 2. 创建新模型
    db_model = ModelSetting(**model.model_dump())
    db.add(db_model)
    db.commit()
    db.refresh(db_model)

    # 3. 缓存失效，确保下次读取最新配置
    invalidate_cache(model.model_group)

    return db_model


@router.get("/query/{model_group}", response_model=List[ModelSettingSummary])
def get_model_list(model_group: str, db: Session = Depends(get_db)):
    """
    查询指定逻辑模型组下的所有物理模型配置
    优先从 Redis 缓存读取
    """
    # 1. 尝试从缓存读取
    cached_models = get_models_from_cache(model_group)
    if cached_models:
        return cached_models

    # 2. 缓存未命中，查数据库
    models = db.query(ModelSetting).filter(
        ModelSetting.model_group == model_group
    ).order_by(ModelSetting.is_primary.desc(), ModelSetting.weight.desc()).all()

    # 3. 写入缓存（不含 api_key，避免密钥进入 Redis）
    # 将 ORM 对象转为字典列表以便 JSON 序列化
    models_data = [
        {
            "id": m.id,
            "model_group": m.model_group,
            "model_name": m.model_name,
            "provider": m.provider,
            "base_url": m.base_url,
            "is_primary": m.is_primary,
            "weight": m.weight,
            "extra_params": m.extra_params or {},
            "token_quota": m.token_quota,
            "quota_period": m.quota_period,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        } for m in models
    ]
    set_models_to_cache(model_group, models_data)

    return models_data


# 3. 更新模型配置 (局部更新)
@router.put("/models/{model_id}", response_model=ModelSettingOut)
def update_model(model_id: str, model_update: ModelSettingUpdate, db: Session = Depends(get_db)):
    db_model = db.query(ModelSetting).filter(ModelSetting.id == model_id).first()
    if not db_model:
        raise HTTPException(status_code=404, detail="Model not found")

    # 获取更新数据，排除未提供的字段
    update_data = model_update.model_dump(exclude_unset=True)

    provider = update_data.get("provider")
    if provider is not None and not is_provider_registered(provider):
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")

    for key, value in update_data.items():
        setattr(db_model, key, value)

    db.commit()
    db.refresh(db_model)

    # 配置变更，失效缓存
    invalidate_cache(db_model.model_group)
    return db_model


# 4. 删除模型
@router.delete("/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model(model_id: str, db: Session = Depends(get_db)):
    db_model = db.query(ModelSetting).filter(ModelSetting.id == model_id).first()
    if not db_model:
        raise HTTPException(status_code=404, detail="Model not found")

    model_group = db_model.model_group

    # 如果要删除的是主模型，需要给出警告或阻止，这里选择允许删除但失效缓存
    # 生产环境中，建议如果删除主模型，自动将权重最高的备用模型提升为主模型
    db.delete(db_model)
    db.commit()

    invalidate_cache(model_group)
    return None


# 5. 主备模型切换 (核心逻辑)
@router.post("/models/{model_id}/promote", response_model=ModelSettingOut)
def promote_model(model_id: str, db: Session = Depends(get_db)):
    """
    将指定的备用模型提升为主模型，原主模型自动降级为备用模型
    """
    db_model = db.query(ModelSetting).filter(ModelSetting.id == model_id).first()
    if not db_model:
        raise HTTPException(status_code=404, detail="Model not found")

    if db_model.is_primary == 1:
        raise HTTPException(status_code=400, detail="This model is already primary")

    model_group = db_model.model_group

    # 事务操作：先将该组内所有模型设为非主，再将目标模型设为主
    try:
        # 1. 降级原主模型
        db.query(ModelSetting).filter(
            ModelSetting.model_group == model_group,
            ModelSetting.is_primary == 1
        ).update({"is_primary": 0})

        # 2. 提升新主模型
        db_model.is_primary = 1

        db.commit()
        db.refresh(db_model)
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to promote model: {str(e)}")

    # 切换完成，失效缓存
    invalidate_cache(model_group)
    return db_model