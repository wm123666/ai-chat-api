import socket

import pytest


def _postgres_available() -> bool:
    """集成测试依赖真实 PostgreSQL，未启动时整体跳过而不是报错。"""
    try:
        with socket.create_connection(("127.0.0.1", 5432), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def client():
    if not _postgres_available():
        pytest.skip("PostgreSQL 不可用，跳过集成测试")

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
