"""単体テストの既定保存先をユーザーの実データから隔離する。"""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_runtime_directories(request, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    if "e2e" in request.node.keywords:
        return
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user-data"))
    for name in (
        "YOMIAGE_USER_CONFIG_DIR", "YOMIAGE_CONFIG_DIR", "YOMIAGE_PACKAGED_CONFIG_DIR",
        "YOMIAGE_DATA_DIR", "YOMIAGE_OUTPUT_DIR", "YOMIAGE_ENV_FILE", "VOISONA_SHARED_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    # 単体テストはローカルで動いている合成エンジンに読みの probe を送らない（ADR-0004 §6）。
    # transport を注入したテストはそのまま動く。
    from yomiage.adapters.pronunciation import voicevox_probe

    original = voicevox_probe.VoicevoxClient.session

    def offline(self):
        if self._transport is not None:
            return original(self)

        async def refuse(method, path, params):
            raise voicevox_probe.ProbeError("engine access is disabled in unit tests")

        return voicevox_probe.VoicevoxClient(transport=refuse).session()

    monkeypatch.setattr(voicevox_probe.VoicevoxClient, "session", offline)
