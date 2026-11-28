"""接続層に残る読み補正（romanize）の互換実装を隔離する。

ADR-0004 では接続層はタスク固有のプロンプト・静的読み辞書を持たない。BND-003 で
``PronunciationService`` へ移すまで、``LLMBackend.romanize*`` の実装だけをここに閉じ込める。
``core.text`` への依存は ``tests/test_architecture.py`` の ``BOUNDARY_EXCEPTIONS``
（所有 BND-003）で本ファイルにだけ許容している。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..core.text import STATIC_READINGS

if TYPE_CHECKING:
    from .service import LLMService

ROMANIZE_SYSTEM_PROMPT = """\
あなたはテキスト変換ツールです。\
テキスト中のアルファベット（英単語・略語・固有名詞）を\
すべて正しい日本語の読み（カタカナ）に書き換えてください。\
略語も必ずカタカナにしてください\
（例: BBC→ビービーシー, AI→エーアイ, UK→ユーケー）。\
アルファベットが一文字も残らないようにしてください。\
それ以外の部分は一切変更しないでください。変換後のテキストのみ出力してください。"""

_ROMAN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.+#_/-]*")
_READING_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "reading": {"type": "string"}},
        "required": ["id", "reading"],
    },
}


async def romanize_with_generate(backend: Any, text: str) -> str:
    """``generate`` だけを持つ旧 backend 向けに、一文ずつ書き換えを依頼する。"""

    try:
        return await backend.generate(
            text,
            system=ROMANIZE_SYSTEM_PROMPT,
            temperature=0.1,
            task="romanization",
        )
    except Exception as exc:
        logger.warning(f"Romanization failed: {exc}")
        return text


async def romanize_many_structured(service: LLMService, texts: list[str]) -> list[str]:
    """未知英字語句だけを重複排除し、一回の構造化要求で変換する。"""

    if not texts:
        return []
    terms = list(dict.fromkeys(term for text in texts for term in _ROMAN_TOKEN.findall(text)))
    readings = dict(STATIC_READINGS)
    unknown: list[str] = []
    for term in terms:
        cached = service.cache.get(service.cache.key("romanization", term))
        if isinstance(cached, str):
            readings[term] = cached
        elif term not in readings:
            unknown.append(term)
    if unknown:
        items = [{"id": index, "term": term} for index, term in enumerate(unknown)]
        prompt = (
            "次の英字語句を日本語音声読み上げ用のカタカナへ変換してください。"
            "固有名詞は一般的な日本語読みを使い、JSON配列のみ返してください。\n"
            + json.dumps(items, ensure_ascii=False)
            + '\n形式: [{"id": 0, "reading": "..."}]'
        )
        try:
            result = await service.generate_json(
                prompt,
                system="あなたは日本語の読み仮名変換器です。",
                temperature=0.1,
                task="romanization",
                json_schema=_READING_SCHEMA,
                max_tokens=max(128, len(unknown) * 24),
            )
        except Exception as exc:
            logger.warning(f"Romanization batch failed: {exc}")
            result = []
        for item in result if isinstance(result, list) else ():
            if not isinstance(item, dict):
                continue
            index, reading = item.get("id"), item.get("reading")
            if isinstance(index, int) and 0 <= index < len(unknown) and isinstance(reading, str):
                readings[unknown[index]] = reading
                service.cache.put(service.cache.key("romanization", unknown[index]), reading)
    # 長い語句を先に置換し、部分一致による破損を避ける。
    ordered = sorted(readings.items(), key=lambda item: len(item[0]), reverse=True)
    converted: list[str] = []
    for text in texts:
        for term, reading in ordered:
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", reading, text)
        converted.append(text)
    return converted
