# CampusGo V4 · 校园出行规划

输入中文需求，确认地点和餐厅，逐段比较交通方式，再结合天气生成建议。预览满意后可保存并恢复历史版本。默认首页为 V4，前后端由同一个本地进程提供。

## Windows 11 快速启动

准备 64 位 Python 3.12（安装时加入 PATH）、Git、Edge 和互联网连接。运行页面无需 Node.js。准备自己的智谱 GLM-5.3-Flash API Key 和高德 **Web 服务** Key，后者需能访问地点、周边、路径规划和骑行接口。

在 PowerShell 中执行。首次获取时粘贴项目负责人提供的仓库 HTTPS 地址。已解压源代码的同学直接在含 `run_glm_page.py` 的目录打开 PowerShell，从第二个代码块开始。

```powershell
$RepoUrl = Read-Host "粘贴 CampusGo 仓库的 HTTPS 克隆地址"
git clone $RepoUrl CampusGo-Demo
Set-Location CampusGo-Demo
```

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

在记事本将 `ZHIPU_API_KEY=`、`AMAP_KEY=` 等号右侧填入自己的值。保留其他默认值，保存为 UTF-8 的 `.env`，关闭记事本。请勿把密钥放到网页、聊天、录屏或 Git。Open-Meteo 无需密钥。

```powershell
.\.venv\Scripts\python.exe run_glm_page.py
```

看到 Uvicorn 启动后，在 Edge 打开 [CampusGo](http://127.0.0.1:8000/)。首次启动自动创建 `data/campusgo.sqlite` 和数据表。注册本地账号并登录，用户名至少 3 个字符，密码至少 8 个字符。重启时只需执行启动命令。按 Ctrl+C 停止服务。

## 录制一次真实规划

1. 在首页「出行需求」输入「明天早上8点从深圳大学粤海校区出发，去梧桐山徒步3小时，结束后在附近找一家人均80元以内的餐厅吃饭，预留1小时，最后返回深大。」点击「让 Agent 规划」。
2. 确认校区和梧桐山景区，留意同名交通站。确认景区后，在自动出现的餐厅候选中选择一家。价格需自行核实。
3. 逐段确认交通方案。公交无有效候选时手动尝试骑行估算或步行，检查距离是否合适。骑行可能只有预计耗时与距离。
4. 点击「查询沿途天气」「生成综合建议」，查看活动时段和证据。点击「生成行程预览」，核对停留时间及三段交通后点击「确认并保存」。
5. 刷新页面，打开已保存行程，核对历史路线与建议。历史恢复会生成新版本。

V4 通过 Canvas 绘制站点和真实路线轨迹，默认无需 JS 地图密钥。访问 [健康检查](http://127.0.0.1:8000/api/health) 或 [接口文档](http://127.0.0.1:8000/docs)。健康检查仅表示服务运行及配置状态。

## 常见问题

- 找不到 Python 时，试用 `py -3.12 -m venv .venv`。后续始终直接调用虚拟环境里的解释器，可避开 PowerShell 激活策略。
- 端口占用时在启动命令后加 `--port 8010`，打开 `http://127.0.0.1:8010/`。登录后保持同一主机和端口。
- 认证或模型失败时检查 `.env` 文件名、账号权限、额度及代理，重启服务。遇到 429 或 1305 按限流提示等待。
- 空白地图或轨迹缺失时，先确认两个地点并选线。骑行估算不提供虚构轨迹。日期请用近期日期。

更多信息见 [部署与排错](docs/DEPLOYMENT.md)、[架构](docs/ARCHITECTURE.md)、[验收记录](docs/TEST_REPORT.md)。
