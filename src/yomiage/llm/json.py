"""LLM 応答から JSON を取り出す接続層共通の処理。"""

from __future__ import annotations

import json

from loguru import logger


def extract_json(response: str) -> list | dict:
    """LLM レスポンスから JSON オブジェクトを抽出.

    - コードブロック（```json ... ```）に対応
    - 先頭の [ または { から解析を開始
    - パース失敗時は空 dict を返す
    """
    text = response.strip()
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0]
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0]

    for i, c in enumerate(text):
        if c in ("[", "{"):
            text = text[i:]
            break

    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        # LLM出力は入力本文を含み得る。位置と長さだけを残し、内容はlogへ出さない。
        logger.warning(f"Failed to parse JSON from LLM: {e}; response_chars={len(response)}")
        return {}


__all__ = ["extract_json"]
