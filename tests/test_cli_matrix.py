"""CLI command/help matrix contract.

ヘルプ表示は外部 TTS/LLM を起動せずに全 command の登録と主要な command 名を検査する。
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from yomiage.cli import app

COMMAND_HELP_CASES = (
    (),
    ("configure",),
    ("read",),
    ("resume",),
    ("voices",),
    ("voices", "list"),
    ("characters",),
    ("characters", "list"),
    ("characters", "assign"),
    ("dict",),
    ("dict", "scan"),
    ("dict", "review"),
    ("dict", "promote"),
    ("dict", "show"),
    ("dict", "diff"),
    ("dict", "eval"),
    ("news",),
    ("slack",),
    ("batch",),
    ("batch", "analyze"),
    ("batch", "synthesize"),
    ("batch", "concat"),
    ("batch", "run"),
    ("batch", "subtitle"),
    ("batch", "video"),
    ("batch", "status"),
    ("batch", "retry"),
    ("tune",),
    ("tune", "range"),
    ("tune", "preset"),
    ("tune", "emotion"),
    ("tune", "noise"),
    ("tune", "demo"),
    ("tune", "test"),
    ("vp-tune",),
    ("vp-tune", "range"),
    ("vp-tune", "preset"),
    ("vp-tune", "emotion"),
    ("vp-tune", "noise"),
    ("vp-tune", "demo"),
    ("vp-tune", "test"),
    ("studio",),
    ("studio", "synth"),
    ("studio", "preview"),
    ("studio", "voices"),
    ("serve",),
)


@pytest.mark.parametrize("command", COMMAND_HELP_CASES)
def test_all_cli_commands_render_help(command: tuple[str, ...]) -> None:
    result = CliRunner().invoke(app, [*command, "--help"])

    assert result.exit_code == 0, result.stdout
    assert "Usage:" in result.stdout


def test_nested_composition_keeps_legacy_manager_patch_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yomiage import cli
    from yomiage.interfaces.cli import composition

    class PatchedManager(Exception):
        pass

    def patched_manager(*_args, **_kwargs):
        raise PatchedManager

    monkeypatch.setattr(cli, "_create_tts_manager", patched_manager)

    with pytest.raises(PatchedManager):
        composition.create_reading_engine({})
    with pytest.raises(PatchedManager):
        composition.create_news_scheduler({})
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-bot")
    monkeypatch.setenv("SLACK_APP_TOKEN", "test-app")
    with pytest.raises(PatchedManager):
        composition.create_slack_components({})


def test_nested_tuner_composition_keeps_legacy_profile_patch_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yomiage import cli
    from yomiage.interfaces.cli import composition

    class PatchedProfile(Exception):
        pass

    def patched_profile(*_args, **_kwargs):
        raise PatchedProfile

    monkeypatch.setattr(cli, "_load_profile", patched_profile)
    with pytest.raises(PatchedProfile):
        composition.create_tuner({}, "voice")

    monkeypatch.setattr(cli, "_load_voicepeak_profile", patched_profile)
    with pytest.raises(PatchedProfile):
        composition.create_voicepeak_tuner({}, "narrator")


def _help_text(*command: str) -> str:
    """罫線と折り返しを除いた help 本文を返す。"""

    result = CliRunner().invoke(app, [*command, "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.stdout
    return "".join(ch for ch in result.stdout if not ch.isspace() and ch not in "│╭╮╰╯─")


@pytest.mark.parametrize(
    "command",
    [("read",), ("resume",), ("voices", "list"), ("news",), ("studio", "synth")],
)
def test_provider_option_help_lists_supported_engines(command: tuple[str, ...]) -> None:
    text = _help_text(*command)

    for engine in ("voisona", "voicevox", "voicepeak"):
        assert engine in text


def test_help_does_not_advertise_removed_or_unimplemented_behavior() -> None:
    assert "Ollama" not in _help_text("news")
    assert "start/stop" not in _help_text("slack")
    assert "VoiSona" in _help_text("tune")


@pytest.mark.parametrize(
    ("command", "action"),
    [("slack", "stop"), ("news", "weekly")],
)
def test_unknown_action_exits_with_error(command: str, action: str) -> None:
    result = CliRunner().invoke(app, [command, action])

    assert result.exit_code == 1
    assert f"Unknown action: {action}" in result.output


def test_batch_output_defaults_to_configured_output_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from yomiage.interfaces.cli import common

    captured: dict[str, object] = {}

    class StubEngine:
        def status(self, work_id: str) -> dict:
            raise FileNotFoundError(work_id)

    def fake_create_batch_engine(config, mode=None, output=None, *_args, **_kwargs):
        captured["output"] = output
        return StubEngine()

    monkeypatch.setattr(common, "create_batch_engine", fake_create_batch_engine)
    result = CliRunner().invoke(app, ["batch", "status", "missing-work"])

    assert result.exit_code == 0, result.output
    assert captured["output"] is None
    assert "Manifest not found" in result.output


def test_batch_engine_without_output_uses_env_output_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from yomiage.interfaces.cli import composition

    target = tmp_path / "custom-output"
    monkeypatch.setenv("YOMIAGE_OUTPUT_DIR", str(target))

    engine = composition.create_batch_engine({"batch": {"default_mode": "voicevox"}})

    assert engine.output_dir == target.resolve()
