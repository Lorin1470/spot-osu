"""Tkinter desktop GUI for Spotify to osu! Sync."""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from config import AppConfig, DownloadHistory, REPORT_PATH
from spotify_client import SpotifyClient, SpotifyError, Track, load_tracks_from_file
from sync_engine import SyncEngine

MODE_CHOICES = [
    ("全部模式", "any"),
    ("osu!standard", "osu"),
    ("osu!taiko", "taiko"),
    ("osu!catch", "fruits"),
    ("osu!mania", "mania"),
]

STATUS_CHOICES = [
    ("全部狀態", "any"),
    ("僅 Ranked", "ranked"),
    ("Ranked / Loved", "loved_or_ranked"),
]


class SpotifyToOsuGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("SpotOsu — Spotify 按讚歌曲 → osu! 譜面自動同步")
        self.root.geometry("840x710")
        self.root.minsize(740, 600)

        self.cfg = AppConfig.load()
        self.history = DownloadHistory()
        self.ui_queue: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.imported_file: Path | None = None

        self._init_vars()
        self._build_ui()
        self._refresh_login_status()
        self.root.after(100, self._drain_queue)

    def _init_vars(self) -> None:
        self.var_client_id = tk.StringVar(value=self.cfg.spotify_client_id)
        self.var_download_dir = tk.StringVar(value=self.cfg.download_dir)
        self.var_mode = tk.StringVar(value=self._label_for(MODE_CHOICES, self.cfg.game_mode))
        self.var_status = tk.StringVar(value=self._label_for(STATUS_CHOICES, self.cfg.status_filter))
        self.var_min_score = tk.DoubleVar(value=self.cfg.min_match_score)
        self.var_max_star = tk.StringVar(
            value=f"{self.cfg.max_min_star:.1f}" if self.cfg.max_min_star > 0 else ""
        )
        self.var_limit = tk.StringVar(value="")
        self.var_no_video = tk.BooleanVar(value=self.cfg.no_video)
        self.var_check_existing = tk.BooleanVar(value=self.cfg.check_existing_songs)
        self.var_prefer_low_diff = tk.BooleanVar(value=self.cfg.prefer_low_difficulty)
        self.var_auto_open = tk.BooleanVar(value=self.cfg.auto_open_osz)
        self.var_dry_run = tk.BooleanVar(value=False)
        self.var_force = tk.BooleanVar(value=False)
        self.var_login_status = tk.StringVar(value="檢查中...")
        self.var_imported_label = tk.StringVar(value="尚未選擇檔案")
        self.var_progress_text = tk.StringVar(value="就緒")

    @staticmethod
    def _label_for(choices: list[tuple[str, str]], value: str) -> str:
        for label, val in choices:
            if val == value:
                return label
        return choices[0][0]

    @staticmethod
    def _value_for(choices: list[tuple[str, str]], label: str) -> str:
        for lbl, val in choices:
            if lbl == label:
                return val
        return choices[0][1]

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill=tk.BOTH, expand=True)

        # Header
        header = ttk.Label(
            main,
            text="SpotOsu — Spotify 按讚歌曲 → osu! 譜面自動同步",
            font=("Microsoft JhengHei UI", 14, "bold"),
        )
        header.pack(anchor="w", pady=(0, 8))

        # --- Spotify Frame ---
        sp_frame = ttk.LabelFrame(main, text="1. Spotify 帳號設定（或改用離線歌單匯入）", padding=10)
        sp_frame.pack(fill=tk.X, pady=(0, 8))
        sp_frame.columnconfigure(1, weight=1)

        ttk.Label(sp_frame, text="Spotify Client ID：").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(sp_frame, textvariable=self.var_client_id).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(sp_frame, text="儲存設定", command=self._save_config).grid(row=0, column=2, padx=(0, 6))
        self.btn_login = ttk.Button(sp_frame, text="登入 Spotify", command=self._on_login)
        self.btn_login.grid(row=0, column=3, padx=(0, 4))
        self.btn_logout = ttk.Button(sp_frame, text="登出", command=self._on_logout)
        self.btn_logout.grid(row=0, column=4)

        ttk.Label(sp_frame, text="登入狀態：").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(sp_frame, textvariable=self.var_login_status, foreground="#1d6f42").grid(
            row=1, column=1, columnspan=4, sticky="w", pady=(6, 0)
        )

        ttk.Label(sp_frame, text="離線歌單檔案：").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Label(sp_frame, textvariable=self.var_imported_label, foreground="#555555").grid(
            row=2, column=1, columnspan=2, sticky="w", pady=(6, 0)
        )
        ttk.Button(
            sp_frame, text="選擇 CSV / JSON / TXT...", command=self._choose_import_file
        ).grid(row=2, column=3, columnspan=2, sticky="e", pady=(6, 0))

        # --- osu! Settings Frame ---
        osu_frame = ttk.LabelFrame(main, text="2. osu! 譜面下載設定", padding=10)
        osu_frame.pack(fill=tk.X, pady=(0, 8))
        osu_frame.columnconfigure(1, weight=1)

        ttk.Label(osu_frame, text="下載資料夾：").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(osu_frame, textvariable=self.var_download_dir).grid(row=0, column=1, columnspan=3, sticky="ew", padx=(0, 6))
        ttk.Button(osu_frame, text="瀏覽...", command=self._browse_dir).grid(row=0, column=4)

        ttk.Label(osu_frame, text="遊戲模式：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Combobox(
            osu_frame,
            textvariable=self.var_mode,
            values=[lbl for lbl, _ in MODE_CHOICES],
            state="readonly",
            width=16,
        ).grid(row=1, column=1, sticky="w", pady=(8, 0))

        ttk.Label(osu_frame, text="譜面狀態：").grid(row=1, column=2, sticky="e", padx=(12, 6), pady=(8, 0))
        ttk.Combobox(
            osu_frame,
            textvariable=self.var_status,
            values=[lbl for lbl, _ in STATUS_CHOICES],
            state="readonly",
            width=16,
        ).grid(row=1, column=3, sticky="w", pady=(8, 0))

        ttk.Label(osu_frame, text="上限首數：").grid(row=2, column=0, sticky="w", pady=(8, 0))
        limit_box = ttk.Frame(osu_frame)
        limit_box.grid(row=2, column=1, sticky="w", pady=(8, 0))
        ttk.Entry(limit_box, textvariable=self.var_limit, width=8).pack(side=tk.LEFT)
        ttk.Label(limit_box, text="（留空＝全部）", foreground="#666666").pack(side=tk.LEFT, padx=(4, 0))

        ttk.Label(osu_frame, text="最低相似度：").grid(row=2, column=2, sticky="e", padx=(12, 6), pady=(8, 0))
        score_box = ttk.Frame(osu_frame)
        score_box.grid(row=2, column=3, sticky="w", pady=(8, 0))
        ttk.Spinbox(
            score_box, from_=0.30, to=0.95, increment=0.05, textvariable=self.var_min_score, width=6
        ).pack(side=tk.LEFT)
        ttk.Label(score_box, text="  最高起始★：", foreground="#444444").pack(side=tk.LEFT)
        ttk.Entry(score_box, textvariable=self.var_max_star, width=5).pack(side=tk.LEFT)
        ttk.Label(score_box, text="（留空＝不限）", foreground="#666666").pack(side=tk.LEFT, padx=(3, 0))

        checks = ttk.Frame(osu_frame)
        checks.grid(row=3, column=0, columnspan=5, sticky="w", pady=(8, 0))
        ttk.Checkbutton(checks, text="先比對本機現有譜面", variable=self.var_check_existing).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(checks, text="低難度優先（星數較低）", variable=self.var_prefer_low_diff).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(checks, text="不含背景影片 (no-video)", variable=self.var_no_video).pack(side=tk.LEFT, padx=(0, 14))

        checks2 = ttk.Frame(osu_frame)
        checks2.grid(row=4, column=0, columnspan=5, sticky="w", pady=(4, 0))
        ttk.Checkbutton(checks2, text="下載後自動開啟 .osz 匯入 osu!", variable=self.var_auto_open).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(checks2, text="僅預覽不下載", variable=self.var_dry_run).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(checks2, text="強制重抓已下載", variable=self.var_force).pack(side=tk.LEFT)

        # --- Action Bar ---
        actions = ttk.Frame(main)
        actions.pack(fill=tk.X, pady=(2, 6))

        self.btn_sync_spotify = ttk.Button(
            actions, text="▶ 同步 Spotify 按讚歌曲", command=self._start_spotify_sync
        )
        self.btn_sync_spotify.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_sync_file = ttk.Button(
            actions, text="▶ 同步已選檔案", command=self._start_file_sync, state=tk.DISABLED
        )
        self.btn_sync_file.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_cancel = ttk.Button(actions, text="⏹ 中止", command=self._cancel_sync, state=tk.DISABLED)
        self.btn_cancel.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(actions, text="開啟下載資料夾", command=self._open_download_dir).pack(side=tk.RIGHT)
        ttk.Button(actions, text="開啟未下載清單", command=self._open_report).pack(side=tk.RIGHT, padx=(0, 6))
        ttk.Button(actions, text="清除日誌", command=self._clear_log).pack(side=tk.RIGHT, padx=(0, 6))

        # --- Progress Bar ---
        prog_frame = ttk.Frame(main)
        prog_frame.pack(fill=tk.X, pady=(0, 6))
        self.progress = ttk.Progressbar(prog_frame, mode="determinate")
        self.progress.pack(fill=tk.X, side=tk.LEFT, expand=True, padx=(0, 8))
        ttk.Label(prog_frame, textvariable=self.var_progress_text, width=22, anchor="e").pack(side=tk.RIGHT)

        # --- Log Output ---
        log_frame = ttk.LabelFrame(main, text="執行日誌", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True)
        self.log_box = scrolledtext.ScrolledText(
            log_frame, wrap=tk.WORD, font=("Consolas", 9), state=tk.DISABLED
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self.log_box.tag_config("ok", foreground="#1a7f37")
        self.log_box.tag_config("warn", foreground="#9a6700")
        self.log_box.tag_config("err", foreground="#cf222e")

    def _collect_config(self) -> AppConfig:
        self.cfg.spotify_client_id = self.var_client_id.get().strip()
        self.cfg.download_dir = self.var_download_dir.get().strip()
        self.cfg.game_mode = self._value_for(MODE_CHOICES, self.var_mode.get())
        self.cfg.status_filter = self._value_for(STATUS_CHOICES, self.var_status.get())
        self.cfg.min_match_score = float(self.var_min_score.get())
        raw_star = self.var_max_star.get().strip()
        try:
            self.cfg.max_min_star = max(0.0, float(raw_star)) if raw_star else 0.0
        except ValueError:
            self.cfg.max_min_star = 0.0
        self.cfg.no_video = bool(self.var_no_video.get())
        self.cfg.check_existing_songs = bool(self.var_check_existing.get())
        self.cfg.prefer_low_difficulty = bool(self.var_prefer_low_diff.get())
        self.cfg.auto_open_osz = bool(self.var_auto_open.get())
        return self.cfg

    def _save_config(self) -> None:
        self._collect_config().save()
        self._refresh_login_status()
        self._append_log("設定已儲存至 config.json。", "ok")

    def _refresh_login_status(self) -> None:
        client = SpotifyClient(self.var_client_id.get().strip(), self.cfg.spotify_redirect_uri)
        if client.has_valid_session():
            self.var_login_status.set("已登入（有快取憑證）")
        elif self.var_client_id.get().strip():
            self.var_login_status.set("尚未登入，請點選「登入 Spotify」")
        else:
            self.var_login_status.set("未設定 Client ID（仍可使用離線歌單檔案匯入）")

    def _browse_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.var_download_dir.get() or str(Path.home()))
        if chosen:
            self.var_download_dir.set(chosen)

    def _open_download_dir(self) -> None:
        target = Path(self.var_download_dir.get().strip())
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]

    def _open_report(self) -> None:
        if not REPORT_PATH.exists():
            messagebox.showinfo("尚未產生報告", "目前還沒有未下載清單（last_sync_report.txt）。")
            return
        if os.name == "nt":
            os.startfile(str(REPORT_PATH))  # type: ignore[attr-defined]

    def _choose_import_file(self) -> None:
        chosen = filedialog.askopenfilename(
            title="選擇歌單檔案",
            filetypes=[
                ("支援的歌單格式", "*.csv *.json *.txt"),
                ("CSV 檔案", "*.csv"),
                ("JSON 檔案", "*.json"),
                ("純文字檔案", "*.txt"),
                ("所有檔案", "*.*"),
            ],
        )
        if chosen:
            self.imported_file = Path(chosen)
            self.var_imported_label.set(self.imported_file.name)
            self.btn_sync_file.configure(state=tk.NORMAL)
            self._append_log(f"已選擇歌單檔案：{self.imported_file}")

    def _append_log(self, text: str, tag: str | None = None) -> None:
        if tag is None:
            if "✅" in text:
                tag = "ok"
            elif "⚠️" in text:
                tag = "warn"
            elif "❌" in text:
                tag = "err"
        self.log_box.configure(state=tk.NORMAL)
        if tag:
            self.log_box.insert(tk.END, text + "\n", tag)
        else:
            self.log_box.insert(tk.END, text + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _clear_log(self) -> None:
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def _set_running(self, running: bool) -> None:
        state = tk.DISABLED if running else tk.NORMAL
        self.btn_sync_spotify.configure(state=state)
        self.btn_login.configure(state=state)
        self.btn_logout.configure(state=state)
        if not running and self.imported_file:
            self.btn_sync_file.configure(state=tk.NORMAL)
        else:
            self.btn_sync_file.configure(state=tk.DISABLED)
        self.btn_cancel.configure(state=tk.NORMAL if running else tk.DISABLED)

    def _on_login(self) -> None:
        self._save_config()
        client_id = self.cfg.spotify_client_id
        if not client_id:
            messagebox.showwarning("缺少 Client ID", "請先輸入 Spotify Developer App 的 Client ID。")
            return
        self._set_running(True)

        def worker() -> None:
            try:
                client = SpotifyClient(client_id, self.cfg.spotify_redirect_uri)
                profile = client.login(status_cb=lambda m: self.ui_queue.put(("log", m)))
                name = profile.get("display_name") or profile.get("id") or "使用者"
                self.ui_queue.put(("log", f"✅ Spotify 登入成功：{name}"))
                self.ui_queue.put(("login_status", f"已登入：{name}"))
            except SpotifyError as exc:
                self.ui_queue.put(("log", f"❌ {exc}"))
                self.ui_queue.put(("login_status", "登入失敗"))
            finally:
                self.ui_queue.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _on_logout(self) -> None:
        client = SpotifyClient(self.var_client_id.get().strip(), self.cfg.spotify_redirect_uri)
        client.logout()
        self._refresh_login_status()
        self._append_log("已清除 Spotify 登入憑證。")

    def _parse_limit(self) -> int | None:
        raw = self.var_limit.get().strip()
        if not raw:
            return None
        try:
            val = int(raw)
            return val if val > 0 else None
        except ValueError:
            messagebox.showwarning("格式錯誤", "「上限首數」請輸入正整數或留空。")
            return -1

    def _start_spotify_sync(self) -> None:
        limit = self._parse_limit()
        if limit == -1:
            return
        cfg = self._collect_config()
        cfg.save()
        if not cfg.spotify_client_id:
            messagebox.showwarning("尚未設定 Spotify", "請先填入 Client ID 並登入，或改用離線歌單檔案。")
            return

        self.cancel_event.clear()
        self._set_running(True)
        self.progress.configure(value=0, maximum=100)
        self.var_progress_text.set("讀取 Spotify 中...")

        dry_run = bool(self.var_dry_run.get())
        force = bool(self.var_force.get())

        def worker() -> None:
            try:
                sp = SpotifyClient(cfg.spotify_client_id, cfg.spotify_redirect_uri)
                self.ui_queue.put(("log", "正在抓取 Spotify 按讚歌曲..."))
                tracks = sp.fetch_liked_songs(
                    limit=limit,
                    progress_cb=lambda cur, tot: self.ui_queue.put(
                        ("progress_text", f"讀取歌曲 {cur}/{tot}")
                    ),
                )
                self.ui_queue.put(("log", f"共取得 {len(tracks)} 首按讚歌曲，開始搜尋 osu! 譜面..."))
                self._run_engine(cfg, tracks, dry_run, force)
            except SpotifyError as exc:
                self.ui_queue.put(("log", f"❌ {exc}"))
            except Exception as exc:  # noqa: BLE001
                self.ui_queue.put(("log", f"❌ 發生錯誤：{exc}"))
            finally:
                self.ui_queue.put(("done", None))

        self.worker_thread = threading.Thread(target=worker, daemon=True)
        self.worker_thread.start()

    def _start_file_sync(self) -> None:
        if not self.imported_file:
            return
        limit = self._parse_limit()
        if limit == -1:
            return
        cfg = self._collect_config()
        cfg.save()

        try:
            tracks = load_tracks_from_file(self.imported_file)
            if limit is not None:
                tracks = tracks[:limit]
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("讀取檔案失敗", str(exc))
            return

        if not tracks:
            messagebox.showinfo("沒有歌曲", "選擇的檔案中找不到任何歌曲資料。")
            return

        self.cancel_event.clear()
        self._set_running(True)
        self.progress.configure(value=0, maximum=len(tracks))
        self.var_progress_text.set(f"0 / {len(tracks)}")

        dry_run = bool(self.var_dry_run.get())
        force = bool(self.var_force.get())

        def worker() -> None:
            try:
                self.ui_queue.put(("log", f"已載入 {len(tracks)} 首歌曲，開始搜尋 osu! 譜面..."))
                self._run_engine(cfg, tracks, dry_run, force)
            except Exception as exc:  # noqa: BLE001
                self.ui_queue.put(("log", f"❌ 發生錯誤：{exc}"))
            finally:
                self.ui_queue.put(("done", None))

        self.worker_thread = threading.Thread(target=worker, daemon=True)
        self.worker_thread.start()

    def _run_engine(self, cfg: AppConfig, tracks: list[Track], dry_run: bool, force: bool) -> None:
        engine = SyncEngine(cfg, DownloadHistory())
        summary = engine.sync_tracks(
            tracks,
            dry_run=dry_run,
            force=force,
            cancel_event=self.cancel_event,
            log_cb=lambda m: self.ui_queue.put(("log", m)),
            progress_cb=lambda cur, tot, _item: self.ui_queue.put(("progress", (cur, tot))),
        )
        summary_msg = (
            f"=== 完成 === 總計 {summary.total}｜下載 {summary.downloaded}｜"
            f"跳過 {summary.skipped}｜預覽 {summary.dry_run}｜"
            f"未找到 {summary.not_found}｜錯誤 {summary.errors}"
        )
        self.ui_queue.put(("log", summary_msg))
        self.ui_queue.put(("progress_text", "已完成"))

    def _cancel_sync(self) -> None:
        self.cancel_event.set()
        self._append_log("正在中止，等待目前歌曲完成...")

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "login_status":
                    self.var_login_status.set(payload)
                elif kind == "progress_text":
                    self.var_progress_text.set(payload)
                elif kind == "progress":
                    cur, tot = payload
                    self.progress.configure(maximum=max(tot, 1), value=cur)
                    self.var_progress_text.set(f"{cur} / {tot}")
                elif kind == "done":
                    self._set_running(False)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)


def launch_gui() -> None:
    root = tk.Tk()
    SpotifyToOsuGUI(root)
    root.mainloop()
