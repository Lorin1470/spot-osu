<div align="center">

# 🎵 SpotOsu

**Sync your Spotify Liked Songs to osu! beatmaps — automatically, accurately, and with zero dependencies.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-stdlib%20only-2EA44F)](#quick-start)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-0078D4)](#quick-start)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English Overview](#overview) · [繁體中文說明](#功能特色) · [Quick Start](#quick-start) · [CLI Reference](#cli-reference) · [Architecture](#architecture)

</div>

---

## Overview

**SpotOsu** is a lightweight desktop GUI & CLI tool built purely with the Python standard library. It reads your **Spotify Liked Songs** (via OAuth 2.0 PKCE or offline CSV/JSON/TXT playlists such as [Exportify](https://exportify.net/)), matches them against multiple community osu! beatmap mirrors, verifies title similarity to avoid false positives, skips songs you already own locally, and downloads `.osz` files straight into your `osu!\Songs` folder.

---

## 功能特色

| 功能 | 說明 |
| --- | --- |
| **零外部套件依賴** | 100% Python 標準函式庫，免 `pip install`，開箱即用 |
| **GUI + CLI 雙模式** | 提供直覺的 Tkinter 圖形介面與可腳本化的指令列工具 |
| **Spotify OAuth 2.0 PKCE** | 僅需 Client ID（無需 Client Secret），自動快取與更新 Token |
| **免 Premium 離線匯入** | 支援直接匯入 Exportify CSV、JSON 或純文字（`歌手 - 歌名`）歌單 |
| **本機現有譜面預先比對** | 掃描 `osu!\Songs` 資料夾與 ID，跳過已安裝歌曲，節省請求與時間 |
| **智慧防誤抓比對** | 自動清理 `(feat. ...)` / `- Remastered` 等雜訊，比對英文與 Unicode 原名，並設有**歌名最低相似度防護**（避免抓到同作者但不同歌） |
| **低難度優先與星數上限** | 支援 `prefer_low_difficulty` 優先挑選最低星數較親民的譜面，並可設定 `max_min_star` 過濾過難的單一高星譜 |
| **多鏡像自動備援與重試** | 依序輪詢 `osu.direct` → `sayobot` → `catboy.best` → `nerinyan`，遇到 `429/502/503/504` 自動重試與切換，並驗證 `.osz` ZIP 檔頭 |
| **未下載清單報告** | 同步完成後自動產出 `last_sync_report.txt`，內附每首未找到或過難歌曲的 **osu! 官網一鍵搜尋連結** |

---

## Architecture

```mermaid
flowchart LR
    A[Spotify Liked Songs<br/>OAuth PKCE / CSV / JSON / TXT] --> B[SyncEngine]
    C[Local osu! Songs Folder<br/>& history.json] --> B
    B --> D[Fuzzy Matcher<br/>Title Guard + Star Sorting]
    D --> E{OsuMirrorClient<br/>Retry & Fallback}
    E --> F[osu.direct]
    E --> G[sayobot]
    E --> H[catboy.best]
    E --> I[nerinyan]
    E --> J[Validated .osz<br/>→ osu! Songs]
    B --> K[last_sync_report.txt<br/>Official Search Links]
```

---

## Quick Start

### 1. Clone the repository

```bash
git clone https://github.com/Lorin1470/spot-osu.git
cd spot-osu
```

### 2. Launch the Desktop GUI

- **Windows**: double-click `start_gui.bat`
- **All platforms**:
  ```bash
  python main.py
  ```

### 3. Choose a Spotify Source

#### Option A — Offline Import (Recommended, No Spotify Premium Required)
> **Note**: Spotify restricts Web API access for newly created Developer Apps so that the **App owner account must have an active Spotify Premium subscription**. If you hit `HTTP 403`, use this option instead.

1. Open [Exportify](https://exportify.net/) and log in with Spotify.
2. Export your **Liked Songs** as a `.csv` file.
3. In SpotOsu GUI, click **選擇 CSV / JSON / TXT...** and select the exported file.
4. Click **▶ 同步已選檔案**.

#### Option B — Direct Spotify OAuth 2.0 PKCE
1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
2. Add the following Redirect URI:
   ```text
   http://127.0.0.1:8888/callback
   ```
3. Enable **Web API**, save, and copy your **Client ID**.
4. Paste the Client ID into SpotOsu GUI → click **儲存設定** → **登入 Spotify**.

---

## Recommended Beginner Settings

| Setting | Recommended Value | Why |
| --- | --- | --- |
| Game Mode (`game_mode`) | `osu!standard` | Matches standard circle/slider maps only |
| Check Existing Songs | ✅ Enabled | Skips tracks already in `osu!\Songs` |
| Prefer Low Difficulty | ✅ Enabled | Picks the easiest starting star rating first |
| Max Starting Stars (`max_min_star`) | `4.0` | Skips single-diff 5★–8★ Graveyard maps |
| No Video (`no_video`) | ✅ Enabled | Smaller files, faster downloads |
| Min Match Score | `0.58` | Balanced accuracy vs. recall |

---

## CLI Reference

```bash
# View or update configuration
python main.py config
python main.py config --mode osu --prefer-low-diff true --max-star 4.0 --no-video true

# Authenticate with Spotify (OAuth PKCE)
python main.py login --client-id YOUR_CLIENT_ID

# Sync Spotify Liked Songs (preview first with --dry-run)
python main.py sync --dry-run --limit 20
python main.py sync --mode osu --prefer-low-diff --max-star 4.0 --no-video

# Sync from an offline playlist (CSV / JSON / TXT)
python main.py import-file Liked_Songs.csv --mode osu --prefer-low-diff --max-star 4.0 --no-video

# Test searching a single track
python main.py search "Kenshi Yonezu - KICK BACK" --mode osu --prefer-low-diff --limit 5
```

---

## Project Structure

```text
spot-osu/
├── main.py              # Entry point (GUI if no args, CLI otherwise)
├── start_gui.bat        # Windows one-click launcher
├── gui.py               # Tkinter desktop interface
├── cli.py               # Argument parser & CLI subcommands
├── sync_engine.py       # LocalSongsIndex, sync loop, report exporter
├── spotify_client.py    # Spotify PKCE OAuth client & CSV/JSON/TXT parser
├── osu_client.py        # Multi-mirror search, retry/fallback & .osz validator
├── config.py            # AppConfig & DownloadHistory persistence
├── config.example.json  # Template configuration file
├── LICENSE              # MIT License
└── README.md
```

---

## Troubleshooting

- **HTTP 403 `Active premium subscription required` when using Spotify login**
  - This is a Spotify Developer Platform policy. Export your Liked Songs via [Exportify](https://exportify.net/) and use `import-file` / the GUI file picker instead.
- **`.osz` downloaded, how do I load it into osu!?**
  - For **osu! stable**, press **`F5`** at song select to refresh.
  - For **osu! lazer**, enable **下載後自動開啟 .osz 匯入 osu!** in the GUI.
- **Some mirrors return `503` or SSL errors**
  - SpotOsu automatically retries transient failures and falls back to the next mirror. You can customize `mirror_order` in `config.json`.
- **Missing tracks after sync**
  - Click **開啟未下載清單** (or open `last_sync_report.txt`) for direct `osu.ppy.sh` search links covering all statuses (`Graveyard`, `Pending`, `WIP`, etc.).

---

## Roadmap

- [ ] Parallel download queue with per-file progress indicator
- [ ] Optional `.osz` auto-import for osu! lazer via DB/folder check
- [ ] Multi-mode compilation/pack awareness (e.g. OST packs)
- [ ] GitHub Actions CI & unit tests for fuzzy matching / CSV parsing

---

## License

Released under the [MIT License](LICENSE).

> *Disclaimer: SpotOsu is an independent fan-made utility and is not affiliated with Spotify AB or ppy Pty Ltd (osu!). Please respect the API terms and rate limits of each service.*
