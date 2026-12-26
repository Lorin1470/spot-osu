"""Command-line interface for Spotify to osu! Sync."""

from __future__ import annotations

import argparse
import sys

from config import AppConfig, DownloadHistory
from osu_client import OsuMirrorClient
from spotify_client import SpotifyClient, SpotifyError, load_tracks_from_file
from sync_engine import SyncEngine


def _print_summary(summary) -> None:
    print("\n=== 同步完成 ===")
    print(f"總計：{summary.total}")
    print(f"已下載：{summary.downloaded}")
    print(f"已跳過：{summary.skipped}")
    if summary.dry_run:
        print(f"預覽匹配：{summary.dry_run}")
    print(f"找不到 / 分數過低：{summary.not_found}")
    print(f"錯誤：{summary.errors}")
    if getattr(summary, "report_path", ""):
        print(f"未下載清單：{summary.report_path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spotify-to-osu",
        description="自動抓取 Spotify 按讚歌曲，並從 osu! 鏡像站搜尋下載對應 .osz 譜面。",
    )
    sub = parser.add_subparsers(dest="command")

    # login
    p_login = sub.add_parser("login", help="透過瀏覽器授權登入 Spotify (OAuth PKCE)")
    p_login.add_argument("--client-id", help="Spotify App Client ID")

    # sync
    p_sync = sub.add_parser("sync", help="抓取 Spotify 按讚歌曲並自動下載 osu! 譜面")
    p_sync.add_argument("--limit", type=int, default=None, help="最多抓取幾首歌曲")
    p_sync.add_argument("--mode", choices=["any", "osu", "taiko", "fruits", "mania"], help="篩選遊戲模式")
    p_sync.add_argument("--status", choices=["any", "ranked", "loved_or_ranked"], help="篩選譜面狀態")
    p_sync.add_argument("--no-video", action="store_true", help="下載不含背景影片的 .osz")
    p_sync.add_argument("--dry-run", action="store_true", help="僅預覽搜尋與匹配結果，不實際下載")
    p_sync.add_argument("--force", action="store_true", help="忽略已下載紀錄，強制重新下載")
    p_sync.add_argument("--out", help="指定下載資料夾（預設使用設定中的 osu! Songs）")
    p_sync.add_argument("--min-score", type=float, help="最低匹配分數門檻 (0.0~1.0)")
    p_sync.add_argument("--no-check-existing", action="store_true", help="停用本機現有譜面預先比對")
    p_sync.add_argument("--prefer-low-diff", action="store_true", help="優先選擇最低難度（星數較低）的譜面")
    p_sync.add_argument("--max-star", type=float, help="最低難度上限（星數），例如 4.0（0＝不限制）")
    p_sync.add_argument("--auto-open", action="store_true", help="下載後自動開啟 .osz 匯入 osu!")

    # import-file
    p_imp = sub.add_parser("import-file", help="從 CSV / JSON / TXT 歌單檔批量下載 osu! 譜面")
    p_imp.add_argument("file", help="歌單檔案路徑（支援 Exportify CSV、JSON、每行「歌手 - 歌名」的 TXT）")
    p_imp.add_argument("--limit", type=int, default=None, help="最多處理幾首歌曲")
    p_imp.add_argument("--mode", choices=["any", "osu", "taiko", "fruits", "mania"], help="篩選遊戲模式")
    p_imp.add_argument("--status", choices=["any", "ranked", "loved_or_ranked"], help="篩選譜面狀態")
    p_imp.add_argument("--no-video", action="store_true", help="下載不含背景影片的 .osz")
    p_imp.add_argument("--dry-run", action="store_true", help="僅預覽搜尋與匹配結果，不實際下載")
    p_imp.add_argument("--force", action="store_true", help="忽略已下載紀錄，強制重新下載")
    p_imp.add_argument("--out", help="指定下載資料夾")
    p_imp.add_argument("--min-score", type=float, help="最低匹配分數門檻 (0.0~1.0)")
    p_imp.add_argument("--no-check-existing", action="store_true", help="停用本機現有譜面預先比對")
    p_imp.add_argument("--prefer-low-diff", action="store_true", help="優先選擇最低難度（星數較低）的譜面")
    p_imp.add_argument("--max-star", type=float, help="最低難度上限（星數），例如 4.0（0＝不限制）")

    # search
    p_search = sub.add_parser("search", help="直接測試搜尋單首歌曲的 osu! 譜面")
    p_search.add_argument("query", help="關鍵字，例如：'YOASOBI - Idol'")
    p_search.add_argument("--mode", choices=["any", "osu", "taiko", "fruits", "mania"], default="any")
    p_search.add_argument("--status", choices=["any", "ranked", "loved_or_ranked"], default="any")
    p_search.add_argument("--limit", type=int, default=5)
    p_search.add_argument("--prefer-low-diff", action="store_true", help="優先選擇最低難度（星數較低）的譜面")
    p_search.add_argument("--download", action="store_true", help="直接下載最佳匹配的譜面")
    p_search.add_argument("--no-video", action="store_true", help="下載不含背景影片的 .osz")

    # config
    p_cfg = sub.add_parser("config", help="檢視或修改設定檔 (config.json)")
    p_cfg.add_argument("--client-id", help="設定 Spotify Client ID")
    p_cfg.add_argument("--download-dir", help="設定下載資料夾 / osu! Songs 路徑")
    p_cfg.add_argument("--mode", choices=["any", "osu", "taiko", "fruits", "mania"])
    p_cfg.add_argument("--status", choices=["any", "ranked", "loved_or_ranked"])
    p_cfg.add_argument("--no-video", choices=["true", "false"])
    p_cfg.add_argument("--check-existing", choices=["true", "false"])
    p_cfg.add_argument("--prefer-low-diff", choices=["true", "false"])
    p_cfg.add_argument("--max-star", type=float)
    p_cfg.add_argument("--min-score", type=float)

    return parser


def _apply_common_overrides(cfg: AppConfig, args) -> AppConfig:
    if getattr(args, "mode", None):
        cfg.game_mode = args.mode
    if getattr(args, "status", None):
        cfg.status_filter = args.status
    if getattr(args, "no_video", False):
        cfg.no_video = True
    if getattr(args, "out", None):
        cfg.download_dir = args.out
    if getattr(args, "min_score", None) is not None:
        cfg.min_match_score = args.min_score
    if getattr(args, "no_check_existing", False):
        cfg.check_existing_songs = False
    if getattr(args, "prefer_low_diff", False):
        cfg.prefer_low_difficulty = True
    if getattr(args, "max_star", None) is not None:
        cfg.max_min_star = max(0.0, float(args.max_star))
    if getattr(args, "auto_open", False):
        cfg.auto_open_osz = True
    return cfg


def run_cli(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = AppConfig.load()

    if args.command == "config":
        changed = False
        if args.client_id is not None:
            cfg.spotify_client_id = args.client_id.strip()
            changed = True
        if args.download_dir is not None:
            cfg.download_dir = args.download_dir.strip()
            changed = True
        if args.mode is not None:
            cfg.game_mode = args.mode
            changed = True
        if args.status is not None:
            cfg.status_filter = args.status
            changed = True
        if args.no_video is not None:
            cfg.no_video = args.no_video == "true"
            changed = True
        if args.check_existing is not None:
            cfg.check_existing_songs = args.check_existing == "true"
            changed = True
        if args.prefer_low_diff is not None:
            cfg.prefer_low_difficulty = args.prefer_low_diff == "true"
            changed = True
        if args.max_star is not None:
            cfg.max_min_star = max(0.0, float(args.max_star))
            changed = True
        if args.min_score is not None:
            cfg.min_match_score = args.min_score
            changed = True
        if changed:
            cfg.save()
            print("✅ 設定已儲存。")
        print(f"Spotify Client ID : {cfg.spotify_client_id or '(未設定)'}")
        print(f"Redirect URI      : {cfg.spotify_redirect_uri}")
        print(f"下載資料夾        : {cfg.download_dir}")
        print(f"鏡像站順序        : {', '.join(cfg.mirror_order)}")
        print(f"遊戲模式          : {cfg.game_mode}")
        print(f"譜面狀態          : {cfg.status_filter}")
        print(f"無影片 (no-video) : {cfg.no_video}")
        print(f"先比對現有譜面    : {cfg.check_existing_songs}")
        print(f"低難度優先        : {cfg.prefer_low_difficulty}")
        print(f"最低難度上限 (★)  : {cfg.max_min_star if cfg.max_min_star > 0 else '不限制'}")
        print(f"最低匹配分數      : {cfg.min_match_score}")
        return 0

    if args.command == "login":
        if args.client_id:
            cfg.spotify_client_id = args.client_id.strip()
            cfg.save()
        client = SpotifyClient(cfg.spotify_client_id, cfg.spotify_redirect_uri)
        try:
            profile = client.login(status_cb=print)
            print(f"✅ 已登入 Spotify：{profile.get('display_name') or profile.get('id')}")
            return 0
        except SpotifyError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 1

    if args.command == "search":
        if " - " in args.query:
            artist, title = args.query.split(" - ", 1)
        else:
            artist, title = "", args.query
        osu = OsuMirrorClient(mirror_order=cfg.mirror_order)
        results, errors = osu.search_track(
            artist=artist.strip(),
            title=title.strip(),
            mode=args.mode,
            status_filter=args.status,
            limit=args.limit,
            prefer_low_difficulty=args.prefer_low_diff,
            min_match_score=cfg.min_match_score,
        )
        if not results:
            print("找不到任何譜面。", "; ".join(errors))
            return 1
        for i, bms in enumerate(results, start=1):
            print(f"{i}. {bms.display} | 分數 {bms.match_score:.2f} | 來源 {bms.mirror}")
        if args.download:
            best = results[0]
            path, used = osu.download_osz(best, cfg.download_dir, no_video=args.no_video)
            print(f"\n✅ 已下載至：{path} (來源 {used})")
        return 0

    if args.command == "sync":
        _apply_common_overrides(cfg, args)
        client = SpotifyClient(cfg.spotify_client_id, cfg.spotify_redirect_uri)
        try:
            print("正在讀取 Spotify 按讚歌曲...")
            tracks = client.fetch_liked_songs(
                limit=args.limit,
                progress_cb=lambda cur, tot: print(f"  已讀取 {cur}/{tot} 首", end="\r"),
            )
            print(f"\n共取得 {len(tracks)} 首按讚歌曲。")
        except SpotifyError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 1

        engine = SyncEngine(cfg, DownloadHistory())
        summary = engine.sync_tracks(
            tracks,
            dry_run=args.dry_run,
            force=args.force,
            log_cb=print,
        )
        _print_summary(summary)
        return 0

    if args.command == "import-file":
        _apply_common_overrides(cfg, args)
        tracks = load_tracks_from_file(args.file)
        if args.limit is not None:
            tracks = tracks[: args.limit]
        print(f"從檔案讀取 {len(tracks)} 首歌曲。")
        engine = SyncEngine(cfg, DownloadHistory())
        summary = engine.sync_tracks(
            tracks,
            dry_run=args.dry_run,
            force=args.force,
            log_cb=print,
        )
        _print_summary(summary)
        return 0

    parser.print_help()
    return 0
