"""Core synchronization engine shared by both CLI and GUI."""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from config import AppConfig, DownloadHistory, REPORT_PATH
from osu_client import MODE_TO_INT, BeatmapSet, OsuMirrorClient, _string_similarity, normalize_text
from spotify_client import Track


@dataclass
class SyncResultItem:
    track: Track
    status: str  # downloaded, skipped, dry_run, not_found, error
    message: str
    beatmapset: BeatmapSet | None = None
    file_path: str = ""


@dataclass
class SyncSummary:
    total: int = 0
    downloaded: int = 0
    skipped: int = 0
    not_found: int = 0
    errors: int = 0
    dry_run: int = 0
    cancelled: bool = False
    report_path: str = ""
    items: list[SyncResultItem] = field(default_factory=list)


@dataclass
class LocalSongEntry:
    beatmapset_id: int | None
    artist: str
    title: str
    raw_name: str
    norm_artist: str
    norm_title: str


_FOLDER_ID_RE = re.compile(r"^(\d+)\s*(.*)$")


class LocalSongsIndex:
    """Scans the local osu! Songs / download folder to skip already-installed songs."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir
        self.beatmapset_ids: set[int] = set()
        self.entries: list[LocalSongEntry] = []
        self._scan()

    def _scan(self) -> None:
        if not self.download_dir.exists():
            return
        try:
            for item in self.download_dir.iterdir():
                if not item.is_dir() and item.suffix.lower() != ".osz":
                    continue
                name = item.stem if item.suffix.lower() == ".osz" else item.name
                m = _FOLDER_ID_RE.match(name)
                bms_id: int | None = None
                rest = name
                if m:
                    try:
                        bms_id = int(m.group(1))
                        self.beatmapset_ids.add(bms_id)
                    except ValueError:
                        bms_id = None
                    rest = m.group(2).strip()
                if " - " in rest:
                    artist, title = rest.split(" - ", 1)
                else:
                    artist, title = "", rest
                artist = artist.strip()
                title = title.strip()
                if not title and not artist:
                    continue
                self.entries.append(
                    LocalSongEntry(
                        beatmapset_id=bms_id,
                        artist=artist,
                        title=title,
                        raw_name=item.name,
                        norm_artist=normalize_text(artist),
                        norm_title=normalize_text(title),
                    )
                )
        except OSError:
            pass

    def has_beatmapset(self, beatmapset_id: int) -> bool:
        return int(beatmapset_id) in self.beatmapset_ids

    def find_matching_song(
        self, artist: str, title: str, threshold: float = 0.78
    ) -> LocalSongEntry | None:
        if not self.entries:
            return None
        norm_title = normalize_text(title)
        norm_artist = normalize_text(artist)
        if not norm_title:
            return None

        best_entry: LocalSongEntry | None = None
        best_score = 0.0

        for entry in self.entries:
            if norm_title == entry.norm_title and (
                not norm_artist or norm_artist == entry.norm_artist
            ):
                return entry
            t_sim = _string_similarity(title, entry.title)
            if t_sim < 0.7:
                continue
            if norm_artist and entry.norm_artist:
                a_sim = _string_similarity(artist, entry.artist)
                score = 0.62 * t_sim + 0.38 * a_sim
            else:
                score = t_sim
            if score > best_score:
                best_score = score
                best_entry = entry

        if best_entry and best_score >= threshold:
            return best_entry
        return None


class SyncEngine:
    def __init__(self, config: AppConfig, history: DownloadHistory | None = None) -> None:
        self.config = config
        self.history = history or DownloadHistory()
        self.osu = OsuMirrorClient(mirror_order=config.mirror_order)

    def sync_tracks(
        self,
        tracks: list[Track],
        dry_run: bool = False,
        force: bool = False,
        cancel_event: threading.Event | None = None,
        log_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[int, int, SyncResultItem], None] | None = None,
    ) -> SyncSummary:
        summary = SyncSummary(total=len(tracks))
        dest_dir = Path(self.config.download_dir)

        def emit(msg: str) -> None:
            if log_cb:
                log_cb(msg)

        local_index: LocalSongsIndex | None = None
        if not force and self.config.check_existing_songs:
            local_index = LocalSongsIndex(dest_dir)
            emit(
                f"📂 已掃描本機譜面資料夾：找到 {len(local_index.entries)} 個現有譜面"
                f"（ID {len(local_index.beatmapset_ids)} 筆），會優先比對並跳過已有歌曲。"
            )

        for idx, track in enumerate(tracks, start=1):
            if cancel_event and cancel_event.is_set():
                summary.cancelled = True
                emit("⏹ 已中止同步作業。")
                break

            if not force and self.history.has_track(track.key):
                item = SyncResultItem(
                    track=track,
                    status="skipped",
                    message="已下載過（跳過）",
                )
                summary.skipped += 1
                summary.items.append(item)
                emit(f"[{idx}/{len(tracks)}] 跳過：{track.display}（紀錄已存在）")
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            if not force and local_index is not None:
                local_hit = local_index.find_matching_song(
                    track.artist,
                    track.title,
                    threshold=max(0.78, self.config.min_match_score),
                )
                if local_hit is not None:
                    msg = f"本機已有譜面：{local_hit.raw_name}"
                    item = SyncResultItem(
                        track=track,
                        status="skipped",
                        message=msg,
                    )
                    summary.skipped += 1
                    summary.items.append(item)
                    emit(f"[{idx}/{len(tracks)}] ⏭ {track.display} → {msg}")
                    if progress_cb:
                        progress_cb(idx, len(tracks), item)
                    continue

            emit(f"[{idx}/{len(tracks)}] 搜尋：{track.display}")
            candidates, search_errors = self.osu.search_track(
                artist=track.artist,
                title=track.title,
                mode=self.config.game_mode,
                status_filter=self.config.status_filter,
                limit=self.config.max_results_per_track,
                prefer_low_difficulty=self.config.prefer_low_difficulty,
                min_match_score=self.config.min_match_score,
            )

            if not candidates:
                if search_errors:
                    msg = f"搜尋失敗 ({'; '.join(search_errors)})"
                    item = SyncResultItem(track=track, status="error", message=msg)
                    summary.errors += 1
                    emit(f"   ❌ {msg}")
                else:
                    item = SyncResultItem(
                        track=track, status="not_found", message="找不到任何對應譜面"
                    )
                    summary.not_found += 1
                    self.history.record_not_found(track.key, track.artist, track.title)
                    emit("   ⚠️ 找不到對應譜面")
                summary.items.append(item)
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            best = candidates[0]
            if best.match_score < self.config.min_match_score:
                msg = (
                    f"相似度過低 ({best.match_score:.2f} < {self.config.min_match_score:.2f})："
                    f"最接近 {best.artist} - {best.title}"
                )
                item = SyncResultItem(
                    track=track, status="not_found", message=msg, beatmapset=best
                )
                summary.not_found += 1
                summary.items.append(item)
                emit(f"   ⚠️ {msg}")
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            if (
                self.config.max_min_star > 0
                and best.min_star is not None
                and best.min_star > self.config.max_min_star
            ):
                msg = (
                    f"最低難度過高 ({best.min_star:.2f}★ > {self.config.max_min_star:.2f}★)："
                    f"{best.display}"
                )
                item = SyncResultItem(
                    track=track, status="skipped", message=msg, beatmapset=best
                )
                summary.skipped += 1
                summary.items.append(item)
                emit(f"   ⏭ {msg}")
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            if not force and (
                self.history.has_beatmapset(best.beatmapset_id)
                or (local_index is not None and local_index.has_beatmapset(best.beatmapset_id))
            ):
                msg = f"譜面已存在：{best.display}"
                item = SyncResultItem(
                    track=track, status="skipped", message=msg, beatmapset=best
                )
                summary.skipped += 1
                summary.items.append(item)
                emit(f"   ⏭ {msg}")
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            if dry_run:
                msg = f"[預覽] 會下載 {best.display} (分數 {best.match_score:.2f}, 來源 {best.mirror})"
                item = SyncResultItem(
                    track=track, status="dry_run", message=msg, beatmapset=best
                )
                summary.dry_run += 1
                summary.items.append(item)
                emit(f"   🔍 {msg}")
                if progress_cb:
                    progress_cb(idx, len(tracks), item)
                continue

            try:
                file_path, used_mirror = self.osu.download_osz(
                    beatmapset=best,
                    dest_dir=dest_dir,
                    no_video=self.config.no_video,
                )
                self.history.record_download(
                    track_key=track.key,
                    artist=track.artist,
                    title=track.title,
                    beatmapset_id=best.beatmapset_id,
                    mirror=used_mirror,
                    file_path=str(file_path),
                )
                if local_index is not None:
                    local_index.beatmapset_ids.add(best.beatmapset_id)
                if self.config.auto_open_osz and os.name == "nt":
                    try:
                        os.startfile(str(file_path))  # type: ignore[attr-defined]
                    except OSError:
                        pass
                star_info = f", {best.star_label}" if best.star_label else ""
                msg = f"已下載 {file_path.name} (來源 {used_mirror}, 分數 {best.match_score:.2f}{star_info})"
                item = SyncResultItem(
                    track=track,
                    status="downloaded",
                    message=msg,
                    beatmapset=best,
                    file_path=str(file_path),
                )
                summary.downloaded += 1
                emit(f"   ✅ {msg}")
            except RuntimeError as exc:
                msg = f"下載失敗：{exc}"
                item = SyncResultItem(
                    track=track, status="error", message=msg, beatmapset=best
                )
                summary.errors += 1
                emit(f"   ❌ {msg}")

            summary.items.append(item)
            if progress_cb:
                progress_cb(idx, len(tracks), item)

            if self.config.request_delay > 0 and idx < len(tracks):
                time.sleep(self.config.request_delay)

        issues = [
            it for it in summary.items if it.status in ("not_found", "error")
            or (it.status == "skipped" and "最低難度過高" in it.message)
        ]
        if issues:
            mode_int = MODE_TO_INT.get(self.config.game_mode)
            mode_param = f"m={mode_int}&" if mode_int is not None else ""
            lines = ["# SpotOsu 未下載／需手動確認清單", ""]
            for it in issues:
                q = urllib.parse.quote(it.track.display)
                url = f"https://osu.ppy.sh/beatmapsets?{mode_param}s=any&q={q}"
                lines.append(f"- [{it.status}] {it.track.display}")
                lines.append(f"  原因：{it.message}")
                lines.append(f"  官網搜尋：{url}")
                lines.append("")
            try:
                REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
                summary.report_path = str(REPORT_PATH)
                emit(f"📝 已輸出未下載清單與官網搜尋連結：{REPORT_PATH.name}")
            except OSError:
                pass

        return summary
