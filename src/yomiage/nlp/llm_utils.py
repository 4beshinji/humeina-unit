"""旧 LLM クライアント（``nlp.ollama_client`` / ``nlp.gemini_client``）の共通ユーティリティ.

``extract_json`` の正本は ``yomiage.llm.json``。旧 import 経路のために再 export する。
英字語句のかな化の正本は ``yomiage.application.pronunciation.romanize_texts``。
"""

from __future__ import annotations

from ..llm.json import extract_json

ROMANIZE_SYSTEM_PROMPT = """\
あなたはテキスト変換ツールです。\
テキスト中のアルファベット（英単語・略語・固有名詞）を\
すべて正しい日本語の読み（カタカナ）に書き換えてください。\
略語も必ずカタカナにしてください\
（例: BBC→ビービーシー, AI→エーアイ, UK→ユーケー）。\
アルファベットが一文字も残らないようにしてください。\
それ以外の部分は一切変更しないでください。変換後のテキストのみ出力してください。"""

__all__ = ["ROMANIZE_SYSTEM_PROMPT", "extract_json"]
