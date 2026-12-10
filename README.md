# 墨语 · 小说工作台

一个**单文件、纯本地**的写作台：稿纸编辑、AI 辅助创作、大纲与设定、有声书导出、作文批改，都装在一个 `index.html` 里。AI 走本机的 Ollama，不调用任何云端大模型；服务只监听 `127.0.0.1`，不对外网开放。

> 项目代码采用 **GPL-3.0**。你用它写出来的小说、作文、剧本，版权始终归你自己——GPL 约束的是软件本身，不是你的作品。详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 宣传片

一分钟看墨语：稿纸编辑、作品设定、方格作文卡、技能市场、书架随手锁、手写字体、有声书、自动快照与导出。纯音乐，无旁白。

<video src="[墨语宣传片.mp4](https://github.com/user-attachments/assets/63554171-f9e0-428b-aa78-5efc1bd6bc53)" controls width="100%" style="max-width:960px"></video>



## 功能

- **多文体**：小说、剧本、诗歌、议论文、散文、作文。每种文体有自己的篇幅档位、写作设定模板和提示词。
- **多模式**：创作、修订、大纲、批改、顾问。「批改」只在作文文体下出现，只给评语和分数，不往正文里插字。
- **稿纸**：普通稿纸与方格作文卡（20 列 × 15 行，段首空两格、每 100 字标号）；纸质 / 暗色等主题，7 种字体，包括硬笔手写体。
- **书架**：多本书各自保存设定、章节和对话；可设密码做随手锁。
- **导入导出**：导入 txt / md / docx（自动按「第 X 章」拆篇）；导出 txt / md / 打印 PDF / PNG（整本打包 zip）；有声书导出 mp3 / mp4。
- **本地快照**：自动、手动、抢救三类快照，可浏览、下载、一键恢复。
- **技能市场**：内置指令技能，支持从 `SKILL.md` 导入自定义技能。

## 快速开始

### Windows

双击 `启动写作台.bat`，浏览器会自动打开 `http://127.0.0.1:8765/`。关掉那个黑色命令行窗口即停止服务。

### macOS / Linux

```bash
python3 server.py
# 或指定端口
PORT=8800 python3 server.py
```

然后打开终端里显示的本地地址。`index.html` 也可以直接用浏览器打开，但此时 AI 功能会尝试直连 `http://127.0.0.1:11434`，多数浏览器会因 CORS 拦截——**建议始终通过本地服务使用**。

### AI（可选）

1. 安装并启动 [Ollama](https://ollama.com/)：`ollama serve`
2. 拉一个模型，例如：`ollama pull qwen3`
3. 在页面右上角选择模型即可。没有 Ollama 时，写作、导出、快照等功能照常可用。

Ollama 不在本机时可用环境变量指向别处：

```bash
OLLAMA_HOST=http://192.168.1.10:11434 python3 server.py
```

### 有声书（可选）

```bash
pip install edge-tts
```

再装 [ffmpeg](https://ffmpeg.org/) 并加入 PATH，才能导出 mp4；只有 mp3 时不需要 ffmpeg。参见 [PRIVACY.md](PRIVACY.md)——这项功能会把正文发往微软的在线朗读服务。

## 快捷键

| 快捷键 | 作用 |
| --- | --- |
| `Ctrl/⌘ + S` | 立即保存 |
| `Ctrl/⌘ + O` | 导入 txt / md / docx |
| `Ctrl/⌘ + K` | 新建对话 |
| `Ctrl/⌘ + Enter` | 发送消息 |
| `Esc` | 取消生成 / 关闭弹窗 |

## 数据存在哪里

- **书稿本体**：浏览器 `localStorage`，键名 `moyu.novel.v1`。**跟随浏览器和站点走**：换浏览器、清理站点数据、换设备都会丢。
- **快照**：项目目录下的 `.snapshots/`，由 `server.py` 自动写入，最多保留自动 40 / 手动 60 / 抢救 12 份。这是防丢的最后一道保险，不随仓库发布。
- **导出文件**：txt / md / PDF / PNG / mp3 / mp4 由浏览器下载到你指定的目录。

建议定期用「导出 → 整本 Markdown」另存一份，不要只依赖浏览器存储。

## 隐私与安全

- AI 请求只发往你配置的 Ollama 地址（默认本机 11434），文本不出本机。
- 有声书合成会把正文发往微软的 Edge 朗读接口；这是非官方接口，可能失效，也可能随服务条款变化。
- 字体从 jsDelivr CDN 首次加载，之后走浏览器缓存；不联网时回退到系统字体。
- 书籍密码是**本机随手锁**，不是加密：正文仍以明文存在 localStorage 和快照里，没有找回入口。
- 服务只绑定 `127.0.0.1`。如果把它部署到公网给多人使用，请先自行加固鉴权与访问控制。

详见 [PRIVACY.md](PRIVACY.md)。

## 已知限制

- localStorage 有容量上限（代码按约 460 万字符预警），超长篇需要分卷或勤导出。
- PDF 通过浏览器打印窗口「另存为 PDF」实现，不是直接写文件。
- 能导入 docx，但暂不导出 docx。
- 字体依赖 CDN；标注「需本机安装」的字体在未安装时会回退。
- AI 后端目前只支持 Ollama。
- 英文界面尚未提供。

## 项目结构

```
index.html          前端全部逻辑、样式与模板（单文件）
server.py           本地静态服务 + Ollama 反向代理 + 快照 API + TTS 任务
启动写作台.bat       Windows 启动脚本
README.md           本说明
LICENSE             GPL-3.0 全文
THIRD_PARTY_NOTICES.md  第三方组件与字体许可
PRIVACY.md          隐私说明
墨语宣传片.mp4       项目演示视频（约 6.4 MB）
```

## 许可

Copyright (C) 2026 墨语 contributors

本程序是自由软件：你可以按照自由软件基金会发布的 GNU 通用公共许可证第三版（GPL-3.0）重新分发或修改它。本程序出于实用的目的发布，**不提供任何担保**。详见 [LICENSE](LICENSE)。

第三方字体与依赖的许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
