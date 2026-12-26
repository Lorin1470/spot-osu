"""Spotify OAuth 2.0 PKCE client and offline track list importer (stdlib only)."""

from __future__ import annotations

import base64
import csv
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from config import TOKEN_PATH

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_LIKED_URL = "https://api.spotify.com/v1/me/tracks"
SPOTIFY_ME_URL = "https://api.spotify.com/v1/me"
SCOPES = "user-library-read"


@dataclass(frozen=True)
class Track:
    artist: str
    title: str
    track_id: str = ""
    album: str = ""
    added_at: str = ""

    @property
    def key(self) -> str:
        if self.track_id:
            return f"spotify:{self.track_id}"
        return f"text:{self.artist.lower().strip()}::{self.title.lower().strip()}"

    @property
    def display(self) -> str:
        return f"{self.artist} - {self.title}" if self.artist else self.title


class SpotifyError(RuntimeError):
    """Raised on Spotify auth or API failures."""


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _post_form(url: str, data: dict[str, str]) -> dict:
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "spotify-to-osu/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SpotifyError(f"Spotify token 請求失敗 (HTTP {exc.code}): {body}") from exc
    except urllib.error.URLError as exc:
        raise SpotifyError(f"無法連線至 Spotify: {exc.reason}") from exc


def _get_json(url: str, access_token: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "User-Agent": "spotify-to-osu/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 403 and "premium subscription required" in body.lower():
            raise SpotifyError(
                "Spotify API 拒絕存取 (HTTP 403)：Spotify 要求 Developer App 的擁有者帳號必須有有效 Premium 訂閱。\n"
                "👉 免 Premium 替代方案：可先到 https://exportify.net/ 匯出 Liked Songs 的 CSV 檔，"
                "再回到本軟體用「選擇 CSV / JSON / TXT...」直接批量抓 osu! 譜面！"
            ) from exc
        raise SpotifyError(f"Spotify API 失敗 (HTTP {exc.code}): {body}") from exc
    except urllib.error.URLError as exc:
        raise SpotifyError(f"無法連線至 Spotify API: {exc.reason}") from exc


class SpotifyClient:
    """Zero-dependency Spotify client using Authorization Code with PKCE."""

    def __init__(
        self,
        client_id: str,
        redirect_uri: str = "http://127.0.0.1:8888/callback",
        token_path: Path = TOKEN_PATH,
    ) -> None:
        self.client_id = client_id.strip()
        self.redirect_uri = redirect_uri.strip()
        self.token_path = token_path
        self._token_data: dict | None = None
        self._load_token()

    def _load_token(self) -> None:
        if not self.token_path.exists():
            return
        try:
            self._token_data = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._token_data = None

    def _save_token(self, token_data: dict) -> None:
        token_data = dict(token_data)
        token_data["expires_at"] = time.time() + int(token_data.get("expires_in", 3600)) - 60
        token_data["client_id"] = self.client_id
        if "refresh_token" not in token_data and self._token_data:
            old_refresh = self._token_data.get("refresh_token")
            if old_refresh:
                token_data["refresh_token"] = old_refresh
        self._token_data = token_data
        self.token_path.write_text(
            json.dumps(token_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def has_valid_session(self) -> bool:
        if not self._token_data:
            return False
        if self._token_data.get("client_id") and self._token_data["client_id"] != self.client_id:
            return False
        return bool(self._token_data.get("access_token") or self._token_data.get("refresh_token"))

    def logout(self) -> None:
        self._token_data = None
        if self.token_path.exists():
            self.token_path.unlink(missing_ok=True)

    def _ensure_access_token(self) -> str:
        if not self.client_id:
            raise SpotifyError("尚未設定 Spotify Client ID。")
        if not self._token_data:
            raise SpotifyError("尚未登入 Spotify，請先執行登入授權。")
        if time.time() < float(self._token_data.get("expires_at", 0)):
            return self._token_data["access_token"]
        refresh_token = self._token_data.get("refresh_token")
        if not refresh_token:
            raise SpotifyError("登入憑證已過期，請重新登入 Spotify。")
        new_data = _post_form(
            SPOTIFY_TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
            },
        )
        self._save_token(new_data)
        return self._token_data["access_token"]  # type: ignore[index]

    def login(
        self,
        timeout: int = 180,
        status_cb: Callable[[str], None] | None = None,
    ) -> dict:
        if not self.client_id:
            raise SpotifyError("請先填入 Spotify Client ID。")

        parsed = urllib.parse.urlparse(self.redirect_uri)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8888
        expected_path = parsed.path or "/callback"

        verifier, challenge = _generate_pkce_pair()
        state = secrets.token_urlsafe(16)
        result: dict[str, str | None] = {"code": None, "error": None, "state": None}
        done = threading.Event()

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                req_url = urllib.parse.urlparse(self.path)
                if req_url.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(req_url.query)
                result["code"] = (qs.get("code") or [None])[0]
                result["error"] = (qs.get("error") or [None])[0]
                result["state"] = (qs.get("state") or [None])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                if result["code"]:
                    html = (
                        "<html><body style='font-family:sans-serif;text-align:center;padding:40px;'>"
                        "<h2>✅ Spotify 授權成功！</h2>"
                        "<p>您可以關閉此分頁並回到軟體視窗。</p></body></html>"
                    )
                else:
                    html = (
                        "<html><body style='font-family:sans-serif;text-align:center;padding:40px;'>"
                        f"<h2>❌ 授權失敗：{result['error']}</h2>"
                        "<p>請關閉此分頁並重試。</p></body></html>"
                    )
                self.wfile.write(html.encode("utf-8"))
                done.set()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        try:
            server = http.server.HTTPServer((host, port), CallbackHandler)
        except OSError as exc:
            raise SpotifyError(
                f"無法開啟本機回呼伺服器 {host}:{port} ({exc})。請確認該連接埠未被佔用。"
            ) from exc

        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "state": state,
            "scope": SCOPES,
        }
        auth_url = f"{SPOTIFY_AUTH_URL}?{urllib.parse.urlencode(params)}"
        if status_cb:
            status_cb("已開啟瀏覽器，請在 Spotify 頁面點選「同意授權」...")
        webbrowser.open(auth_url)

        try:
            if not done.wait(timeout=timeout):
                raise SpotifyError("等待 Spotify 授權逾時，請再試一次。")
        finally:
            server.shutdown()
            server.server_close()

        if result["error"]:
            raise SpotifyError(f"Spotify 授權被拒絕：{result['error']}")
        if result["state"] != state or not result["code"]:
            raise SpotifyError("Spotify 授權回應驗證失敗 (state 不符)。")

        token_data = _post_form(
            SPOTIFY_TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "code": result["code"],
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "code_verifier": verifier,
            },
        )
        self._save_token(token_data)
        return self.get_profile()

    def get_profile(self) -> dict:
        token = self._ensure_access_token()
        return _get_json(SPOTIFY_ME_URL, token)

    def fetch_liked_songs(
        self,
        limit: int | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> list[Track]:
        token = self._ensure_access_token()
        tracks: list[Track] = []
        offset = 0
        page_size = 50
        total = 0

        while True:
            fetch_size = page_size
            if limit is not None:
                remaining = limit - len(tracks)
                if remaining <= 0:
                    break
                fetch_size = min(page_size, remaining)

            url = f"{SPOTIFY_LIKED_URL}?limit={fetch_size}&offset={offset}"
            data = _get_json(url, token)
            if total == 0:
                total = int(data.get("total", 0))
                if limit is not None:
                    total = min(total, limit)

            items = data.get("items", [])
            if not items:
                break

            for item in items:
                track_obj = item.get("track") or {}
                if not track_obj:
                    continue
                name = (track_obj.get("name") or "").strip()
                artists = [
                    (a.get("name") or "").strip()
                    for a in track_obj.get("artists", [])
                    if a.get("name")
                ]
                artist = artists[0] if artists else ""
                if not name:
                    continue
                tracks.append(
                    Track(
                        artist=artist,
                        title=name,
                        track_id=str(track_obj.get("id") or ""),
                        album=(track_obj.get("album") or {}).get("name") or "",
                        added_at=str(item.get("added_at") or ""),
                    )
                )

            if progress_cb:
                progress_cb(len(tracks), total or len(tracks))

            offset += len(items)
            if not data.get("next"):
                break

        return tracks


def load_tracks_from_file(path: str | Path) -> list[Track]:
    """Import tracks from CSV (e.g. Exportify), JSON, or plain text ('Artist - Title')."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"找不到檔案：{file_path}")

    suffix = file_path.suffix.lower()
    raw_text = file_path.read_text(encoding="utf-8-sig")
    tracks: list[Track] = []

    if suffix == ".csv":
        reader = csv.DictReader(raw_text.splitlines())
        for row in reader:
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            title = norm.get("track name") or norm.get("title") or norm.get("song") or norm.get("name") or ""
            artist = norm.get("artist name(s)") or norm.get("artist") or norm.get("artists") or ""
            if "," in artist:
                artist = artist.split(",", 1)[0].strip()
            if ";" in artist:
                artist = artist.split(";", 1)[0].strip()
            track_id = norm.get("track uri") or norm.get("track id") or norm.get("id") or ""
            if track_id.startswith("spotify:track:"):
                track_id = track_id.split(":")[-1]
            album = norm.get("album name") or norm.get("album") or ""
            if title:
                tracks.append(Track(artist=artist, title=title, track_id=track_id, album=album))
        return tracks

    if suffix == ".json":
        data = json.loads(raw_text)
        items = data.get("items", data) if isinstance(data, dict) else data
        for item in items:
            if isinstance(item, dict):
                t = item.get("track", item)
                title = (t.get("title") or t.get("name") or "").strip()
                artist = (t.get("artist") or "").strip()
                if not artist and isinstance(t.get("artists"), list) and t["artists"]:
                    first = t["artists"][0]
                    artist = first.get("name", "") if isinstance(first, dict) else str(first)
                if title:
                    tracks.append(
                        Track(
                            artist=artist,
                            title=title,
                            track_id=str(t.get("id") or ""),
                            album=str(t.get("album") or ""),
                        )
                    )
        return tracks

    # Plain text: one song per line ("Artist - Title" or just "Title")
    for line in raw_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if " - " in line:
            artist, title = line.split(" - ", 1)
            tracks.append(Track(artist=artist.strip(), title=title.strip()))
        else:
            tracks.append(Track(artist="", title=line))
    return tracks
