"""Configuration and history management for Spotify to osu! Sync."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
TOKEN_PATH = APP_DIR / ".spotify_token.json"
HISTORY_PATH = APP_DIR / "history.json"
REPORT_PATH = APP_DIR / "last_sync_report.txt"


def detect_osu_songs_dir() -> str:
    """Best-effort detection of the local osu! Songs directory on Windows."""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app_data) / "osu!" / "Songs" if local_app_data else None,
        Path.home() / "AppData" / "Local" / "osu!" / "Songs",
    ]
    for path in candidates:
        if path and path.exists():
            return str(path)
    return str(APP_DIR / "downloads")


@dataclass
class AppConfig:
    spotify_client_id: str = ""
    spotify_redirect_uri: str = "http://127.0.0.1:8888/callback"
    download_dir: str = field(default_factory=detect_osu_songs_dir)
    mirror_order: list[str] = field(
        default_factory=lambda: ["osu.direct", "sayobot", "catboy.best", "nerinyan"]
    )
    game_mode: str = "any"  # any, osu, taiko, fruits, mania
    status_filter: str = "any"  # any, ranked, loved_or_ranked
    no_video: bool = False
    min_match_score: float = 0.58
    check_existing_songs: bool = True
    prefer_low_difficulty: bool = False
    max_min_star: float = 0.0  # 0 = no limit; e.g. 4.0 skips maps whose easiest diff > 4.0★
    auto_open_osz: bool = False
    request_delay: float = 0.4
    max_results_per_track: int = 8

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "AppConfig":
        if not path.exists():
            cfg = cls()
            cfg.save(path)
            return cfg
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in known}
        return cls(**filtered)


class DownloadHistory:
    """Tracks already-processed Spotify songs and downloaded osu! beatmapset IDs."""

    def __init__(self, path: Path = HISTORY_PATH) -> None:
        self.path = path
        self.beatmapset_ids: set[int] = set()
        self.track_map: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.beatmapset_ids = {int(x) for x in data.get("beatmapset_ids", [])}
            self.track_map = dict(data.get("track_map", {}))
        except (OSError, json.JSONDecodeError, ValueError):
            self.beatmapset_ids = set()
            self.track_map = {}

    def save(self) -> None:
        payload = {
            "beatmapset_ids": sorted(self.beatmapset_ids),
            "track_map": self.track_map,
        }
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def has_track(self, track_key: str) -> bool:
        entry = self.track_map.get(track_key)
        return bool(entry and entry.get("status") == "downloaded")

    def has_beatmapset(self, beatmapset_id: int) -> bool:
        return int(beatmapset_id) in self.beatmapset_ids

    def record_download(
        self,
        track_key: str,
        artist: str,
        title: str,
        beatmapset_id: int,
        mirror: str,
        file_path: str,
    ) -> None:
        self.beatmapset_ids.add(int(beatmapset_id))
        self.track_map[track_key] = {
            "status": "downloaded",
            "artist": artist,
            "title": title,
            "beatmapset_id": int(beatmapset_id),
            "mirror": mirror,
            "file_path": file_path,
        }
        self.save()

    def record_not_found(self, track_key: str, artist: str, title: str) -> None:
        self.track_map[track_key] = {
            "status": "not_found",
            "artist": artist,
            "title": title,
        }
        self.save()
