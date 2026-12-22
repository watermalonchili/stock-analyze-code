# 本地打包与 Linux GPU 服务器部署

此配置面向 Linux x86_64 NVIDIA GPU 服务器。前后端镜像已在 Windows Docker Desktop 的 Linux 引擎中构建，并完成 CPU 容器启动和两股 YOLO 推理验证。服务器系统、驱动和 CUDA 运行仍待验证。

## 本机准备

PowerShell 在项目根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File deploy/prepare-bundle.ps1
```

这会复制现有模型、行情、模板元数据、截图和状态到 deploy/bundle/runtime。重复执行会更新同名文件，不清除旧文件。生成目录已排除 Git 跟踪。

安装并启动 Docker Desktop，选择 Linux containers 后，执行：

先在项目根目录复制 .env.example 为 .env 并填写密钥。该文件已排除 Git 跟踪和镜像构建。

```powershell
powershell -ExecutionPolicy Bypass -File deploy/prepare-bundle.ps1 -BuildImages
```

镜像生成在 deploy/bundle/images.tar。构建需要访问基础镜像仓库、PyPI 和 npm。后端 CUDA 11.7 / PyTorch 2.0.1 的组合按项目现有依赖设置，仍需根据服务器驱动和模型兼容性验证。目标平台为 linux/amd64，应在相同架构的 Docker 环境构建。

镜像不包含本地密钥、行情和权重。前端编译使用 /backend 前缀，Nginx 只移除该前缀。例如 /backend/api/realtime_scan 会转发到 /api/realtime_scan。

## 服务器准备

通过公司授权的 VPN、堡垒机或内网电脑访问服务器。先确认：

```bash
uname -m
cat /etc/os-release
nvidia-smi
docker --version
docker compose version
```

主机应安装 NVIDIA 驱动、Docker Engine、Compose 插件和 NVIDIA Container Toolkit，并验证 GPU 容器可访问显卡。驱动和容器运行时安装由服务器管理员按系统执行。不要覆盖服务器上已有的驱动配置。

## 上传与启动

将 deploy/bundle 整个目录上传为服务器的 /opt/stock-system。

```bash
cd /opt/stock-system
cp .env.example .env
chmod 600 .env
# 编辑 .env，填入 DEEPSEEK_API_KEY，可修改 HTTP_PORT。
docker load -i images.tar
docker compose config --quiet
docker compose up -d --no-build --pull never
docker compose ps
docker compose logs --tail=100 -f backend
```

镜像包和 bundle 中的 compose.yaml 同时使用。服务器离线启动无需上传 build 源码；应使用 --no-build --pull never。

浏览器访问 http://服务器IP:8080。只开放前端端口，后端 5000 通过容器网络访问。防火墙或安全组需要允许业务用户访问选定端口。只应部署在受控内网或已有访问控制的网关之后，当前应用没有统一登录鉴权。

后端使用 Gunicorn，一个 worker、两个线程，超时 1800 秒。不要通过增加 GPU 后端 worker 或副本数来直接扩容，因为每个进程可能加载独立模型。历史检索内部仍使用既有四进程池。

## 验收

```bash
docker compose exec backend python -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:5000/api/default_search_stock_pool').status)"
docker compose logs --tail=100 backend
```

先验证页面、模型列表、框选特征，再测 100 股，逐步扩大到 1000/5000 股。确认日志打印 CUDA 设备和资源占用。默认千股池需要 five-year-data 中有 1000 只股票文件。

## 持久化和更新

runtime 中的目录是业务数据，更新镜像前备份该目录。模型权重在 custom_modes，模型模板和元数据在 model-images，列表和框选记录在 state。训练使用的基础权重放在 weights 并由入口脚本链接至 /app。

更新时上传新的 images.tar，执行 docker load，然后 docker compose up -d --no-build --pull never。日常重启用 docker compose restart backend。

确认仅需停止本项目时可用 docker compose down。不要删除 runtime。旧的子目录 Docker Compose 文件为历史配置，此部署统一使用项目根目录 compose.yaml。

## 当前验证边界

已完成23条业务路由的验收梳理，容器完整回归68项通过、0项失败，并完成9项补充回归。真实DeepSeek调用、19个YOLO权重加载、1轮CPU训练及注册、截图和状态保存、浏览器千股五年检索均已通过。千股实测接口约75.21秒，不能代表GPU服务器或5000股性能。服务器网络、驱动兼容性和GPU大股票池验证尚未完成。详情及旧功能边界见 [VERIFICATION.md](VERIFICATION.md)。

## 本机无显卡时启动验证

CPU 覆盖配置只用于本地测试。PowerShell 在项目根目录执行：

```powershell
$env:HTTP_PORT = '18080'
$env:STOCK_ENV_FILE = (Resolve-Path .env).Path
docker compose --project-directory deploy/bundle -f deploy/bundle/compose.yaml -f deploy/compose.cpu-test.yaml -p stock-local-check up -d --no-build --pull never
```

浏览器访问 http://localhost:18080。此配置使用 Compose 的 !reset / !override 功能，需要支持这些语法的较新 Compose 插件（本机测试版本 v5.8.1）。测试完成可使用相同参数将 up 命令替换为 down 停止测试容器。服务器部署继续使用 bundle 内的 compose.yaml，不使用 CPU 覆盖配置。

若 Docker Hub 直连不可达，需要在 Docker Desktop 配置可用代理，构建命令也可以通过打包脚本 -ProxyUrl 指定代理。本机验证通过的代理地址为 http://127.0.0.1:7897，该端口需要代理程序持续运行，其他电脑应使用自己的代理配置。

## 换另一台 Windows 电脑构建

1. 安装 Git 和 Docker Desktop，启动 Docker 并确认 docker info --format '{{.OSType}}' 输出 linux。
2. 执行 git clone https://github.com/watermalonchili/stock-analyze-code.git，再进入 stock-analyze-code。
3. 执行 Copy-Item .env.example .env，编辑根目录 .env 填写 DeepSeek 密钥。密钥不写进镜像。
4. 从原电脑拷贝 deploy/bundle/runtime 整个目录到新电脑，例如 E:\stock-runtime。该目录包含五年行情、模型权重、模板元数据和状态文件。
5. 在新电脑项目根目录执行下方命令，脚本先从仓库整理文件，再用拷来的最新运行数据覆盖，最后构建和导出镜像：

```powershell
powershell -ExecutionPolicy Bypass -File deploy/prepare-bundle.ps1 -RuntimeSource "E:\stock-runtime" -BuildImages
```

完成后应有 deploy/bundle/images.tar，打包结束时会显示五年行情数量和 YOLO 模型数量。将 deploy/bundle 整个目录传至服务器，按前文启动。服务器端要另外创建 .env。

只拉 Git 也可以构建镜像，但它不包含完整运行数据。默认千股股票池、已有模型列表和已有模型使用都需要 runtime 数据齐备。另一台电脑仅负责构建镜像时无需显卡；当前 Compose 会申请 GPU，所以本地无显卡机器不要直接用这份 Compose 启动后端。
