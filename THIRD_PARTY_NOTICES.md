# 第三方组件与字体许可

本项目自身代码使用 **GPL-3.0**（见 [LICENSE](LICENSE)）。下列第三方组件与资源各有自己的许可，特此声明。项目**不捆绑**任何第三方二进制或字体文件；字体通过 CDN 按需加载，依赖由用户自行安装。

## 运行依赖

| 组件 | 用途 | 许可 | 分发方式 |
| --- | --- | --- | --- |
| Python 3 | 本地服务运行时 | PSF License | 用户自行安装 |
| [edge-tts](https://github.com/rany2/edge-tts) | 有声书合成 | **LGPL-3.0**；`srt` 模块为 MIT | 用户 `pip install`，不随仓库分发 |
| [Ollama](https://ollama.com/) | 本地大模型推理 | 见其官方仓库许可 | 用户自行安装，独立进程 |
| [ffmpeg / ffprobe](https://ffmpeg.org/) | mp4 封装与时长读取 | LGPL 或 GPL，取决于构建 | 用户自行安装，不随仓库分发 |
| jsDelivr | 字体 CSS / woff2 分发 | CDN 服务 | 运行时按需请求 |

关于 GPL 相容性：`edge-tts` 主体采用 LGPL-3.0，LGPL-3.0 允许与 GPL-3.0 结合，因此本项目选择 **GPL-3.0** 而非 GPL-2.0 或 AGPL-3.0。项目仅通过 Python import 调用该库，未修改、未捆绑其源码；若日后将其源码随项目分发，需另行遵守 LGPL-3.0 的源码提供与显著声明义务。

Microsoft Edge 的神经网络语音是微软提供的在线服务，`edge-tts` 通过一个**非官方**端点调用它。语音本身及服务条款归微软所有，不因本项目许可而改变。

## 字体

字体均通过 CDN 按需加载，仓库内不含字体文件。字体许可归各权利人所有；下列信息用于署名与合规提示。

| 界面名称 | 字体 / 家族 | 许可 | 来源 |
| --- | --- | --- | --- |
| 思源宋体 | Noto Serif SC / Source Han Serif | SIL Open Font License 1.1 | Adobe / Google |
| 霞鹜文楷 | LXGW WenKai | SIL Open Font License 1.1 | LXGW |
| 龙藏手写体 | Long Cang | SIL Open Font License 1.1 | Google Fonts / Fontsource |
| 思源黑体 | Noto Sans SC / Source Han Sans | SIL Open Font License 1.1 | Adobe / Google |
| Garamond 古典 | Cormorant Garamond | SIL Open Font License 1.1 | Christian Thalmann / Google Fonts |
| 阿里巴巴普惠体 | Alibaba PuHuiTi | 阿里巴巴官方免费商用许可 | 需用户本机安装 |

OFL 允许自由使用、修改与再分发（含商用），但修改版不得使用原字体名称，且再分发时须附带 OFL 许可文本。本项目通过 CDN 引用原版字体，不分发、不修改字体文件。

标注「需本机安装」的字体不由本项目提供，用户需自行获取并遵守其许可。系统字体（如 SimSun / Songti SC）由操作系统提供，本项目只按名称引用。

## 其他

- 界面文案、提示词模板、技能市场内置技能：本项目原创，随项目按 GPL-3.0 许可。
- 用户导入的 `SKILL.md`、文档和书稿：权利归各自作者所有，本项目不主张任何权利。
- 项目不含任何密钥、令牌、账号凭据或跟踪代码。
