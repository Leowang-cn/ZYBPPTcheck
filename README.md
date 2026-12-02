# ZYBPPTcheck

课件审核工作台：上传 PPTX、HTML、ZIP，或提交课件页面 URL；逐页查看和编辑审核意见，最后导出 CSV 与原图 / 标注图 ZIP。前端不提供登录，部署时应限制可访问来源。

## 架构

```text
浏览器
  └─ Vue 3 前端（Vite 构建，由 FastAPI 托管）
       └─ FastAPI 主服务
            ├─ SQLite：任务、课件、页面与审核意见
            ├─ COS：生产课件和图片对象（本地开发可用 data/objects）
            ├─ Redis：可选进度缓存；不可用时用进程内存
            ├─ 渲染服务 http://127.0.0.1:9100：PPTX、HTML 和课件 URL 转页面图与原文
            └─ OpenAI-compatible LLM：OCR 与审核
```

渲染服务独立构建和运维，与主服务部署在同一台主机并仅回环访问。运行和验收细节见 [`render_service/README.md`](render_service/README.md)。

## 本地开发

需要 Python 3.12、Node.js 24 和 npm。根目录 Python 依赖使用预编译 wheel；开发依赖额外安装 pytest。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --prefer-binary -r requirements-dev.txt
npm ci
npm run build
mkdir -p data
test -f .env || cp .env.example .env
```

编辑本地 `.env`：需要真实模型审核时填写服务账号的 `LLM_BASE_URL` 和 `LLM_API_KEY`；需要渲染课件时配置可访问的 `RENDER_SERVICE_URL` 和匹配的 `RENDER_TOKEN`。同机渲染服务使用 `http://127.0.0.1:9100`。不要将真实密钥提交到仓库。

启动主服务：

```sh
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

打开 <http://127.0.0.1:8000/>。开发前端可另开终端运行 `npm run dev -- --host 127.0.0.1`；Vite 默认使用 5173 端口，并将 `/api` 代理到本机 8000 端口。

## 测试与构建

在仓库根目录运行：

```sh
.venv/bin/python -m pytest -q tests
npm run build
```

主服务测试不依赖真实 LLM、Redis 或渲染服务。渲染服务有独立测试和真实课件验收方式，见 [`render_service/README.md`](render_service/README.md)。

## 部署

部署入口和平台环境变量、启动命令、健康检查、持久化及验收要求见 [`docs/部署要求.md`](docs/部署要求.md)。部署后台从 `git@github.com:Leowang-cn/ZYBPPTcheck.git` 拉取；Python 使用 3.12，前端由平台以 Node 24 自动构建，平台通过 `PORT` 注入 8900–8999 范围内的服务端口。

## 目录

- `backend/`：FastAPI 接口、配置、SQLite、COS/本地存储、渲染客户端和审核任务处理。
- `frontend/`：Vue 3 + Vite 前端；生产构建输出 `frontend/dist` 并由主服务托管。
- `render_service/`：由运维独立构建的 Playwright / LibreOffice 渲染 API、配置和测试。
- `tests/`：主服务配置、接口、安全、存储、审核和导出测试。
- `docs/`：部署要求与开发方案。
- `scripts/`：密钥检查、测试辅助和验收脚本。
- `example/`：本地验收课件样例，被 Git 忽略，不会随公开仓库部署。
- `data/`：本地 SQLite 和本地对象存储目录，被 Git 忽略；生产需保证 SQLite 数据路径持久化。

## 常见问题

- **渲染服务不可达**：从主服务的运行环境检查 `http://127.0.0.1:9100/health`。确认渲染进程已启动、只绑定本机、主服务与渲染服务确实共享回环网络，以及两边 `RENDER_TOKEN` 一致。检查渲染服务的 `RESOURCE_ALLOWED_HOSTS` 是否包括课件引用的 CDN。
- **Cookie 失效**：重新从课件系统复制当前有效 Cookie 并重试。Cookie 仅在服务进程内存中短暂保留，不落盘；任务结束后会清理。
- **Redis 未启动**：主服务仍可运行，进度缓存会降级到内存；`/api/health` 的 `redis` 字段为 `false`。若需要 Redis，启动可从主机 `127.0.0.1:6380` 访问的服务，或设置 `REDIS_URL`。
- **COS 权限错误**：核对 `COS_REGION` 与 bucket 地域、bucket 名称、`COS_PREFIX` 和 CAM 子账号密钥；确认账号对指定前缀有对象读取和写入权限。生产启动只检查必要配置是否填写，不能代替真实上传、读取验收。
