# 镜像码头（Image Pier）

[![build-image](https://github.com/hhqyb/image-pier/actions/workflows/image.yml/badge.svg)](https://github.com/hhqyb/image-pier/actions/workflows/image.yml)

从任意 Docker / OCI Registry 搜索、选择镜像，服务端解析 manifest、逐层校验，再打包成 `docker load` 能直接吃的 tar，浏览器下载到本地。

不需要本机安装 Docker，下载链路只走 Registry HTTP API。当前版本：`v1.03`。

## 功能

- **登录验证**：首次访问设置管理员账号；未登录时所有 API、下载接口和应用页面都不可用。
- **任意 Registry V2**：内置 Docker Hub、GHCR、Quay、GCR、MCR、registry.k8s.io、ECR Public、GitLab；也可以填自定义地址和内网 `http://` 仓库。
- **搜索与直输**：Docker Hub / Quay 支持关键词搜索；其他仓库直接输入 `owner/repo` 或完整镜像地址。
- **私有仓库认证**：用户名 + 密码 / PAT / GitHub、GitLab 等访问令牌，也支持直接填 Bearer Token。
- **多架构**：下载时选择 `linux/amd64`、`linux/arm64` 等平台，服务端从 manifest index 中挑对应镜像。
- **完整性校验**：校验每个 blob 的 sha256，以及解压后层的 diffID 是否与镜像配置一致。
- **网络代理**：HTTP / HTTPS / SOCKS5 / SOCKS5H，支持 `NO_PROXY` 与 localhost 直连，界面里可配置和测试。
- **镜像加速**：按仓库配置第三方 Registry 加速源，下载优先走加速地址，失败自动回源；加速请求不携带 Registry 凭据。
- **下载任务**：后台任务 + 进度轮询，最多 4 个并发；临时文件到期自动清理。

## 快速开始

要求 Python 3.10+。

```bash
cd image-pier
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```

打开 <http://127.0.0.1:8765>，第一次会跳到 `/login`，先设置管理员账号，然后再登录。

```bash
# 自定义监听地址和端口
.venv/bin/python run.py --host 127.0.0.1 --port 8765

# 开发模式
.venv/bin/python run.py --reload
```

默认只监听 `127.0.0.1`。如果要让局域网访问，先看下面的“登录与账号”和“安全”两节。

## Docker 镜像

GitHub Actions 在推送 `v*` tag 时构建 `linux/amd64` / `linux/arm64` 多架构镜像，并推送到 GitHub Container Registry。

```bash
docker pull ghcr.io/hhqyb/image-pier:v1.03

docker run -d --name image-pier \
  -p 8765:8765 \
  -v image-pier-state:/app/state \
  ghcr.io/hhqyb/image-pier:v1.03
```

打开 <http://127.0.0.1:8765>，第一次访问会进入管理员账号设置。状态目录挂载到命名卷 `image-pier-state`，管理员账号、会话密钥和代理设置都会保留。

- 容器内应用以 UID `10001` 运行，监听 `0.0.0.0:8765`。
- Docker 容器里访问宿主机代理：macOS / Windows 用 `http://host.docker.internal:7890`；Linux 用宿主机局域网地址或 `--network host`。也可以启动后在页面右上角配置代理。
- 本地构建：`docker build -t image-pier:v1.03 .`
- Compose：`docker compose up -d`；加 `--build` 强制本地构建。Compose 支持通过 `IMAGE_PIER_PASSWORD` 等环境变量注入账号。
- 注意：`v1.00` 镜像是加入登录验证之前的版本，公网使用请用 `v1.03` 或更新版本。

```bash
# 代理示例（macOS / Windows Docker Desktop）
docker run -d --name image-pier \
  -p 8765:8765 \
  -v image-pier-state:/app/state \
  -e HTTPS_PROXY=http://host.docker.internal:7890 \
  ghcr.io/hhqyb/image-pier:v1.03
```

## 登录与账号

首次访问 `/login` 会显示“首次运行：设置管理员”表单。设置完成后该接口返回 409，不能再重复初始化。

- 账号密码只以 **PBKDF2-HMAC-SHA256** 哈希形式保存在 `state/auth.json`（目录 700，文件 600），不保存明文。
- 登录成功后写入签名会话 Cookie：`HttpOnly`、`SameSite=Lax`、默认 7 天；会话密钥保存在 `state/session-secret`。
- 未登录时：`/` 跳转到 `/login`，所有 `/api/*`（除健康检查和认证接口）返回 401，静态应用 JS 也受保护。
- 同一 IP 连续失败 8 次后限速 60 秒；登录接口返回 429 和 `Retry-After`。
- 退出登录会清除 Cookie 并回到 `/login`。
- 忘记密码：删除 `state/auth.json` 和 `state/session-secret`，重启服务后重新初始化；如果使用环境变量账号，改环境变量即可。

也可以用环境变量直接指定管理员，跳过首次设置：

```bash
IMAGE_PIER_USERNAME=admin \
IMAGE_PIER_PASSWORD='use-a-strong-password' \
.venv/bin/python run.py
```

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `IMAGE_PIER_USERNAME` | `admin` | 管理员用户名；只有设置了密码时才生效 |
| `IMAGE_PIER_PASSWORD` | 空 | 管理员密码，至少 8 位；设置后禁用首次设置，并覆盖 `state/auth.json` |
| `IMAGE_PIER_SESSION_TTL` | `604800` | 会话有效期秒数，范围 300–2592000 |
| `IMAGE_PIER_SESSION_SECRET` | 自动生成 | 固定会话签名密钥，多实例部署时可以共用 |
| `IMAGE_PIER_COOKIE_SECURE` | `0` | 通过 HTTPS 暴露时设为 `1`，Cookie 加 `Secure` |

Docker 里可以通过 state 卷持久化账号，也可以这样直接注入：

```bash
docker run -d --name image-pier \
  -p 8765:8765 \
  -v image-pier-state:/app/state \
  -e IMAGE_PIER_USERNAME=admin \
  -e IMAGE_PIER_PASSWORD='use-a-strong-password' \
  ghcr.io/hhqyb/image-pier:v1.03
```

**首次设置接口在配置完成前是开放的**。如果要在公网暴露，先在本机完成初始化，或者直接用 `IMAGE_PIER_PASSWORD` 环境变量启动，再开放端口。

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

## 镜像加速

国内拉取 Docker Hub / GHCR 慢时，可以在右上角“镜像加速”里按仓库配置加速源。下载时会优先走加速地址；manifest、配置或层请求失败会自动回源到原仓库，不会因为加速源挂掉导致整单失败。

- 内置常用加速源：DaoCloud、1ms.run、rat.dev、1Panel（仅中国大陆）、南京大学 GHCR / Quay 镜像
- 规则按仓库匹配，例如 `docker.io → https://docker.m.daocloud.io`、`ghcr.io → https://ghcr.nju.edu.cn`
- 加速请求只使用匿名凭据，**不会把 Registry 用户名密码发给加速源**；私有镜像认证失败会自动回源
- 搜索和标签仍走原仓库；加速只影响 manifest、配置和镜像层下载
- 修改规则后新任务立即生效，进行中的任务不受影响
- 加速源是第三方服务，可用性和信任风险自行评估；下载层仍会校验 sha256 和 diffID
- 规则保存在 `state/accelerator.json`（600）：

```json
{
  "version": 1,
  "enabled": true,
  "rules": [
    {"registry": "docker.io", "mirror": "https://docker.m.daocloud.io"},
    {"registry": "ghcr.io", "mirror": "https://ghcr.nju.edu.cn"}
  ]
}
```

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
GET    /api/health                  # 公开，供容器健康检查
GET    /api/auth/status             # 公开，返回登录/首次设置状态
POST   /api/auth/login              {username, password}
POST   /api/auth/setup              {username, password}
POST   /api/auth/logout
GET    /api/registries
POST   /api/search                  {registry, query, page, auth?}
POST   /api/tags                    {registry, repo, page, auth?}
POST   /api/downloads               {registry, repo, reference, platform, auth?}
GET    /api/downloads/{id}
GET    /api/downloads/{id}/file
DELETE /api/downloads/{id}
GET    /api/settings
PUT    /api/settings                {proxy_url, no_proxy}
POST   /api/settings/test           {proxy_url, no_proxy}
GET    /api/accelerator
PUT    /api/accelerator             {enabled, rules}
POST   /api/accelerator/test        {registry, mirror}
```

除 `/api/health` 和 `/api/auth/*` 外，所有接口都需要登录会话 Cookie。命令行调用可以先登录：

```bash
# 首次设置（未初始化时）
curl -c cookies.txt -X POST http://127.0.0.1:8765/api/auth/setup \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"use-a-strong-password"}'

# 登录
curl -c cookies.txt -X POST http://127.0.0.1:8765/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"use-a-strong-password"}'

# 之后请求带上 Cookie
curl -b cookies.txt http://127.0.0.1:8765/api/settings
```

镜像仓库凭据的 `auth` 结构是 `{"username": "...", "password": "...", "token": "..."}`，和登录账号不是一回事。`token` 优先级最高，作为 Bearer Token 使用；GitHub / GitLab 这类用 PAT 的仓库通常填用户名 + PAT 作为密码。

## 安全

- 现在有内置登录，但默认只监听 `127.0.0.1`；要暴露到公网，仍然建议放在 HTTPS 反向代理后面，并设置 `IMAGE_PIER_COOKIE_SECURE=1`。
- 首次设置接口在账号创建前是开放的；先在本机初始化，或直接用 `IMAGE_PIER_PASSWORD` 环境变量启动，再开放端口。
- 账号密码只保存 PBKDF2 哈希；会话是 HMAC 签名 Cookie，默认 7 天，退出登录只清 Cookie，不维护服务端会话表。
- 登录失败按 IP 限速：连续 8 次失败后锁 60 秒；会话密钥文件 `state/session-secret` 丢失后所有旧会话失效。
- 通过环境变量改密码会改变会话版本，旧 Cookie 自动失效；通过界面改密码暂未提供，删除 `state/auth.json` 后重启重新初始化。
- “任意 Registry”意味着服务能访问你指定的任意地址（包括内网）。这是功能，也是 SSRF 风险；只给可信用户使用。
- Registry 凭据只存在于内存中的下载任务/请求里，不写入磁盘，不记录日志。
- 代理地址可能包含用户名密码，会存到 `state/settings.json`（600），并会返回给本机界面显示。
- 下载链接是随机 ID，但在有效期内知道链接即可下载；默认保留 2 小时。未登录无法访问下载接口。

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
│   ├── proxy.py      # 代理路由、NO_PROXY、配置持久化
│   ├── accelerator.py # 镜像加速规则、回源客户端、加速源测试
│   └── auth.py       # 管理员账号、PBKDF2、签名会话、登录限速
├── static/
│   ├── index.html
│   ├── login.html
│   ├── styles.css
│   ├── app.js
│   └── login.js
├── tests/
│   ├── test_accelerator.py
│   ├── test_auth.py
│   ├── test_proxy.py
│   └── test_registry.py
├── .github/workflows/image.yml  # tag 触发多架构镜像构建
├── Dockerfile
├── docker-compose.yml
├── run.py
└── requirements.txt
```

## 版本

- **v1.03**：新增镜像加速；支持按仓库配置第三方 Registry 加速源，下载失败自动回源，加速请求不携带 Registry 凭据。
- **v1.02**：修复登录页和首次设置卡片复用 `auth-panel` 三列网格导致的布局挤压；登录表单恢复单列铺满，宽屏显示更正常。
- **v1.01**：新增登录验证、首次管理员设置、签名会话 Cookie、登录限速；所有 API 和下载接口默认需要登录，镜像同步发布到 GHCR。
- **v1.00**：首个版本，支持任意 Registry、代理和 `docker load` tar 打包；**没有登录验证，公网不要使用**。

## 依赖说明

- `fastapi` / `uvicorn`：HTTP 服务和静态页面
- `httpx[socks]`：Registry API 客户端，含 SOCKS 代理支持
- `zstandard`（仅 Python < 3.14）：解压 OCI zstd 层；Python 3.14+ 使用内置 `compression.zstd`
- 登录认证使用标准库 `hashlib.pbkdf2_hmac`、`hmac`、`secrets`，没有额外依赖
