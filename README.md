# 镜像码头（Image Pier）

[![build-image](https://github.com/hhqyb/image-pier/actions/workflows/image.yml/badge.svg)](https://github.com/hhqyb/image-pier/actions/workflows/image.yml)

从任意 Docker / OCI Registry 搜索、选择镜像，服务端解析 manifest、逐层校验，再打包成 `docker load` 能直接吃的 tar，浏览器下载到本地。

不需要本机安装 Docker，下载链路只走 Registry HTTP API。当前版本：`v1.00`。

## 功能

- **任意 Registry V2**：内置 Docker Hub、GHCR、Quay、GCR、MCR、registry.k8s.io、ECR Public、GitLab；也可以填自定义地址和内网 `http://` 仓库。
- **搜索与直输**：Docker Hub / Quay 支持关键词搜索；其他仓库直接输入 `owner/repo` 或完整镜像地址。
- **私有仓库认证**：用户名 + 密码 / PAT / GitHub、GitLab 等访问令牌，也支持直接填 Bearer Token。
- **多架构**：下载时选择 `linux/amd64`、`linux/arm64` 等平台，服务端从 manifest index 中挑对应镜像。
- **完整性校验**：校验每个 blob 的 sha256，以及解压后层的 diffID 是否与镜像配置一致。
- **网络代理**：HTTP / HTTPS / SOCKS5 / SOCKS5H，支持 `NO_PROXY` 与 localhost 直连，界面里可配置和测试。
- **下载任务**：后台任务 + 进度轮询，最多 4 个并发；临时文件到期自动清理。

## 快速开始

要求 Python 3.10+。

```bash
cd image-pier
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```

打开 <http://127.0.0.1:8765>。

```bash
# 自定义监听地址和端口
.venv/bin/python run.py --host 127.0.0.1 --port 8765

# 开发模式
.venv/bin/python run.py --reload
```

默认只监听 `127.0.0.1`。如果要让局域网访问，先看下面的“安全”一节。

## Docker 镜像

GitHub Actions 在推送 `v*` tag 时构建 `linux/amd64` / `linux/arm64` 多架构镜像，并推送到 GitHub Container Registry。

```bash
docker pull ghcr.io/hhqyb/image-pier:v1.00

docker run -d --name image-pier \
  -p 8765:8765 \
  -v image-pier-state:/app/state \
  ghcr.io/hhqyb/image-pier:v1.00
```

打开 <http://127.0.0.1:8765>。状态目录挂载到命名卷 `image-pier-state`，代理设置会保留。

- 容器内应用以 UID `10001` 运行，监听 `0.0.0.0:8765`。
- Docker 容器里访问宿主机代理：macOS / Windows 用 `http://host.docker.internal:7890`；Linux 用宿主机局域网地址或 `--network host`。也可以启动后在页面右上角配置代理。
- 本地构建：`docker build -t image-pier:v1.00 .`
- Compose：`docker compose up -d`；加 `--build` 强制本地构建。

```bash
# 代理示例（macOS / Windows Docker Desktop）
docker run -d --name image-pier \
  -p 8765:8765 \
  -v image-pier-state:/app/state \
  -e HTTPS_PROXY=http://host.docker.internal:7890 \
  ghcr.io/hhqyb/image-pier:v1.00
```

## 使用

1. 选择仓库，输入关键词或镜像地址。
   - Docker Hub：`nginx`、`postgres:16`
   - GHCR：`owner/repo` 或 `ghcr.io/owner/repo:tag`
   - 任意内网仓库：选“自定义 Registry”，填 `registry.example.com` 或 `http://10.0.0.5:5000`，查询框填 `team/app:dev`
2. 私有仓库点“私有仓库认证”填写凭据。凭据只随请求发送到本机服务，任务结束后丢弃。
3. 选 tag、选平台，点“下载镜像 tar”。
4. 下载完成后：

```bash
docker load -i nginx_latest.tar
docker images
```

Podman：

```bash
podman load -i nginx_latest.tar
```

下载的 tar 中每层是未压缩的 `layer.tar`，所以文件通常比 Registry 上的压缩镜像大；这是 `docker save` 兼容格式的正常现象。

## 网络代理

国内部署建议先配代理，否则 Docker Hub、GHCR、Quay 和 blob CDN 都可能连不上。

### 在界面里配置

点右上角“网络代理”：

- 代理地址：`http://127.0.0.1:7890`（Clash / Mihomo 常见端口）、`socks5://127.0.0.1:1080`、`https://proxy.example.com:8443`
- 代理地址可以带认证：`http://user:pass@host:port`
- “不走代理”：逗号分隔，支持域名、域名后缀、IP、CIDR 和端口
  - `localhost,127.0.0.1,.internal,192.168.0.0/16,example.org:8443`
- “测试连接”会通过当前输入请求 Docker Hub
- 保存后如果当前没有下载任务，会立即切换到新代理；如果有任务进行中，会写入配置并提示重启服务后生效

`localhost`、`127.0.0.0/8`、`::1` 无论是否配置 `NO_PROXY` 都直连。

### 配置文件

界面保存到 `state/settings.json`（目录 700，文件 600）：

```json
{
  "proxy_url": "http://127.0.0.1:7890",
  "no_proxy": "localhost,127.0.0.1,.internal,10.0.0.0/8"
}
```

`proxy_url` 为空字符串表示显式禁用代理。变更后重启服务生效。

### 环境变量

设置的优先级：

1. `state/settings.json`（存在 `proxy_url` 字段时）
2. 环境变量
3. 不配置 = 直连

环境变量读取顺序：

- 代理：`IMAGE_PIER_PROXY` → `HTTPS_PROXY` / `https_proxy` → `ALL_PROXY` / `all_proxy` → `HTTP_PROXY` / `http_proxy`
- 直连列表：`IMAGE_PIER_NO_PROXY` → `NO_PROXY` / `no_proxy`

状态目录也可以用 `IMAGE_PIER_STATE_DIR` 覆盖：

```bash
IMAGE_PIER_PROXY=socks5://127.0.0.1:1080 \
IMAGE_PIER_NO_PROXY=localhost,10.0.0.0/8 \
IMAGE_PIER_STATE_DIR=/var/lib/image-pier \
.venv/bin/python run.py --host 0.0.0.0
```

HTTP 代理需要支持 HTTPS 的 `CONNECT` 方法。SOCKS 依赖 `socksio`，已经包含在 `requirements.txt` 的 `httpx[socks]` 里。

## 支持范围

| 仓库 | 关键词搜索 | 说明 |
| --- | --- | --- |
| Docker Hub | 是 | tags 带更新时间、大小、平台信息 |
| Quay.io | 是 | 匿名公开搜索 |
| GHCR | 否 | 直接输仓库路径，私有仓库填 PAT |
| GCR | 否 | 直接输仓库路径 |
| MCR | 否 | 直接输仓库路径 |
| registry.k8s.io | 否 | 自动跟随后端 Artifact Registry 重定向 |
| Amazon ECR Public | 否 | 直接输仓库路径 |
| GitLab Registry | 否 | 直接输仓库路径，Token 可作为密码 |
| 自定义 | 视仓库而定 | 标准 Registry V2；支持内网 HTTP |

限制：

- 只支持 Docker schema 2 / OCI manifest，不支持已淘汰的 schema 1。
- 下载按单个平台打包；单架构镜像会忽略平台选择。
- Windows 镜像可以下载，但在 Linux 上无法运行；带外部 URL 的 foreign layer 会尝试从 URL 拉取。
- 大镜像需要足够的临时磁盘空间：未压缩层 + 最终 tar，峰值大约是镜像未压缩大小的两倍。
- Docker Hub 匿名 API 有频率限制，触发后会提示稍后重试。
- 服务重启后，进行中的任务和已生成的下载链接会失效。

## 工作方式

1. 解析镜像引用，按仓库地址取 token（如需要）。
2. 拉取 manifest / manifest index，选择平台。
3. 拉取配置 JSON 和每一层 blob。
4. 校验 blob sha256；解压 gzip / zstd 层；校验解压后的 diffID 与配置里的 `rootfs.diff_ids` 一致。
5. 生成 `manifest.json`、配置 JSON、`layer-xxx/layer.tar`，打成 tar。
6. 浏览器通过 `/api/downloads/{id}/file` 下载，临时目录在过期后清理。

生成的 tar 结构：

```text
manifest.json
<config-digest>.json
layer-000/layer.tar
layer-001/layer.tar
...
```

## API

如果不通过界面，也可以直接调接口：

```text
GET    /api/health
GET    /api/registries
POST   /api/search              {registry, query, page, auth?}
POST   /api/tags                {registry, repo, page, auth?}
POST   /api/downloads           {registry, repo, reference, platform, auth?}
GET    /api/downloads/{id}
GET    /api/downloads/{id}/file
DELETE /api/downloads/{id}
GET    /api/settings
PUT    /api/settings            {proxy_url, no_proxy}
POST   /api/settings/test       {proxy_url, no_proxy}
```

`auth` 结构：`{"username": "...", "password": "...", "token": "..."}`。`token` 优先级最高，作为 Bearer Token 使用；GitHub / GitLab 这类用 PAT 的仓库通常填用户名 + PAT 作为密码。

## 安全

- 默认只监听 `127.0.0.1`，没有内置登录。**不要把服务直接暴露到公网**；需要远程访问时放在反向代理和认证后面。
- “任意 Registry”意味着服务能访问你指定的任意地址（包括内网）。这是功能，也是 SSRF 风险；只给可信用户使用。
- Registry 凭据只存在于内存中的下载任务/请求里，不写入磁盘，不记录日志。
- 代理地址可能包含用户名密码，会存到 `state/settings.json`（600），并会返回给本机界面显示。不要在不可信环境暴露服务。
- 下载链接是随机 ID，但在有效期内知道链接即可下载；默认保留 2 小时。

## 开发与测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

项目结构：

```text
image-pier/
├── app/
│   ├── main.py       # FastAPI 路由、任务创建、设置接口
│   ├── registry.py   # 通用 Registry 客户端、搜索、tags、manifest
│   ├── archive.py    # 层下载、解压、digest/diffID 校验、tar 打包
│   ├── jobs.py       # 下载任务与进度
│   └── proxy.py      # 代理路由、NO_PROXY、配置持久化
├── static/
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── tests/
├── .github/workflows/image.yml  # tag 触发多架构镜像构建
├── Dockerfile
├── docker-compose.yml
├── run.py
└── requirements.txt
```

## 依赖说明

- `fastapi` / `uvicorn`：HTTP 服务和静态页面
- `httpx[socks]`：Registry API 客户端，含 SOCKS 代理支持
- `zstandard`（仅 Python < 3.14）：解压 OCI zstd 层；Python 3.14+ 使用内置 `compression.zstd`
