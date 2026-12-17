<p align="center">
  <img src="icons/banner.png" alt="CloudPulse — 网易云音乐 → Apple Music 每日自动同步" width="100%" />
</p>

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="icons/cloudpulse-icon-on-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="icons/cloudpulse-icon-on-light.png" />
    <img src="icons/cloudpulse-icon-on-light.png" alt="CloudPulse Icon" width="76" height="76" />
  </picture>

  <h1>CloudPulse</h1>
  <p><strong>网易云音乐 → Apple Music 每日自动同步</strong></p>
  <p>轻量、自托管的跨平台歌单同步 Web 服务，支持本机 Python 直接运行测试与 Docker 一键部署。</p>
</div>

## 核心特性

- **全覆盖网易云数据源**：支持「心动模式（智能播放）」「每日推荐」「私人雷达」「我喜欢的音乐」及任意自建/收藏歌单，每个任务独立开关与配置。
- **灵活的 Apple Music 更新策略**：
  - 歌单全覆盖（适合每日推荐、心动模式、私人雷达，保持固定歌单位置不变）
  - 增量同步（适合“我喜欢的音乐”与自建歌单，可选同步删除）
  - 仅追加去重（绝不删歌）
  - 每日日期归档新建（可选自动清理过期归档）
- **高精度歌曲匹配引擎**（参考并升级自 [TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced)）：
  - NFKC 清洗 + 版本标签强隔离（防止原版与 Live / 伴奏 / 纯音乐 / Remix / Acoustic / Karaoke / DJ 串台）
  - 中文拼音 & 日文罗马音跨语种转写 + 编辑距离相似度
  - 充分利用网易云 `alia`（别名）与 `tns`（官方译名）的多查询计划
  - 时长窗口与歧义拒绝机制 + SQLite 永久映射缓存
  - 低置信度 / 未命中曲目进入 **Web 人工审核队列**，支持页内搜索 Apple Music 一键永久绑定或忽略
- **Web 端一体化认证**：
  - 网易云支持网页扫码登录 + 手动粘贴 `MUSIC_U` Cookie 兜底
  - Apple Music 复用 `amp-api.music.apple.com` 网页凭据方案，自动从 `music.apple.com` 提取并缓存 `Developer Token`（支持手动覆盖），仅需填入 `Media-User-Token` 与两位地区码
- **每日定时与异常告警**：内置 APScheduler 每日自动同步（支持「仅匹配」预览模式，不写入 Apple Music），支持 Bark 与通用 Webhook 通知。
- **双主题零构建 Web 前端**：内置「柔白大圆角卡片风 (Soft Expressive)」与「Apple Music 极简原生风」，均支持自动/浅色/深色模式切换。

## 本机运行测试

### 一键启动（推荐）

- **macOS**：双击项目根目录的 `start.command`（或在终端执行 `./start.command`），将自动创建 `.venv`、安装依赖、启动服务并打开浏览器。
- **Windows**：双击项目根目录的 `start.bat`，将自动创建 `.venv`、安装依赖、启动服务并打开浏览器。

### 手动命令启动

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8787 --reload
```

浏览器打开 `http://127.0.0.1:8787`。

## Docker 部署

支持直接拉取 GitHub Container Registry（GHCR）预构建的多架构镜像（`linux/amd64` / `linux/arm64`），也支持从源码自行构建。

### 方式一：使用预构建镜像（推荐）

```bash
cp .env.example .env
# 如部署到公网/NAS，建议在 .env 中设置 WEB_PASSWORD
mkdir -p data

docker pull ghcr.io/goddancing/cloudpulse:latest
docker run -d \
  --name cloudpulse-music-sync \
  --restart unless-stopped \
  -p 8787:8787 \
  --env-file .env \
  -v "$(pwd)/data:/app/data" \
  ghcr.io/goddancing/cloudpulse:latest
```

如偏好使用 Docker Compose，也可以将 `docker-compose.yml` 中的 `build: .` 替换为 `image: ghcr.io/goddancing/cloudpulse:latest` 后执行 `docker compose up -d`。

### 方式二：本地源码构建（Docker Compose）

```bash
cp .env.example .env
# 如部署到公网/NAS，建议在 .env 中设置 WEB_PASSWORD
docker compose up -d --build
```

所有数据库（`sync.db`）和加密后的本地凭据均保存在 `./data`（容器内 `/app/data`）中。

## 运行测试

```bash
pytest -v
```

## 参考项目与致谢

本项目在歌曲匹配算法思路、网易云公开协议规范、Apple Music 网页接口使用与前期方案调研中参考了以下项目（完整来源边界、第三方依赖许可证清单与开源合规说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）：

- **算法与 Apple Music 网页凭据方案参考**：[GodDancing/TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced)（GPL-3.0，基于 [j1ans/TransLyric](https://github.com/j1ans/TransLyric)，其匹配评分上游为 [tcrrry/AMPP-Lyrics](https://github.com/tcrrry/AMPP-Lyrics)）
- **网易云接口与加密协议参考**：[Binaryify/NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi)（MIT）、[NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced)（MIT）、[greats3an/pyncm](https://github.com/greats3an/pyncm)（Apache-2.0）
- **前期架构与迁移方案调研**：[listill/Tunesync](https://github.com/listill/Tunesync)（AGPL-3.0，未复用代码）、[xingfanxia/neteasemusic2am](https://github.com/xingfanxia/neteasemusic2am)（未复用代码）

> **开源许可证**：本项目采用 [GPL-3.0](LICENSE) 许可证开源（与直接依赖 `pykakasi`（GPL-3.0-or-later）、`Unidecode`（GPL-2.0-or-later）及参考项目 [TransLyric-Enhanced](https://github.com/GodDancing/TransLyric-Enhanced)（GPL-3.0）兼容），详细依赖与合规说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
