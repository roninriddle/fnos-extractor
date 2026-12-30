# FNOS 批量文件处理工具

🚀 生产级批量文件处理工具 - 支持 Web UI、密码破解、多卷文件、智能解压与批量重命名

**正式镜像**: `docker pull roninriddle/fnos-extractor:latest`

---

## ✨ 核心特性

### 🔍 智能扫描
- **递归扫描** - 支持扫描所有子目录或仅当前目录
- **双模式扫描** - 支持仅扫描压缩包，或扫描目录下所有文件
- **自动检测** - 智能判断压缩包加密状态（7z/ZIP/RAR）
- **高性能缓存** - 使用文件签名缓存，避免重复检测

### 📦 全格式支持

**多卷压缩包**:
- `.part1.7z` / `.part1.rar` (分卷格式)
- `.001`, `.002`, `.003` (通用多卷)
- `.Z01`, `.Z02` (WinRAR标准)
- `.r00`, `.r01` (RAR经典)

**标准格式**: `.7z`, `.rar`, `.zip`

**TAR系列**: `.tar`, `.tar.gz/.tgz`, `.tar.bz2/.tbz2`, `.tar.xz/.txz`, `.tar.zst`

**单独压缩**: `.gz`, `.bz2`, `.xz`, `.lzma`, `.zst`

**其他格式**: `.cab` (Windows Cabinet), `.iso` (光盘镜像)

### 🔐 密码管理
- **密码词典** - 支持自定义密码词典，短超时尝试并在必要时自动切换完整解压超时
- **智能缓存** - 自动记忆成功密码，后续快速解压
- **在线编辑** - Web UI 实时编辑密码词典

### 🎛️ 解压控制
- **三种模式** - 当前文件夹 / 同名文件夹 / 指定目录
- **智能并发** - 支持1-32个文件同时解压，运行中调整实时生效
- **自动删除** - 默认关闭。开启后，整批成功才会逐包核对源文件与实际输出。多卷包和无法校验的包会保留，完成窗口逐项显示结果。
- **流程控制** - 暂停/继续/停止操作

### ✏️ 批量重命名
- 勾选文件夹或文件，进入「批量重命名」逐项预览，再确认执行。点击文件夹名称仍可进入目录。
- 文件夹按完整名称处理，选「仅扩展名」时保持不变。只选文件夹不会改动其中的文件名，若同时选择子文件则先改子文件。
- **批量增加** - 支持在文件名前后统一追加内容
- **批量替换** - 支持按文件名、完整文件名或扩展名执行替换

### 🌐 现代化 Web UI
- **响应式设计** - 适配各种屏幕尺寸
- **实时监控** - 显示总进度、当前文件进度、完成数量
- **调试模式** - 实时日志显示与下载

---

## 🚀 快速开始

### 飞牛应用中心手动安装

使用支持签名的飞牛官方 `fnpack` 在仓库根目录执行 `./packaging/build-fpk.sh --nosign`，x86 调试包输出到 `dist/`。ARM64 可在构建时设置 `FPK_PLATFORM=arm`。

在飞牛应用中心手动安装 FPK，并用 NAS 管理员账号打开「批量解压缩」。点击「选择飞牛目录」，在飞牛选择器里授权已有文件夹，即可扫描和解压。先前授权的文件夹可从「已授权目录」选回。应用文件里的 `fnos-extractor / archives` 也可继续使用。FPK 使用系统 Python 3.11，包内包含应用的 Python 依赖和 7-Zip。

### Docker 运行（推荐）

```bash
docker pull roninriddle/fnos-extractor:latest
docker run -d \
  --name fnos-extractor \
  -p 127.0.0.1:5000:5000 \
  -v /path/to/archives:/temp \
  -v "$(pwd)/data:/data" \
  -e FNOS_MOUNT_PATH=/temp \
  -e FNOS_DATA_DIR=/data \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  roninriddle/fnos-extractor:latest

# 访问 http://localhost:5000
```

### Docker Compose

```bash
git clone https://github.com/roninriddle/fnos-extractor.git
cd fnos-extractor
docker compose up -d
```

仓库自带的 [docker-compose.yml](docker-compose.yml) 默认使用正式版 `latest` 镜像，并把宿主目录挂载到容器内 `/temp`。如需调整监听地址，可复制 `.env.example` 为 `.env` 后修改其中的配置。

### 本地开发

```bash
pip install -r requirements.txt
# Ubuntu/Debian
sudo apt-get install p7zip-full unrar-free unzip
# macOS
brew install p7zip unrar unzip

python app.py
```

本地运行时请设置 `FNOS_MOUNT_PATH`，并确保该目录不是系统根目录 `/`。

---

## 📖 使用指南

### 基本流程

1. **扫描目录** - 输入路径，选择是否递归扫描
2. **选择文件** - 单选/全选/反选
3. **配置模式** - 选择解压位置和并发数
4. **开始解压** - 实时监控进度

### 解压与源文件保护

解压前请确认目标卷支持硬链接并有足够的剩余空间。首次使用可先关闭自动删除，用一个小压缩包确认结果。

- 每个压缩包先在目标目录下的独立临时目录解压。整批暂存结束后统一核对实际输出路径，允许合并同名目录，禁止覆盖文件。目标已存在时可改用新的空目录。同批文件互相冲突时，分批选择不同目录后重试。
- 发布结果使用同一文件系统内的硬链接，随后移除临时链接。文件系统不支持硬链接、跨挂载点或权限不足时保留源包。正常退出会清理暂存目录，异常断电后可能留有 `.fnos-stage-*`，请先核对任务状态和原包再处理。
- 点击停止后等待当前批次退出。已完成的操作无法撤销。重置界面、继续或发起新批次均不会恢复已经取消的任务。部分任务失败时，其他成功任务的输出可以保留，但整批跳过自动删除。
- 每个压缩包默认最多 100,000 个条目、展开 512 GiB，目标盘预留 256 MiB。可分别通过正整数环境变量 `FNOS_MAX_ENTRIES`、`FNOS_MAX_EXPANDED_BYTES`、`FNOS_MIN_FREE_BYTES` 调整，后两项单位为字节。先按清单检查，再检查实际暂存结果。运行期检查有采样间隔，需要严格磁盘上限时还应使用文件系统配额。

### 密码管理

- **优先级** - 缓存密码 > 词典密码
- **编辑** - 点击设置 → 密码管理 → 在线编辑
- **格式** - 每行一个密码，UTF-8编码

### API 端点

默认 Docker Compose 仅监听本机地址 `127.0.0.1`；如需让局域网设备访问，请显式调整 `FNOS_BIND_ADDRESS`，并在 NAS 或网关上限制可信来源。

- `GET /api/health` - 健康检查
- `GET /api/metrics` - 系统指标
- `POST /api/scan` - 扫描目录
- `POST /api/extract` - 开始解压
- `GET /api/status` - 解压状态

---

## 🔧 技术栈

- **后端**: Flask 3.1.2 + Python 3.11
- **前端**: HTML5 + CSS3 + JavaScript
- **容器**: Docker (多架构支持: amd64/arm64)
- **解压工具**: 7z, unrar, unzip, tar, xz, zstd

---

## 🔐 安全说明

- ⚠️ 独立 Docker 部署未提供登录验证，因此默认只监听本机；切勿在不受控网络中暴露端口
- ✅ 扫描、解压、重命名和删除路径只能位于 `FNOS_MOUNT_PATH` 内
- ✅ 密码词典和成功密码缓存使用本机自动生成的密钥加密落盘，接口只返回计数
- ✅ 解压前拒绝绝对路径、`..` 和链接型危险归档条目
- ✅ Docker 默认仅监听本机，并启用只读根文件系统、零 capabilities
- ⚠️ 请备份 `/data/passwords.key`；遗失该密钥将无法读取已有加密密码数据
- ⚠️ 自动删除功能会永久删除文件
- ✅ 建议在测试环境验证后使用

---

## 📦 版本信息

应用版本统一取自 [飞牛 manifest](packaging/fnos/manifest) 的 `version` 字段。GitHub 使用 `vX.Y.Z` 标签，Docker 镜像和飞牛 x86、ARM64 安装包使用 `X.Y.Z`。各渠道的可用版本以 [GitHub Releases](https://github.com/roninriddle/fnos-extractor/releases)、[Docker Hub](https://hub.docker.com/r/roninriddle/fnos-extractor) 和飞牛应用中心的实际发布状态为准。

---

## 🤝 贡献

- **GitHub**: https://github.com/roninriddle/fnos-extractor
- **Docker Hub**: https://hub.docker.com/r/roninriddle/fnos-extractor
- **许可**: MIT License

欢迎提交 Issue 和 Pull Request！
