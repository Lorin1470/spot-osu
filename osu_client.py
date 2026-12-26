"""osu! beatmap mirror search, fuzzy matcher, and .osz downloader (stdlib only)."""

from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = "spot-osu/1.1 (+https://github.com/Lorin1470/spot-osu)"
_RETRYABLE_HTTP_CODES = {429, 502, 503, 504}

MODE_TO_INT = {
    "any": None,
    "osu": 0,
    "taiko": 1,
    "fruits": 2,
    "mania": 3,
}

STATUS_LABELS = {
    1: "Ranked",
    2: "Approved",
    3: "Qualified",
    4: "Loved",
    0: "Pending",
    -1: "WIP",
    -2: "Graveyard",
}

_NOISE_PATTERNS = [
    r"\s*\(feat\.?[^)]*\)",
    r"\s*\[feat\.?[^\]]*\]",
    r"\s*feat\.?\s+.*$",
    r"\s*\(ft\.?[^)]*\)",
    r"\s*ft\.?\s+.*$",
    r"\s*\(with [^)]*\)",
    r"\s*\(remaster(?:ed)?[^)]*\)",
    r"\s*-\s*remaster(?:ed)?.*$",
    r"\s*\(radio edit\)",
    r"\s*\(single version\)",
    r"\s*\(tv size\)",
    r"\s*\(short ver\.?\)",
    r"\s*\(full ver\.?\)",
    r"\s*\(original mix\)",
    r"\s*\(official[^)]*\)",
]


@dataclass
class BeatmapSet:
    beatmapset_id: int
    artist: str
    title: str
    creator: str
    mirror: str
    artist_unicode: str = ""
    title_unicode: str = ""
    status_int: int = -2
    modes: tuple[int, ...] = ()
    favourite_count: int = 0
    play_count: int = 0
    has_video: bool = False
    min_star: float | None = None
    max_star: float | None = None
    match_score: float = 0.0

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status_int, "Unknown")

    @property
    def star_label(self) -> str:
        if self.min_star is None:
            return ""
        return f"最低 {self.min_star:.2f}★"

    @property
    def display(self) -> str:
        star_part = f", {self.star_label}" if self.star_label else ""
        return f"[{self.beatmapset_id}] {self.artist} - {self.title} ({self.creator}, {self.status_label}{star_part})"


def clean_query_part(text: str) -> str:
    """Strip common Spotify suffixes like '(feat. ...)' or '- Remastered'."""
    cleaned = text.strip()
    for pat in _NOISE_PATTERNS:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_text(text: str) -> str:
    """Normalize text for case/punctuation/width-insensitive matching."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = clean_query_part(text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _string_similarity(a: str, b: str) -> float:
    na = normalize_text(a)
    nb = normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    ta = set(na.split())
    tb = set(nb.split())
    if ta and tb:
        overlap = len(ta & tb) / max(len(ta), len(tb))
        return max(seq, 0.7 * overlap + 0.3 * seq)
    return seq


def score_beatmap_match(target_artist: str, target_title: str, bms: BeatmapSet) -> float:
    """Score how closely a beatmapset matches a Spotify artist + title (0.0 .. ~1.08)."""
    title_scores = [_string_similarity(target_title, bms.title)]
    if bms.title_unicode:
        title_scores.append(_string_similarity(target_title, bms.title_unicode))
    title_score = max(title_scores)

    if target_artist:
        artist_scores = [_string_similarity(target_artist, bms.artist)]
        if bms.artist_unicode:
            artist_scores.append(_string_similarity(target_artist, bms.artist_unicode))
        artist_score = max(artist_scores)
        base = 0.72 * title_score + 0.28 * artist_score
        # Prevent same-artist wrong songs (e.g. "Mitsukiyo - Pixel Time" vs "Mitsukiyo - Fruitful Blossom")
        # from slipping past min_match_score purely on artist match.
        if title_score < 0.55:
            base = min(base, title_score)
    else:
        base = title_score

    # Slight preference for ranked/approved/loved maps & higher favourites
    status_bonus = 0.0
    if bms.status_int in (1, 2):
        status_bonus = 0.05
    elif bms.status_int == 4:
        status_bonus = 0.035
    elif bms.status_int == 3:
        status_bonus = 0.02

    pop_bonus = min(0.03, (bms.favourite_count / 1000.0) * 0.03)
    return round(base + status_bonus + pop_bonus, 4)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    cleaned = cleaned.strip(" .")
    return cleaned[:120] or "beatmap"


def _http_get_json(url: str, timeout: int = 12, retries: int = 2):
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in _RETRYABLE_HTTP_CODES and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _sayobot_mode_bitmask(mode_int: int | None) -> int:
    if mode_int is None:
        return 0xFFFFFFFF
    return 1 << mode_int


def _sayobot_class_bitmask(status_filter: str) -> int:
    if status_filter == "ranked":
        return 1
    if status_filter == "loved_or_ranked":
        return 1 | 4
    return 0xFFFFFFFF


def _extract_star_range(beatmaps: list[dict] | None, mode_int: int | None) -> tuple[float | None, float | None]:
    if not beatmaps:
        return None, None
    stars: list[float] = []
    for b in beatmaps:
        if mode_int is not None and int(b.get("mode_int", -1)) != mode_int:
            continue
        rating = b.get("difficulty_rating")
        if rating is not None:
            try:
                stars.append(float(rating))
            except (TypeError, ValueError):
                pass
    if not stars:
        return None, None
    return min(stars), max(stars)


class OsuMirrorClient:
    """Searches and downloads .osz files across multiple community osu! mirrors."""

    def __init__(self, mirror_order: list[str] | None = None, timeout: int = 15) -> None:
        self.mirror_order = mirror_order or [
            "osu.direct",
            "sayobot",
            "catboy.best",
            "nerinyan",
        ]
        self.timeout = timeout

    def _search_osu_direct(
        self, query: str, mode: str, status_filter: str, limit: int
    ) -> list[BeatmapSet]:
        params: dict[str, str | int] = {"q": query, "amount": limit}
        mode_int = MODE_TO_INT.get(mode)
        if mode_int is not None:
            params["mode"] = mode_int
        if status_filter == "ranked":
            params["status"] = 1
        url = f"https://osu.direct/api/v2/search?{urllib.parse.urlencode(params)}"
        data = _http_get_json(url, timeout=self.timeout)
        results: list[BeatmapSet] = []
        for item in data if isinstance(data, list) else []:
            ranked_int = item.get("ranked", -2)
            if status_filter == "loved_or_ranked" and ranked_int not in (1, 2, 4):
                continue
            modes = tuple(sorted({int(b.get("mode_int", 0)) for b in item.get("beatmaps") or []}))
            min_star, max_star = _extract_star_range(item.get("beatmaps"), MODE_TO_INT.get(mode))
            results.append(
                BeatmapSet(
                    beatmapset_id=int(item["id"]),
                    artist=str(item.get("artist") or ""),
                    title=str(item.get("title") or ""),
                    artist_unicode=str(item.get("artist_unicode") or ""),
                    title_unicode=str(item.get("title_unicode") or ""),
                    creator=str(item.get("creator") or ""),
                    mirror="osu.direct",
                    status_int=int(ranked_int),
                    modes=modes,
                    favourite_count=int(item.get("favourite_count") or 0),
                    play_count=int(item.get("play_count") or 0),
                    has_video=bool(item.get("video")),
                    min_star=min_star,
                    max_star=max_star,
                )
            )
        return results

    def _search_sayobot(
        self, query: str, mode: str, status_filter: str, limit: int
    ) -> list[BeatmapSet]:
        mode_int = MODE_TO_INT.get(mode)
        params = {
            "0": limit,
            "1": 0,
            "2": 4,
            "3": query,
            "4": _sayobot_mode_bitmask(mode_int),
            "5": _sayobot_class_bitmask(status_filter),
        }
        url = f"https://api.sayobot.cn/beatmaplist?{urllib.parse.urlencode(params)}"
        data = _http_get_json(url, timeout=self.timeout)
        results: list[BeatmapSet] = []
        for item in (data.get("data") or []) if isinstance(data, dict) else []:
            approved = int(item.get("approved", -2))
            if status_filter == "ranked" and approved not in (1, 2):
                continue
            if status_filter == "loved_or_ranked" and approved not in (1, 2, 4):
                continue
            mode_mask = int(item.get("modes") or 0)
            modes = tuple(i for i in range(4) if mode_mask & (1 << i))
            results.append(
                BeatmapSet(
                    beatmapset_id=int(item["sid"]),
                    artist=str(item.get("artist") or ""),
                    title=str(item.get("title") or ""),
                    artist_unicode=str(item.get("artistU") or ""),
                    title_unicode=str(item.get("titleU") or ""),
                    creator=str(item.get("creator") or ""),
                    mirror="sayobot",
                    status_int=approved,
                    modes=modes,
                    favourite_count=int(item.get("favourite_count") or 0),
                    play_count=int(item.get("play_count") or 0),
                )
            )
        return results

    def _search_catboy(
        self, query: str, mode: str, status_filter: str, limit: int
    ) -> list[BeatmapSet]:
        params: dict[str, str | int] = {"query": query, "limit": limit}
        mode_int = MODE_TO_INT.get(mode)
        if mode_int is not None:
            params["mode"] = mode_int
        if status_filter == "ranked":
            params["status"] = 1
        url = f"https://catboy.best/api/v2/search?{urllib.parse.urlencode(params)}"
        data = _http_get_json(url, timeout=self.timeout)
        results: list[BeatmapSet] = []
        for item in data if isinstance(data, list) else []:
            ranked_int = int(item.get("ranked", -2))
            if status_filter == "loved_or_ranked" and ranked_int not in (1, 2, 4):
                continue
            modes = tuple(sorted({int(b.get("mode_int", 0)) for b in item.get("beatmaps") or []}))
            min_star, max_star = _extract_star_range(item.get("beatmaps"), MODE_TO_INT.get(mode))
            results.append(
                BeatmapSet(
                    beatmapset_id=int(item["id"]),
                    artist=str(item.get("artist") or ""),
                    title=str(item.get("title") or ""),
                    artist_unicode=str(item.get("artist_unicode") or ""),
                    title_unicode=str(item.get("title_unicode") or ""),
                    creator=str(item.get("creator") or ""),
                    mirror="catboy.best",
                    status_int=ranked_int,
                    modes=modes,
                    favourite_count=int(item.get("favourite_count") or 0),
                    play_count=int(item.get("play_count") or 0),
                    has_video=bool(item.get("video")),
                    min_star=min_star,
                    max_star=max_star,
                )
            )
        return results

    def _search_nerinyan(
        self, query: str, mode: str, status_filter: str, limit: int
    ) -> list[BeatmapSet]:
        params: dict[str, str | int] = {"q": query, "ps": limit}
        mode_int = MODE_TO_INT.get(mode)
        if mode_int is not None:
            params["m"] = mode_int
        if status_filter == "ranked":
            params["s"] = "ranked"
        url = f"https://api.nerinyan.moe/search?{urllib.parse.urlencode(params)}"
        data = _http_get_json(url, timeout=self.timeout)
        results: list[BeatmapSet] = []
        for item in data if isinstance(data, list) else []:
            ranked_int = int(item.get("ranked", -2))
            if status_filter == "loved_or_ranked" and ranked_int not in (1, 2, 4):
                continue
            modes = tuple(sorted({int(b.get("mode_int", 0)) for b in item.get("beatmaps") or []}))
            min_star, max_star = _extract_star_range(item.get("beatmaps"), MODE_TO_INT.get(mode))
            results.append(
                BeatmapSet(
                    beatmapset_id=int(item["id"]),
                    artist=str(item.get("artist") or ""),
                    title=str(item.get("title") or ""),
                    artist_unicode=str(item.get("artist_unicode") or ""),
                    title_unicode=str(item.get("title_unicode") or ""),
                    creator=str(item.get("creator") or ""),
                    mirror="nerinyan",
                    status_int=ranked_int,
                    modes=modes,
                    favourite_count=int(item.get("favourite_count") or 0),
                    play_count=int(item.get("play_count") or 0),
                    has_video=bool(item.get("video")),
                    min_star=min_star,
                    max_star=max_star,
                )
            )
        return results

    def search_track(
        self,
        artist: str,
        title: str,
        mode: str = "any",
        status_filter: str = "any",
        limit: int = 8,
        prefer_low_difficulty: bool = False,
        min_match_score: float = 0.58,
    ) -> tuple[list[BeatmapSet], list[str]]:
        """Search mirrors in order, returning scored BeatmapSets and any error strings."""
        clean_artist = clean_query_part(artist)
        clean_title = clean_query_part(title)
        query = f"{clean_artist} {clean_title}".strip() or f"{artist} {title}".strip()
        errors: list[str] = []

        handlers = {
            "osu.direct": self._search_osu_direct,
            "sayobot": self._search_sayobot,
            "catboy.best": self._search_catboy,
            "nerinyan": self._search_nerinyan,
        }

        candidates: dict[int, BeatmapSet] = {}
        for mirror in self.mirror_order:
            fn = handlers.get(mirror)
            if not fn:
                continue
            try:
                items = fn(query, mode, status_filter, limit)
                for bms in items:
                    bms.match_score = score_beatmap_match(artist, title, bms)
                    existing = candidates.get(bms.beatmapset_id)
                    if existing is None or bms.match_score > existing.match_score:
                        candidates[bms.beatmapset_id] = bms
                if candidates:
                    # We already got results from the highest-priority working mirror
                    break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, ValueError) as exc:
                errors.append(f"{mirror}: {exc}")

        if prefer_low_difficulty:
            # First ensure valid matches (meeting min_match_score) come before non-matches,
            # then prioritize lowest star rating among valid matches (unknown star sorts last).
            ranked = sorted(
                candidates.values(),
                key=lambda x: (
                    x.match_score >= min_match_score,
                    x.min_star is not None,
                    -(x.min_star if x.min_star is not None else 999.0),
                    x.match_score,
                    x.favourite_count,
                ),
                reverse=True,
            )
        else:
            ranked = sorted(
                candidates.values(),
                key=lambda x: (x.match_score, x.favourite_count),
                reverse=True,
            )
        return ranked, errors

    def _download_urls_for(self, beatmapset_id: int, no_video: bool, preferred_mirror: str) -> list[tuple[str, str]]:
        nv_flag = "1" if no_video else "0"
        sayo_type = "novideo" if no_video else "full"
        all_urls = {
            "osu.direct": [f"https://osu.direct/api/d/{beatmapset_id}?noVideo={nv_flag}"],
            "sayobot": [
                f"https://txy1.sayobot.cn/beatmaps/download/{sayo_type}/{beatmapset_id}",
                f"https://dl.sayobot.cn/beatmaps/download/{sayo_type}/{beatmapset_id}",
            ],
            "catboy.best": [
                f"https://catboy.best/d/{beatmapset_id}{'n' if no_video else ''}",
            ],
            "nerinyan": [
                f"https://api.nerinyan.moe/d/{beatmapset_id}?noVideo={nv_flag}",
            ],
        }
        ordered_mirrors = [preferred_mirror] + [m for m in self.mirror_order if m != preferred_mirror]
        out: list[tuple[str, str]] = []
        for m in ordered_mirrors:
            for url in all_urls.get(m, []):
                out.append((m, url))
        return out

    def download_osz(
        self,
        beatmapset: BeatmapSet,
        dest_dir: str | Path,
        no_video: bool = False,
    ) -> tuple[Path, str]:
        """Download .osz to dest_dir, trying fallback mirrors if needed."""
        target_dir = Path(dest_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        filename = sanitize_filename(
            f"{beatmapset.beatmapset_id} {beatmapset.artist} - {beatmapset.title}"
        ) + ".osz"
        final_path = target_dir / filename
        tmp_path = target_dir / (filename + ".part")

        errors: list[str] = []
        for mirror_name, url in self._download_urls_for(
            beatmapset.beatmapset_id, no_video, beatmapset.mirror
        ):
            for attempt in range(2):
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                try:
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        if resp.status != 200:
                            errors.append(f"{mirror_name}: HTTP {resp.status}")
                            break
                        with tmp_path.open("wb") as fp:
                            total_bytes = 0
                            while True:
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                fp.write(chunk)
                                total_bytes += len(chunk)
                        if total_bytes < 1024:
                            tmp_path.unlink(missing_ok=True)
                            errors.append(f"{mirror_name}: 檔案過小 ({total_bytes} bytes)")
                            break
                        # Quick ZIP signature check (.osz is a zip archive starting with PK)
                        with tmp_path.open("rb") as fp:
                            sig = fp.read(2)
                        if sig != b"PK":
                            tmp_path.unlink(missing_ok=True)
                            errors.append(f"{mirror_name}: 非有效 .osz 壓縮檔")
                            break
                        tmp_path.replace(final_path)
                        return final_path, mirror_name
                except urllib.error.HTTPError as exc:
                    tmp_path.unlink(missing_ok=True)
                    if exc.code in _RETRYABLE_HTTP_CODES and attempt == 0:
                        time.sleep(1.0)
                        continue
                    errors.append(f"{mirror_name}: {exc}")
                    break
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    tmp_path.unlink(missing_ok=True)
                    errors.append(f"{mirror_name}: {exc}")
                    break

        raise RuntimeError(
            f"無法下載 {beatmapset.beatmapset_id} ({'; '.join(errors)})"
        )
