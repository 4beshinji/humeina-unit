"""ニュース読み上げ CLI。"""

from __future__ import annotations

import asyncio

import typer

from . import common


def news(
    action: str = typer.Argument("daily", help="daily（日次サマリ） / check（速報チェック）"),
    provider: str | None = typer.Option(None, "--provider", "-p", help=common.PROVIDER_HELP),
    output: str | None = typer.Option(
        None, "--output", "-o", help="daily の音声を保存する WAV パス（指定時は再生しない）"
    ),
    gemini_key: str | None = typer.Option(
        None,
        "--gemini-key",
        envvar="GEMINI_API_KEY",
        help="Gemini APIキー（設定したLLMが使えない時のフォールバック先に追加）",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """ニュース読み上げ（optional extra ``news`` が必要）."""

    if action not in {"daily", "check"}:
        typer.echo(f"Unknown action: {action}（daily / check のいずれか）", err=True)
        raise typer.Exit(1)

    common.require_extra("news", "feedparser")
    common.setup_logging(verbose)
    config = common.load_config()

    async def _run() -> None:
        scheduler = common.create_news_scheduler(config, provider, gemini_key)
        try:
            if action == "daily":
                await scheduler.run_daily_summary(output_path=output)
            else:
                await scheduler.check_urgent()
        finally:
            await scheduler.close()

    asyncio.run(_run())


def register(app: typer.Typer) -> None:
    """root app に news command を登録する。"""

    app.command()(news)


__all__ = ["news", "register"]
