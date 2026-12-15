<div align="center">
  <img src="webapp/brand.svg" width="84" height="84" alt="VideoHot Logo" />
  <h1>VideoHot</h1>
  <p><strong>本地优先的跨平台（Windows / macOS）短视频对标、热点增速雷达、离线口播转写与 Obsidian 知识沉淀工作台</strong></p>

  <p>
    <a href="https://github.com/konlu/VideoHot/releases/latest">
      <img src="https://img.shields.io/github/v/release/konlu/VideoHot?style=flat-square&color=FF584C&label=Download" alt="Latest Release" />
    </a>
    <a href="https://github.com/konlu/VideoHot/actions/workflows/ci.yml">
      <img src="https://img.shields.io/github/actions/workflow/status/konlu/VideoHot/ci.yml?style=flat-square&label=CI" alt="CI Status" />
    </a>
    <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS-0EA5E9?style=flat-square" alt="Windows x64 / macOS" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/License-MIT-22C55E?style=flat-square" alt="MIT License" />
    </a>
  </p>

  <p>
    <strong>简体中文</strong> · <a href="README.en.md">English</a> · <a href="https://github.com/konlu/VideoHot/releases/latest">下载最新版安装包 (.exe)</a>
  </p>
</div>

---

## 界面预览

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/01-accounts.png" alt="对标账号工作台" />
      <br /><sub>对标账号与跨账号全文检索工作台</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/02-radar-dark.png" alt="雷达与发现（深色模式）" />
      <br /><sub>雷达与发现：24h / 7天起量增速与破圈黑马（深色）</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/03-radar-light.png" alt="雷达与发现（日间模式）" />
      <br /><sub>原生一体化顶栏 + 日间 / 夜间双主题适配</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/04-collector.png" alt="单条链接批量采集" />
      <br /><sub>单条链接采集：抖音 / B站 / YouTube 一键提取口播</sub>
    </td>
  </tr>
</table>

---

## 核心特性

- **原生桌面客户端（Windows / macOS）**：
  - Windows：基于 Edge WebView2（`pywebview`）+ 系统托盘（`pystray`），无浏览器地址栏与控制台黑框；关闭窗口自动最小化到托盘，后台定时巡检与转写队列不中断。
  - macOS：基于 WKWebView（`pywebview`）的原生标题栏窗口（红黄绿灯 + 原生拖拽/缩放），界面自动隐藏 Windows 专属按钮与缩放手柄；关闭窗口即正常退出。抖音 / B站 / YouTube 采集、微信视频号同步、雷达、本地转写与 AI 分析在 macOS 上同样可用；视频号助手在 macOS 上使用内置的 [wx_channels_download](https://github.com/ltaoo/wx_channels_download) 引擎，首次启动需输入一次管理员密码授权。
- **对标账号与分类管理**：支持抖音与微信视频号创作者追踪，提供账号分类增删改合并、批量调整分类、星标置顶、全文检索（发布文案 / 口播逐字稿 / AI 分析）与变现排期画像。
- **雷达与发现（增速 & 自动盯盘）**：基于本地历史快照对比 24 小时 / 7 天点赞增速与超平时爆发倍数，支持按账号分类筛选、分赛道分组与左侧快速定位条，可开启无人值守定时盯盘。
- **本地离线口播转写 + AI 带货识别 & 同音错字校对**：
  - 内置常驻本地离线语音引擎（`@marswave/coli` · SenseVoice Small INT8 + Silero VAD），断网也能转写，无云端转写按量费用。
  - 支持接入任意 OpenAI 兼容大模型（DeepSeek / OpenAI / 豆包 / 通义千问等），识别带货线索的同时可选对口播同音错别字进行上下文温和纠偏（保留原话口吻、不改写内容）。
  - 统一抽屉式文案阅读器支持**一键复制文案**与**一键导出 Obsidian Markdown**。
- **单条链接采集**：直接粘贴抖音、B站、YouTube 分享文案或链接列表，批量下载并提取口播逐字稿，可自定义本地音视频留存目录并一键清理原片释放磁盘。
- **数据完全本地化与隔离**：安装版用户数据库、设置、Cookie、缓存独立存放在 `%APPDATA%\VideoHot\`（macOS 为 `~/Library/Application Support/VideoHot/`），便携版存放在同级 `data/` 目录；软件覆盖升级不丢数据，不上传任何账号信息与密钥到云端。
- **内置本地 MCP Server**：通过 `mcp_server.py` 将本地对标库、逐字稿与起量雷达暴露给 Claude Code / Cursor / Antigravity 等 AI Agent 直接检索分析。

---

## 快速开始（Windows 用户直接下载 `.exe`）

前往 **[GitHub Releases](https://github.com/konlu/VideoHot/releases/latest)** 下载最新版本：

1. **安装版（推荐）**：下载单个 `VideoHot-vX.Y.Z-Setup.exe`
   - 双击一路「下一步」安装，自动创建桌面快捷方式（免管理员权限，支持正规卸载与新版覆盖升级）。
   - 已内置 Python 桌面端、Node.js、FFmpeg、本地离线语音模型（SenseVoice + Silero VAD）与视频号助手 `wx_channel`，无需自己配置开发环境。
2. **绿色便携版**：下载 `VideoHot-vX.Y.Z-Portable-win64.zip`
   - 解压后双击 `VideoHot.exe` 即可运行，数据独立保存在同级 `data/` 文件夹。

### macOS 用户

macOS 版同样支持源码运行与 `.app` 打包（本仓库尚未附带预编译的 macOS 安装包）：

```bash
git clone https://github.com/konlu/VideoHot.git
cd VideoHot

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-desktop.txt
python desktop_app.py
```

打包成 `VideoHot.app` 见下方「本地打包」的 `packaging/build_mac.sh`。

macOS 上「微信视频号」同步同样可用：应用内置了跨平台开源视频号引擎 [wx_channels_download](https://github.com/ltaoo/wx_channels_download)（MIT，`tools/wx_mac/wx_video_download`，官方提供 Apple Silicon 构建）。首次使用请登录电脑微信，在「连接与设置 → 视频号」点「检查视频号连接」，在系统弹窗中输入管理员密码授权（引擎需要临时信任本地证书并把系统代理指向本机助手，助手退出时会自动恢复代理）；在微信里打开并保持「视频号」窗口开启即可同步、搜索与转写。源码运行时若引擎不随仓库分发，可设置 `VCA_WX_MAC_HELPER=/path/to/wx_video_download` 指定。

### 首次使用按需配置（全部在软件内「连接与设置」完成）

| 功能 | 是否内置 / 获取方式 | 说明 |
| --- | --- | --- |
| 桌面端 / Node / FFmpeg / 本地 ASR 框架 | **已内置于安装包** | 打开即用，无需手工安装 |
| 离线语音模型（SenseVoice + VAD，约 230 MB） | **已内置于安装包** | 安装即完整离线可用，首条视频无需联网下载模型 |
| 抖音主页同步 | 软件内填写你的抖音 Cookie | 仅保存在本机 SQLite，不回显、不上传 |
| 微信视频号同步（Windows / macOS） | 搭配本地微信 PC 端；Windows 内置视频号助手 [wx_channel](https://github.com/nobiyou/wx_channel)，macOS 内置 [wx_channels_download](https://github.com/ltaoo/wx_channels_download) | 首次使用需允许管理员权限（macOS 会弹出密码授权框），然后在微信里打开「视频号」窗口即可连接 |
| AI 带货识别 & 同音错字校对 | 软件内填写任意 OpenAI 兼容 API Key | 不配 Key 也可正常使用全部本地转写与雷达功能 |

---

## 接入 AI Agent（本地 MCP Server）

支持在 Claude Desktop / Cursor / Claude Code / Antigravity 等 MCP 客户端中直接查询本地对标库、逐字稿与起量雷达。打开软件「连接与设置 → 本地 MCP Server」可**一键复制**当前环境可直接运行的配置：

- **Windows 安装版 / 便携版（无需安装 Python）**：直接由 `VideoHot.exe --mcp` 提供 stdio 服务：
```json
{
  "mcpServers": {
    "video-copy-analyzer": {
      "command": "C:\\Users\\<YourName>\\AppData\\Local\\Programs\\VideoHot\\VideoHot.exe",
      "args": ["--mcp"]
    }
  }
}
```
- **源码运行模式**：
```json
{
  "mcpServers": {
    "video-copy-analyzer": {
      "command": "python",
      "args": ["<path-to-repo>/mcp_server.py"]
    }
  }
}
```
- **macOS 打包版**：`command` 填 `/Applications/VideoHot.app/Contents/MacOS/VideoHot`，`args` 为 `["--mcp"]`。

---

## 开发者指南：源码运行与打包

### 1. 环境准备与源码启动

要求：Windows 10/11 (x64) 或 macOS 11+、Python 3.11+、Node.js 20+、FFmpeg。

```powershell
git clone https://github.com/konlu/VideoHot.git
cd VideoHot

pip install -r requirements-desktop.txt
python desktop_app.py
```

如需以传统浏览器模式或纯后端服务启动：

```powershell
python desktop_app.py --browser
# 或直接启动 Flask 服务
python webapp/server.py
```

### 2. 运行测试与隐私干净度审计

```powershell
# 提交前检查仓库内是否存在密钥、Cookie、个人路径或数据库残留
python packaging/audit_clean.py

# 运行核心单元与前端测试
python webapp/test_accounts.py
python webapp/test_phase2_crud_smart.py
python webapp/test_intel_and_mcp.py
python webapp/test_collector_asr.py
node --test webapp/test_submission.cjs
```

### 3. 本地打包桌面端与安装器

```powershell
# 标准构建（输出 dist\VideoHot\VideoHot.exe、Portable ZIP，若本机已装 Inno Setup 6 则同步生成 Setup.exe）
.\packaging\build_exe.ps1

# 如需将本机 ~/.coli/models 离线语音模型一并打进包
.\packaging\build_exe.ps1 -IncludeModels
```

macOS（输出 `dist/VideoHot.app` 与 `release/VideoHot-v<ver>-macOS-<arch>.zip`，可选 `--dmg`）：

```bash
./packaging/build_mac.sh                  # 标准构建（ad-hoc 签名）
./packaging/build_mac.sh --include-models # 连同 ~/.coli/models 离线语音模型一起打包
./packaging/build_mac.sh --dmg            # 额外生成 .dmg 安装镜像
```

### 4. GitHub Actions 自动发版

推送 `v*` 标签即可触发 `.github/workflows/release.yml`，自动在 `windows-latest` 上完成审计、测试、打包并发布 `Setup.exe`、`Portable-win64.zip` 与 `SHA256SUMS.txt` 到 GitHub Releases：

```bash
git tag v1.0.0
git push origin v1.0.0
```

---

## 项目目录结构

```text
VideoHot/
├── desktop_app.py              # 跨平台原生桌面入口（Windows WebView2+托盘 / macOS WKWebView）
├── main.py                     # 单条链接采集 CLI 入口
├── vca_batch.py                # 批量提取处理核心
├── mcp_server.py               # 本地 MCP Server（供 AI Agent 调用）
├── setup_env.py                # 命令行一键环境检测与补齐脚本
├── webapp/                     # 本地后端 API、SQLite 存储、雷达调度与前端界面
│   ├── server.py               # Flask 服务与 SSE 采集流
│   ├── accounts.py             # 对标账号库、分类管理、作品同步与分析队列
│   ├── analytics.py            # 历史快照增速与破圈黑马算法
│   ├── radar_scheduler.py      # 后台无人值守定时盯盘调度器
│   ├── local_asr.py            # 本地离线语音转写（SenseVoice + Silero VAD）
│   ├── commerce_ai.py          # AI 带货线索识别与上下文同音错字校对
│   ├── media_store.py          # 本地音视频留存目录管理与一键清理
│   ├── workspace.html / .css   # 桌面一体化工作台界面（深/浅双主题）
│   └── js/                     # 模块化前端逻辑（雷达、采集、体检等）
├── scripts/                    # 平台抓取、字幕解析与转写辅助脚本
├── tools/local-asr/            # 本地离线 ASR CLI 依赖声明
├── packaging/                  # PyInstaller 打包配置、Inno Setup 脚本与隐私审计工具
├── docs/images/                # README 展示截图
└── .github/workflows/          # GitHub Actions 持续集成与自动发版工作流
```

---

## 开源协议与免责声明

- 本项目基于 **[MIT License](LICENSE)** 开源；第三方依赖与组件许可说明见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
- 本工具仅供创作者进行个人内容研究、学习与知识整理，请遵守各内容平台的使用条款与相关法律法规。
