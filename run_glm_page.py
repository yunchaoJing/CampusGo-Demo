"""Serve CampusGo on one local HTTP origin."""

import argparse
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles


PAGE_ROOT = Path(__file__).resolve().parent
STATIC = PAGE_ROOT / "web_app" / "static"


def create_app(database: Path | None = None, env_file: Path | None = None):
    load_dotenv(env_file or PAGE_ROOT / ".env", override=False)
    database = database or Path(os.getenv("DATABASE_PATH") or "data/campusgo.sqlite")
    database = (PAGE_ROOT / database).resolve()
    os.environ["DATABASE_PATH"] = str(database)
    from web_app.main import app as backend
    from web_app import storage

    if Path(storage.DB_PATH).resolve() != database:
        raise RuntimeError("当前 Python 进程已连接另一份数据库。请重新启动。")
    schemas = backend.openapi()["components"]["schemas"]
    if ("route_view" not in schemas.get("AgentQuery", {}).get("properties", {})
            or "route_selections" not in schemas.get("TripDraftInput", {}).get("properties", {})
            or "estimate_ref" not in schemas.get("RouteSelection", {}).get("properties", {})):
        raise RuntimeError("GLM 后端缺少新版 Agent 或 Draft 契约。")

    async def home(request):
        return FileResponse(STATIC / "index.html")

    async def map_config(request):
        key = os.getenv("AMAP_JS_KEY", "").strip()
        private = {os.getenv(name, "").strip() for name in ("AMAP_KEY", "AMAP_JS_SECURITY_CODE", "ZHIPU_API_KEY")}
        return JSONResponse({"key": key if key and key not in private else None})

    @asynccontextmanager
    async def lifespan(app):
        database.parent.mkdir(parents=True, exist_ok=True)
        async with backend.router.lifespan_context(backend):
            yield

    routes = [Route("/", home), Mount("/static", StaticFiles(directory=STATIC))]
    if not any(getattr(route, "path", None) == "/api/map/config" for route in backend.routes):
        routes.append(Route("/api/map/config", map_config))
    routes.append(Mount("/", backend))
    return Starlette(routes=routes, lifespan=lifespan)


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    app = create_app(args.database, args.env_file)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
