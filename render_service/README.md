# 课件渲染服务（阶段 1 运维交付）

独立、无状态的 FastAPI 服务，仅将 PPTX、HTML/ZIP 或课件系统 URL 转成 PNG 与结构化原文。Python 依赖在本目录单独管理，与后续主服务无关。运行环境建议 2–4 核、4 GB 内存；单进程，默认最多同时处理 2 个课件，LibreOffice 最多并发 2 次。

## 需要运维确认并回复的事项

部署前请确认以下三项，并把结果回复给项目负责人：

1. **构建机能否访问外网。** 构建镜像时需要访问：
   - Microsoft Container Registry（`mcr.microsoft.com`，拉取基础镜像 `playwright/python:v1.65.2-noble`）
   - Ubuntu apt 源（安装 LibreOffice 和字体）
   - PyPI（安装 Python 依赖）
   - GitHub raw（`raw.githubusercontent.com`，下载思源黑体、思源宋体）

   如果无法访问，请提供内部镜像源地址，并在构建时通过 `--build-arg APT_MIRROR=...`、`--build-arg PIP_INDEX_URL=...`、`--build-arg SOURCE_HAN_SANS_BASE=...`、`--build-arg SOURCE_HAN_SERIF_BASE=...` 传入（见下方「构建与运行」）。
2. **容器的访问地址。** 容器运行在哪台机器上、对外映射的端口是多少，形如 `http://<主机>:<端口>`。主服务会把这个地址配置为环境变量 `RENDER_SERVICE_URL`。要求：部署平台主机能访问这个端口，其他机器最好不能访问。
3. **共享密钥 `RENDER_TOKEN`。** 请生成一个足够长的随机字符串（例如 `openssl rand -hex 32`），作为容器的 `RENDER_TOKEN` 环境变量。同一个值还要填到部署平台主服务的 `RENDER_TOKEN` 配置项中。请通过安全渠道交给项目负责人，不要写进 Git、聊天记录或本文档。

## 构建与运行

在仓库根目录执行（Dockerfile 的 COPY 上下文是 `render_service/`）：

~~~sh
docker build -t courseware-render:stage1 render_service
# 镜像源需要时额外指定；值由运维提供
# --build-arg APT_MIRROR=... --build-arg PIP_INDEX_URL=...
~~~

构建需要访问 Microsoft Container Registry、Ubuntu apt、PyPI、GitHub raw 字体资源。字体固定在 Adobe Source Han Sans 2.004R、Serif 2.003R 上游发布标签；从发布标签中的 CN SubsetOTF 目录取得 OTF，可通过 SOURCE_HAN_SANS_BASE / SOURCE_HAN_SERIF_BASE 构建参数改为运维镜像。请保留字体的 OFL 授权。

由部署平台或安全终端注入 RENDER_TOKEN；下面命令不包含凭据示例值：

~~~sh
# 先在当前环境设置 RENDER_TOKEN，并从 docs/部署信息.md 设置两个域名白名单
export COURSEWARE_ALLOWED_HOSTS=kejian.yukework.com
export RESOURCE_ALLOWED_HOSTS=img.zuoyebang.cc,jiaoyanbos.cdnjtzy.com
docker run -d --name courseware-render --init --shm-size=1g \
  -p <port>:8080 -e RENDER_TOKEN -e COURSEWARE_ALLOWED_HOSTS \
  -e RESOURCE_ALLOWED_HOSTS --restart unless-stopped courseware-render:stage1
~~~

不要将 token 放入镜像、Dockerfile、命令历史、Git 或本文档。使用受限网络使端口仅供主服务访问；容器内以 pwuser 运行，不挂载宿主敏感目录。若使用反向代理，不记录请求体、Authorization、Cookie，也不要开启浏览器调试、HAR 或 trace。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| RENDER_TOKEN | 空，启动失败 | 所有 render 接口的共享鉴权密钥 |
| COURSEWARE_ALLOWED_HOSTS | 空 | 课件 URL 的精确域名列表，逗号分隔 |
| RESOURCE_ALLOWED_HOSTS | 空 | 课件页面资源 CDN 的精确域名列表 |
| MAX_UPLOAD_MB | 200 | 整个 HTTP 请求体和文件的最大尺寸 |
| MAX_PAGES | 200 | 输出页数上限，超出返回 413 |
| MAX_STEPS | 300 | HTML 自动翻页次数上限 |
| RENDER_CONCURRENCY | 2 | 单进程课件并发 |
| PPTX_CONCURRENCY | 2 | LibreOffice 并发 |
| SOFFICE_BIN | soffice | Windows 指向 soffice.com，Linux 可用默认值 |
| PHASH_THRESHOLD | 12 | 64 位 DCT 感知哈希的分页差异阈值 |
| LOCAL_CHANGE_THRESHOLD | 0.35 | 同一计数序列且标题不变时，分步的局部变化比例 |

域名默认留空遵循仓库规则，部署真实值见 docs/部署信息.md。仅精确匹配，不允许通配符。HTML 上传默认禁止全部 HTTP(S) 外网访问，只允许上传临时目录中的 file、内联 data/blob 资源。

课件 URL 及资源只允许 `COURSEWARE_ALLOWED_HOSTS` 和 `RESOURCE_ALLOWED_HOSTS` 中的精确域名；非白名单域名始终返回 `url_not_allowed`。白名单域名可解析到公网地址或 RFC1918 私有地址（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`）。回环（`127.0.0.0/8`、`::1`）、链路本地（`169.254.0.0/16`、`fe80::/10`，包括 `169.254.169.254` 云元数据）、`0.0.0.0/8`、未指定、组播及保留地址始终拒绝；IPv6 ULA 等其他非公网地址也不放行。IPv4 映射 IPv6 按映射后的 IPv4 判断，DNS 返回的任一地址不合法即拒绝整个目标。

浏览器使用内存代理，每次连接重新解析并将已验证 IP 直接用于连接，阻止 DNS 重绑定；禁用 WebSocket、QUIC 和非代理 WebRTC。页面重定向及资源请求也受检查。只在日志记录被拦截的域名，不记录 URL 或请求头。运维根据真实课件补充 CDN 时，应先验证域名归属；白名单及其 DNS 需由可信管理员维护，因为它们决定可访问的内网目标。

## 接口与验收

GET /health 无需鉴权，返回 ok、依赖版本、LibreOffice 版本与字体列表。它用于进程就绪检测；仍需下列课件验收确认字形和浏览器运行正常。

所有 POST /render/* 必须携带共享密钥的标准 Authorization 请求头；缺少或错误均返回 401。返回 JSON 的 pages 包含 index、width、height、png_base64、source_text、warnings，bbox 为最终 PNG 像素坐标；meta 包含渲染器、耗时及隐藏页列表。

- /render/pptx：multipart file。每次使用独立的临时工作目录及 LibreOffice profile，转换超时 180 秒，进程结束后清理。隐藏页跳过，页数错配时以 PDF 为准并警告、停用不可靠的原文映射。
- /render/html：multipart file（html/htm/zip），可选 entry 指定 ZIP 内相对入口。多个 HTML 不能唯一判断入口时返回 422。ZIP 限制 1 GB、2000 个成员，拒绝穿越、绝对路径、符号链接、加密文件、重复路径和异常压缩比。工作目录渲染期间只读，结束后清理。
- /render/courseware：JSON url、cookie。Cookie 仅存在请求内存和临时无痕上下文，最长 2 小时，结束即关闭上下文；不写入存储、输出或日志。只读 DOM，不访问或逆向课件数据接口。登录失效返回 401 与 cookie_invalid。

字体与画面稳定等待最长 10 秒；超时保留当前画面并附警告。HTML 通过 iframe/srcdoc/slide 的替换优先判分页；同一计数序列的下一步覆盖上一截图。Canvas 无原文，依赖后续 OCR。视频停在第 0 帧，附未审核视频内容的警告。DOM 原文包含可见文本及独立 LaTeX 块；备注块标记 role=note。URL 渲染选择器集中于 config.py，课件系统改版后从这里调整。

~~~sh
curl --fail http://127.0.0.1:<port>/health
# 全部测试：含真实 uvicorn/httpx 验证；示例目录只读挂载，图片写入可写卷
# 按需将 RENDER_TOKEN 通过环境注入；测试服务本身使用随机内存 token
docker run --rm --init --shm-size=1g \
  -v <示例目录>:/examples:ro -e EXAMPLE_DIR=/examples \
  -v <可写产物目录>:/app/test-output \
  courseware-render:stage1 python -m pytest -v
~~~

测试使用 EXAMPLE_DIR；没有样例时仅跳过真实课件测试。测试目录中的 `test_e2e.py` 会启动真实 uvicorn 进程并通过 httpx 调用 `/render/pptx` 与 `/render/html`，同时验证无 token 和错误 token 均返回 401。测试会将 PPTX 第 4、8 页，player 最终页和瓜豆两页 PNG 写入 `/app/test-output`；容器运行时请挂载可写卷并确保 `pwuser` 有写权限。Windows 开发验收通过 `scripts/win_run.sh test -v` 执行全部测试。

Windows 开发验证只通过仓库脚本：

~~~sh
scripts/win_run.sh test -v
scripts/win_run.sh fetch test-output .
~~~

本机 macOS 不安装 Playwright、Chromium，也不执行渲染。渲染服务依赖在 requirements.txt 中固定版本；Windows 依赖检查以实际 venv 为准，新增依赖走清华源。所有路径使用 pathlib，profile URI 使用 Path.as_uri()。

真实课件 URL 需人工验证：

~~~sh
# 运行此轻量客户端的机器必须能访问渲染服务；Cookie 用隐藏输入或环境变量 COURSEWARE_COOKIE 提供
python scripts/render_courseware_demo.py <url>
~~~

脚本读取环境变量 RENDER_SERVICE_URL（默认本机 8080）、RENDER_TOKEN、COURSEWARE_COOKIE；缺少凭据时使用 getpass 隐藏输入，绝不写凭据文件。只将页面 PNG 保存到已忽略的 test-output/courseware。请对照真实缩略图页数、画布截取、1920 像素宽度、公式 LaTeX 和备注坐标人工验收。

## 字体与更新

镜像安装 Source Han Sans/Serif CN、Noto CJK、Liberation、Carlito、Caladea 和 OpenSymbol；fontconfig 使用 binding=same 映射常见中文、Office 和 MathType 字体名，Bold/Heavy/Medium 保留字重。楷体目前回退 Noto Serif CJK SC，运维可提供 LXGW WenKai 替换。Times New Roman、Symbol、MT Extra 属于替代字体，容器构建后必须检查 MathType 公式中的 ≥、≤ 和特殊符号。Windows 字体通过验收不等于 Linux 字体替代已验收。

更新流程：拉取指定提交，重新构建新镜像标签，先在临时端口跑 /health 与全部测试；确认样例和真实 URL 后替换旧容器。保留上一镜像标签便于回滚，配置继续从环境注入。不需要数据库迁移或持久化卷。

## 上线验收清单

- [ ] 检查：GET /health 返回 200、ok=true，并在 versions/fonts 中看到期望的 LibreOffice 与中文字体。
- [ ] 不带 Authorization 调用 /render/pptx、/render/html、/render/courseware，三者均返回 401；错误 token 也返回 401。
- [ ] 使用安全临时 PPTX 调用 /render/pptx，确认 200、PNG 页数、中文和公式字形、source_text 坐标。
- [ ] 使用双页 HTML 调用 /render/html，确认 200、2 页，并确认 Canvas/step HTML 最终状态只输出 1 页。
- [ ] 使用真实课件系统 URL 和临时 Cookie 调用 /render/courseware，确认页数、缩略图切页、主画布 1920px PNG、DOM 文本/LaTeX 坐标；不要把 Cookie 放在 shell 历史、代理日志或终端回显中。
- [ ] 以限制网络与资源配置运行容器，确认只有配置的主服务来源可访问 8080，且 CDN 白名单满足实际课件资源。

当前待运维完成：实际 Docker 构建、apt/pypi 镜像可达性、字体替代与 MathType 视觉检查、资源白名单补齐、容器资源和网络隔离验收。阶段 1 不部署主服务、数据库、COS、LLM 或前端，也不修改旧 docs/部署要求.md。
