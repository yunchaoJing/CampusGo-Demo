# CampusGo V4 架构

## 单进程、同源部署

`run_glm_page.py` 加载配置并确定数据库路径，随后导入 `web_app/main.py`。Starlette 在同一端口提供首页、静态资源和 FastAPI。应用启动时依次调用 `storage.init_db()` 和 `init_trip_storage()`。浏览器通过 HTTP 操作服务端数据，SQLite 文件仅由服务端管理。

```mermaid
flowchart TD
    UI[Edge · V4 Planner] --> API[FastAPI · 登录与会话]
    API --> P[structured_plan · 校验并应用操作]
    P --> I[structured_intent · GLM 解析用户意图]
    P --> A[高德 · 地点与周边、路线与骑行]
    P --> T[structured_timeline · 时间计算]
    API --> V[travel_advice · 建议证据和排序]
    V --> W[Open-Meteo · 逐小时预报]
    V --> G[GLM · 选择摘要和排序]
    P --> DB[(SQLite)]
    V --> DB
    API --> D[TripPlanEngine · 预览、确认和恢复]
    D --> DB
```

## 从用户需求到可恢复的行程

1. `POST /api/agent` 携带 `plan_view="structured_trip"`。自然语言与操作批次互斥。GLM 将语义转换成受校验的意图和编辑操作，Python 后端负责实际工具查询、身份与引用验证、时间推导和持久化。
2. `trip_plan.stops` 按停靠实例排序。起点与同地返程有各自的 Stop ID。服务端按 Stop 返回候选。用户确认地点后，后端读取原始坐标，自动查询目的地附近的餐饮候选。餐厅需要用户确认。
3. 相邻 Stop 形成 Leg。完整候选含总体轨迹、步骤及可用的交通分段。骑行估算可仅有时间和距离。界面提交 `select_route`，分别使用 `selected_route_ref` 或 `estimate_ref`。时间线以路线秒数、停留秒数和用户约束计算。
4. `POST /api/v3/trip-advice` 按当前 Plan 版本生成建议。预报缺失时保留缺口提示。模型只从有依据的文案中选摘要和调整顺序。刷新失败时保留现有成功结果。
5. V4 调用 `POST /api/v3/trips` 仅传 `plan_context`。后端复制所选快照，用户再调用 `POST /api/v3/plan-proposals/{proposal_id}/confirm`。详情及版本读取使用 `?view=structured_trip`，恢复通过预览和再次确认产生新版本。
6. 操作批次、自然语言修改和 Draft 使用独立的 `Idempotency-Key`。同一请求重试复用原键。版本冲突时读取 `GET /api/agent/plans/{plan_id}`，重新核对后提交。会话失效需重新登录，未保存 Plan 和短期候选引用绑定原会话。

## 目录和兼容性

- `web_app/static/` 包含最终 Page 页面、Canvas 地图和浏览器客户端。默认首页使用真实 V4 接口，`?view=mock` 供界面测试，`?view=legacy` 用于兼容验证。
- `web_app/agent/`、`services/`、`api/`、`schemas/` 分别承担语义解析、业务编排、HTTP 接入和数据契约。
- 原 V3.1 的 Agent Function Calling、工具注册表和 Draft 请求继续兼容。根目录 MCP 模块包含共享工具实现。启动 V4 只需运行统一入口，WorkBuddy 和单独启动 MCP 服务均非运行前提。
- [基础模块示例](API_CONTRACTS.md) 用于兼容测试。V4 实时请求结构可在本地 `/openapi.json` 检查。
