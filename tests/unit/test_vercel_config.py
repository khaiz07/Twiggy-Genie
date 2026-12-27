from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_vercel_json_routing_and_build_config() -> None:
    vercel_path = REPO_ROOT / "vercel.json"
    assert vercel_path.exists()
    config = json.loads(vercel_path.read_text(encoding="utf-8"))

    assert "trailingSlash" not in config
    assert "framework" in config and config["framework"] is None
    assert config["outputDirectory"] == "frontend/dist"
    assert "frontend" in config["buildCommand"]
    assert "api/index.py" in config["functions"]
    assert "excludeFiles" in config["functions"]["api/index.py"]

    rewrites = config["rewrites"]
    dest_by_src = {r["source"]: r["destination"] for r in rewrites}
    assert dest_by_src["/api/:path*"] == "/api/index.py"
    assert dest_by_src["/mcp"] == "/api/index.py"
    assert dest_by_src["/mcp/:path*"] == "/api/index.py"

    # Verify SPA fallback negative lookahead never swallows /api or /mcp routes.
    spa_rule = next(r for r in rewrites if r["destination"] == "/index.html")
    spa_regex = re.compile("^" + spa_rule["source"] + "$")
    assert spa_regex.match("/")
    assert spa_regex.match("/chat")
    assert spa_regex.match("/orders/123")
    for backend_path in ("/api", "/api/", "/api/health", "/api/eval/token", "/mcp", "/mcp/", "/mcp/sse"):
        assert not spa_regex.match(backend_path), f"SPA fallback must not match {backend_path}"


def test_root_requirements_and_api_entrypoint() -> None:
    req_path = REPO_ROOT / "requirements.txt"
    backend_req_path = REPO_ROOT / "backend" / "requirements.txt"
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert req_path.exists()
    assert backend_req_path.exists()
    assert pyproject_path.exists()

    def _parse_req(path: Path) -> list[str]:
        return [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    root_deps = _parse_req(req_path)
    backend_deps = _parse_req(backend_req_path)
    pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    pyproject_deps = pyproject_data["project"]["dependencies"]

    # Root requirements must be flattened (no -r indirection) and kept identical across manifests.
    assert not any(dep.startswith("-r ") for dep in root_deps)
    assert root_deps == backend_deps == pyproject_deps
    assert "pytest" in pyproject_data["tool"]
    assert "ruff" in pyproject_data["tool"]
    dep_names = {re.split(r"[\[\]=<>!~]", dep, maxsplit=1)[0].lower() for dep in root_deps}
    for required in ("fastapi", "mcp", "google-genai", "sqlalchemy", "psycopg", "alembic", "argon2-cffi", "httpx"):
        assert required in dep_names

    import api.index as entrypoint

    assert isinstance(entrypoint.app, FastAPI)
    paths = set(entrypoint.app.openapi()["paths"].keys())
    assert "/api/health" in paths
    assert "/api/eval/token" in paths
    assert "/api/orders/preview" in paths
    assert "/api/orders/place" in paths


def test_health_endpoint_no_secrets_and_degraded_503() -> None:
    import api.index as entrypoint

    client = TestClient(entrypoint.app)
    with patch("backend.app.api.routes.health.check_database_connectivity", return_value=(True, None)):
        r_ok = client.get("/api/health")
    assert r_ok.status_code == 200
    assert r_ok.json() == {"status": "ok", "db": "ok", "service": "twiggy-genie"}

    with patch(
        "backend.app.api.routes.health.check_database_connectivity",
        return_value=(False, "DATABASE_CONNECTION_FAILED"),
    ):
        r_down = client.get("/api/health")
    assert r_down.status_code == 503
    body = r_down.json()
    assert body["status"] == "degraded"
    assert body["db"] == "unavailable"
    assert body["reason"] == "DATABASE_CONNECTION_FAILED"
    assert "postgres" not in r_down.text.lower()
    assert "password" not in r_down.text.lower()


def test_mcp_allowed_hosts_accepts_only_exact_platform_hosts() -> None:
    s = Settings(
        _env_file=None,
        mcp_allowed_hosts="127.0.0.1:*,localhost:*",
        vercel_url="twiggy-genie-abc123.vercel.app",
        vercel_branch_url="*.vercel.app",
        vercel_project_production_url="https://evil.example.com",
    )
    hosts = s.mcp_allowed_host_list
    assert "127.0.0.1:*" in hosts
    assert "localhost:*" in hosts
    assert "twiggy-genie-abc123.vercel.app" in hosts
    assert "*.vercel.app" not in hosts
    assert "https://evil.example.com" not in hosts
    assert "evil.example.com" not in hosts
