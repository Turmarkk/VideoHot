# VideoHot · macOS 使用与构建说明

VideoHot macOS 原生客户端支持 **macOS 14 及以上**（Apple 芯片 `arm64` 与 Intel `x86_64`），完整内置 FFmpeg / FFprobe、离线语音转写模型（SenseVoice INT8 + Silero VAD）以及 **纯 Python 微信视频号连接助手**，开箱即用。

| 关于本机 | 对应安装包 |
|---|---|
| 芯片为 Apple M 系列（M1/M2/M3/M4） | `VideoHot-v<version>-macos-arm64.dmg`（或 `.zip`） |
| 处理器为 Intel | `VideoHot-v<version>-macos-x86_64.dmg`（或 `.zip`） |

---

## 1. 安装与首次启动

1. 从 [GitHub Releases](https://github.com/konlu/VideoHot/releases/latest) 下载对应芯片的 `.dmg`，打开后将 `VideoHot.app` 拖入 `Applications`（应用程序）。
2. 从「应用程序」启动 `VideoHot`。因为开源版本使用本地临时签名、未做 Apple 商业公证，首次打开如提示「无法验证开发者」或「已损坏」，先核对 `SHA256SUMS.txt`，然后在「系统设置 → 隐私与安全性」点击「仍要打开」，或在终端执行：
   ```sh
   xattr -cr /Applications/VideoHot.app
   ```
3. **窗口生命周期**：
   - 点击左上角红叉或 `⌘W` 会隐藏窗口到程序坞（Dock），后台转写、雷达巡检和视频号助手继续运行；
   - 点击 Dock 图标或选择顶部菜单「VideoHot → 显示主窗口」可恢复窗口；
   - 按 `⌘Q` 完全退出应用，并自动停止视频号助手、还原系统代理设置。

---

## 2. 连接微信视频号（3 步，开箱即用）

1. 打开 VideoHot，进入左侧 **「连接与设置 → 视频号」**；
2. 首次使用点击 **「1. 安装并信任根证书」**（会弹出 macOS 原生钥匙串 / 触控 ID 授权框）；
3. 点击 **「2. 启动视频号助手」**，然后在 Mac 版微信中点开（或关闭后重新点开）「视频号」窗口，数秒内即自动连接。

### macOS 与 Windows 视频号助手的监听机制说明

| 维度 | Windows 版 | macOS 版 |
|---|---|---|
| **底层助手** | 内置 `wx_channel.exe`（Go + SunnyNet） | `wx_channel` 官方无 macOS 二进制，本项目在 `webapp/wx_helper_macos.py` 中用纯 Python 内置兼容协议的本地助手（定向 HTTPS MITM、RFC 6455 分片 WebSocket Hub、ISAAC64 视频解密） |
| **安全与白名单** | 仅监听本机回环地址 | 仅监听 `127.0.0.1`，**仅拦截 `channels.weixin.qq.com` 与 `res.wx.qq.com`**，其余所有 HTTPS 流量透明 TCP 透传不解密 |
| **代理接管与防断网** | 随助手托管本地代理 | 仅操作当前活跃网卡：<br>• 未开第三方代理时自动使用 **PAC 定向分流**（`http://127.0.0.1:2025/proxy.pac`），99.9% 流量直连；<br>• 检测到 Clash / Shadowrocket / V2Ray 等代理时，自动**级联转发回原代理**；若原代理关闭自动回退直连不断网；<br>• 退出（`⌘Q`）或停止助手自动还原原代理；意外崩溃重启时也会自动检测并修复残留代理；设置页同时提供「仅本地监听（不改系统代理）」高级模式供手动配置 Clash 规则 |
| **证书安装** | 首次通过 UAC 安装 | 调用 `security add-trusted-cert` 弹出原生钥匙串 / 触控 ID 确认框写入登录钥匙串（非交互会话自动在终端给出 `sudo` 命令兜底） |

### 连不上视频号时的排查顺序

1. **确认视频号没有被微信 4.2+ 的原生页面接管**：微信 4.2 及以上版本默认用原生页面渲染视频号（账号的 `engineConfig.json` 中 `featureSwitch.handleFinder=true`），此时 `channels.weixin.qq.com` 网页不会加载，助手也就无法注入。请按 `⌘Q` 完全退出微信，在「连接与设置 → 视频号」点击「一键修复视频号」，再重新打开微信与视频号窗口。
2. **清掉微信内置浏览器的旧页面缓存**：如果此前打开过视频号，微信 WebView 可能缓存了修复前的旧页面，新开的视频号窗口会直接读缓存而不经过助手代理。按 `⌘Q` 完全退出微信后执行下面的命令（把缓存目录改名备份，微信重开时会自动重建），再重新打开微信与视频号：
   ```sh
   for d in ~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium/web/profiles/multitab_*/Cache/Cache_Data; do
     [ -d "$d" ] && mv "$d" "$d.bak"
   done
   ```
   确认连接恢复正常后，可以把生成的 `Cache_Data.bak` 目录删掉。
3. **看助手日志定位**：日志位于 `~/Library/Application Support/VideoHot/logs/wx_helper_macos.log`。如果出现 `CERTIFICATE_VERIFY_FAILED ... unable to get local issuer certificate`，说明打包版没有找到可用的系统根证书，请先升级到包含相关修复的版本；如果助手 Hub 的客户端数一直为 0，回到第 1、2 步检查。

---

## 3. 数据目录、MCP 与软件更新

- **本地数据目录**：通过顶部菜单「VideoHot → 打开数据目录」进入 `~/Library/Application Support/VideoHot/`（应用包 `.app` 保持只读，升级不丢数据；也支持用环境变量 `VCA_DATA_DIR` 指定独立目录）。
- **抖音主页同步**：需本机安装 Chrome 或 Edge，并在「连接与设置」中粘贴抖音网页版 Cookie。
- **内置 MCP Server**：安装到 `/Applications/VideoHot.app` 后，在「连接与设置 → 本地 MCP Server」一键复制配置（可执行文件为 `/Applications/VideoHot.app/Contents/MacOS/VideoHot`，参数 `--mcp`）。
- **版本更新**：检测到适配本机芯片（`arm64` / `x86_64`）的新版本后，可在软件内下载并自动核对 `SHA256SUMS.txt`，校验通过后在 Finder 中定位，按 `⌘Q` 退出旧版后替换 `VideoHot.app` 即可。

---

## 4. 从源码构建（Apple Silicon & Intel）

前置依赖：Python 3.11 / 3.12、带开发头文件的 Node.js 22+、npm 与 Xcode 命令行工具。脚本按当前 Python 进程架构打包（构建 `arm64` 用 arm64 Python，构建 `x86_64` 用 x86_64 Python）。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-desktop.txt
bash packaging/build_macos.sh
```

构建脚本会自动校验 FFmpeg / FFprobe 与语音模型的 SHA256、复用 Playwright 随附 Node（避免重复打包体积）、在 Intel 架构下按 `macOS 14.0` 从源码重编 `sherpa-onnx` Node 扩展、运行 `packaging/check_macos.py` 检查全部 Mach-O 架构与 `@rpath`、校验签名并实跑 7 段中文离线转写冒烟测试，最终在 `release/` 生成：

- `release/VideoHot-v<version>-macos-<arch>.dmg`
- `release/VideoHot-v<version>-macos-<arch>.zip`
