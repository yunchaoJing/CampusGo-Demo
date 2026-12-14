# Windows 11 部署与排错

先按 [README](../README.md) 克隆或解压项目，在根目录执行命令。已验证 Python 3.12.7 x64。运行期依赖列在 `requirements.txt`，浏览器自动化另装 `requirements-test.txt`。PowerShell 无需管理员权限或修改执行策略。

## 服务端配置

| 名称 | 用途 |
| --- | --- |
| ZHIPU_API_KEY | 智谱开放平台服务端密钥，需要有模型访问权限和可用额度 |
| AMAP_KEY | 高德 Web 服务密钥，需允许当前出口 IP 和 POI、周边、步行、公交、骑行服务 |
| ZHIPU_MODEL | 默认 glm-5.3-flash |
| ZHIPU_REASONING_EFFORT | 默认 high，可用 low、high、max |
| SESSION_TTL_HOURS | 正整数，默认 168 |
| DATABASE_PATH | 默认 data/campusgo.sqlite，使用项目相对路径或可写绝对路径 |
| AMAP_JS_KEY | 可选，旧页面的浏览器 JS API 专用 Key。默认留空 |

V4 默认 Canvas 绘制路线。旧页面若需高德街道底图，还需部署同源 `/_AMapService` 安全代理。代理端保管安全码，启动器不提供该代理。浏览器可见的 JS Key 必须独立于服务端密钥。Open-Meteo 使用公网 HTTPS。

启动器默认读取项目根目录的 `.env`，进程已有变量优先。参数 `--env-file` 指定其他配置文件，`--database` 覆盖数据库配置，`--port` 默认 8000。建议用下面的命令隔离排练数据。

```powershell
.\.venv\Scripts\python.exe run_glm_page.py --env-file .env --database data/rehearsal.sqlite --port 8010
```

在第二个 PowerShell 窗口检查启动情况。

```powershell
Invoke-RestMethod http://127.0.0.1:8010/api/health
Invoke-RestMethod http://127.0.0.1:8010/api/capabilities
Start-Process 'http://127.0.0.1:8010/'
```

首次启动自动建库，数据库包含本地账号、登录会话和行程。备份前先按 Ctrl+C 停服，再复制数据库及同目录关联文件。每台电脑自行创建本地账号。更换数据库后，浏览器中旧会话和缓存的 Plan 引用可能失效。

## 故障定位

| 现象 | 检查或处理 |
| --- | --- |
| 安装失败 | 检查 Python 3.12、网络和 pip 源，运行 `.\.venv\Scripts\python.exe -m pip check` |
| 401 / 403 | 重新登录，保持页面和 API 同源。Cookie 写请求需要正确 Origin |
| 模型未配置或上游错误 | 确认文件名没有多余的 .txt，重启服务，检查智谱授权、出站 HTTPS 和代理 |
| 高德无结果 | 确认景区与站点类型，检查 Web 服务权限及额度。无有效路线时尝试切换交通方式 |
| 预报为空 | 检查日期、各站到离时间和 Open-Meteo 网络。缺失预报不代表晴天 |
| 引用过期 / 版本冲突 | 重新读取最新行程，重新选择失效地点或路线。保存后使用历史版本 |
| 数据库无法打开 | 选可写目录，避免多个进程同时操作同一排练数据文件 |

## 本地复验

以下命令在仓库根目录执行。Node 测试使用 Node 24。浏览器测试要求安装 Microsoft Edge，测试脚本使用临时数据库。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
node --test tests/*.test.mjs
.\.venv\Scripts\python.exe tests/browser_trip_flow.py
```

配置好自己的密钥后，下面的真实 E 场景会消耗 API 额度，并将截图放入 Git 忽略的目录中。地点和天气随实际数据变化，先核对失败步骤再决定是否重试。

```powershell
.\.venv\Scripts\python.exe tests/browser_glm_live.py .cache/edge-live --scenarios E
```
