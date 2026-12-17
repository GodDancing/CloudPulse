# 参考项目、第三方依赖与开源合规说明

本文件记录 **CloudPulse** 在设计、协议实现、算法研发与依赖选型过程中参考的开源项目及第三方库，用于说明本项目的版权归属、许可证兼容与合规管理（本文档为工程记录，不构成法律意见）。

---

## 一、参考项目与来源边界

> **边界标签说明**
> - **算法与方案参考**：借鉴了上游核心设计思想、评分框架或文档指引，但已用 Python 面向反向同步场景（网易云 → Apple Music）独立重写与大幅扩展。
> - **协议规范参考**：仅参考社区公开的接口路径、加解密规范或错误码定义，未复制上游源码。
> - **前期调研参考**：仅用于前期方案与需求可行性调研，未复用任何源码、数据结构或实现细节。

| 项目 | 仓库 / 来源 | 许可证 | 参考程度 | 在本项目中的具体对应与边界 |
| --- | --- | --- | --- | --- |
| **TransLyric-Enhanced** | [GodDancing/TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced)（基于 [j1ans/TransLyric](https://github.com/j1ans/TransLyric)） | **GPL-3.0**（原 `TransLyric` 部分为 MIT） | **算法与方案参考** | 1. 参考 `Shared/TLTranslator.m`、`Shared/TLTrackIdentityResolver.m`、`Shared/TLAlbumResolver.m` 的 NFKC 规范化、版本标签隔离（Live / 伴奏 / Remix / Acoustic / DJ 等）、多查询计划与标题/歌手/时长综合评分思路，在 [`app/services/matcher.py`](app/services/matcher.py) 中面向「网易云 → Apple Music」反向场景独立用 Python 重写，并新增中文拼音/日文罗马音跨脚本相似度、歌手别名表、跨语言标题时长桥接、TV/Anime 完整版回退及多档位参数调节。<br>2. 参考 `docs/APPLE_MUSIC_WEB_TOKEN.md` 的 `amp-api.music.apple.com` + `Media-User-Token` + `Authorization: Bearer` 网页凭据引导，并在 [`app/services/apple_music.py`](app/services/apple_music.py) 中扩展实现了自动从 `music.apple.com` 提取与缓存 ES256 `Developer Token`。 |
| **AMPP-Lyrics** | [tcrrry/AMPP-Lyrics](https://github.com/tcrrry/AMPP-Lyrics) | **GPL-3.0** | **间接上游参考** | [GodDancing/TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced) 中 `Shared/TLTranslator.m` 的基础评分公式与部分阈值源自该项目；CloudPulse 未直接读取或复制该项目源码，但因参考了 `TransLyric-Enhanced` 的匹配算法设计，在此一并记录上游血缘。 |
| **NeteaseCloudMusicApi** | [Binaryify/NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi) | **MIT** | **协议规范参考** | 参考公开的网易云 `weapi`/`eapi` 接口路径与参数规范（扫码登录 `/login/qr/key` & `/login/qr/check` 状态码 `800/801/802/803`、`/user/playlist`、`/recommend/songs`、`/playmode/intelligence/list` 心动模式、`/playlist/detail`、`/song/detail`），用于 [`app/services/netease.py`](app/services/netease.py) 的内置 Python 客户端及可选 `NETEASE_API_BASE_URL` 外接兼容层。未复制其 Node.js 源码。 |
| **NeteaseCloudMusicApiEnhanced** | [NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced)（已归档） | **MIT** | **协议规范参考** | 同上，参考其社区维护的接口参数说明与风控状态码适配文档；未复制源码。 |
| **PyNCM** | [greats3an/pyncm](https://github.com/greats3an/pyncm) | **Apache-2.0** | **协议规范参考** | 参考 Python 实现网易云 `weapi`/`eapi` 加密协议（AES-CBC + RSA / AES-ECB）的常见做法；[`app/services/netease.py`](app/services/netease.py) 使用 `cryptography` 独立实现精简加密逻辑，未引入 `pyncm` 作为依赖或复制其源码。 |
| **Tunesync** | [listill/Tunesync](https://github.com/listill/Tunesync) | **AGPL-3.0** | **前期调研参考** | 仅在前期技术选型阶段调研其 Docker 自托管跨平台同步定位、本地加密凭据存储与版本隔离的产品理念。**未读取或复用任何代码**，不构成衍生作品。 |
| **neteasemusic2am** | [xingfanxia/neteasemusic2am](https://github.com/xingfanxia/neteasemusic2am) | 未声明许可证 | **前期调研参考** | 仅用于前期调研网易云 → Apple Music 迁移脚本的常见认证痛点与歌单导入思路。**未读取或复用任何代码**。 |
| **netease-music-to-apple-music** | `xggaxlc/netease-music-to-apple-music` | 未核实 | **前期调研参考** | 同上，仅用于前期调研扫码登录与网页 Session 歌单导入场景。**未读取或复用任何代码**。 |

> **说明（前端设计）**：Web 前端双主题中「柔白大圆角卡片风 (Soft Expressive)」与「Apple Music 极简原生风」为本仓库原生 HTML/CSS/JS 独立编写，视觉风格受 Material You Expressive 与 Apple Liquid Glass / Apple Music 设计语言启发，未引入第三方前端 UI 框架或外部图标库（全部为手写内联 SVG）。

---

## 二、直接依赖的第三方开源库（`requirements.txt`）

以下为当前项目直接声明并导入的 Python 第三方库（许可证信息核验自本地 `.venv` 已安装发行包元数据）：

| 包名 | 最低版本 | 许可证 | 作用 | 项目主页 |
| --- | --- | --- | --- | --- |
| `fastapi` | `>=0.111.0,<1.0` | MIT | Web API 框架 | https://github.com/fastapi/fastapi |
| `uvicorn` | `>=0.29.0,<1.0` | BSD-3-Clause | ASGI 服务器 | https://uvicorn.dev/ |
| `httpx` | `>=0.27.0,<1.0` | BSD-3-Clause | 异步 HTTP 客户端 | https://github.com/encode/httpx |
| `apscheduler` | `>=3.10.4,<4.0` | MIT | 每日定时同步调度器 | https://apscheduler.readthedocs.io/ |
| `cryptography` | `>=42.0.0` | Apache-2.0 OR BSD-3-Clause | 本地凭据 Fernet 加密与网易云 AES/RSA 加密 | https://cryptography.io/ |
| `pypinyin` | `>=0.51.0` | MIT | 中文转拼音（跨语种歌名/歌手匹配） | https://github.com/mozillazg/python-pinyin |
| `pykakasi` | `>=2.2.1` | **GPL-3.0-or-later** ⚠️ | 日文汉字/假名转罗马音（跨语种匹配） | https://codeberg.org/miurahr/pykakasi |
| `Unidecode` | `>=1.3.8` | **GPL-2.0-or-later** ⚠️ | Unicode 文本 ASCII 转写（重音符号/转写归一化） | https://pypi.org/project/Unidecode/ |
| `qrcode` | `>=7.4.2` | BSD | 生成网易云扫码登录 SVG 二维码 | https://github.com/lincolnloop/python-qrcode |
| `pydantic` | `>=2.7.0,<3.0` | MIT | 请求/配置数据校验 | https://github.com/pydantic/pydantic |
| `python-dotenv` | `>=1.0.1` | BSD-3-Clause | `.env` 环境变量加载 | https://github.com/theskumar/python-dotenv |
| `pytest` | `>=8.0.0` | MIT | 单元测试框架（仅开发/测试） | https://docs.pytest.org/ |

---

## 三、开源许可证与 GPL 合规说明

本项目采用 **GNU General Public License v3.0（GPL-3.0）** 开源，完整许可证文本见仓库根目录 [`LICENSE`](LICENSE)。选择 `GPL-3.0` 主要基于以下两个 **GPL 许可证边界**：

1. **强 Copyleft 运行时依赖**：[`app/services/matcher.py`](app/services/matcher.py) 直接 `import` 了两个 GPL 协议的 Python 库：
   - `pykakasi`（`GPL-3.0-or-later`）
   - `Unidecode`（`GPL-2.0-or-later`）
2. **算法上游血缘**：[`app/services/matcher.py`](app/services/matcher.py) 的基础评分思路参考自 [GodDancing/TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced)（`GPL-3.0`，其上游为 `tcrrry/AMPP-Lyrics` `GPL-3.0`）。

**合规与兼容性说明**：

- 仓库根目录已放置标准 `GPL-3.0` 的 [`LICENSE`](LICENSE) 文件，并保留本 `THIRD_PARTY_NOTICES.md`。
- 本项目的 `GPL-3.0` 许可证与 `pykakasi`（`GPL-3.0-or-later`）、`Unidecode`（`GPL-2.0-or-later`）以及 `TransLyric-Enhanced` / `AMPP-Lyrics`（`GPL-3.0`）全部兼容，再分发或基于本项目修改发布时请遵守 GPL-3.0 条款。

---

## 四、第三方服务与非官方接口声明

- 本项目与网易云音乐（NetEase Cloud Music）及 Apple / Apple Music 没有任何官方关联、授权或背书。
- 本项目在用户本地运行时调用网易云音乐网页接口及 Apple Music 网页端 `amp-api.music.apple.com` 接口，仅供个人歌单管理与学习研究使用。使用者应自行遵守相关平台的服务条款与当地法律法规。
- 请勿在公开仓库、Issue、日志或截图中提交个人 `MUSIC_U`、`Media-User-Token`、`Developer Token`、`.env` 或 `./data/` 目录内容。
