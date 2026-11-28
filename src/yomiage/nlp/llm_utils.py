"""LLM クライアント間で共通するユーティリティの互換 import 先.

``extract_json`` の正本は ``yomiage.llm.json``、``ROMANIZE_SYSTEM_PROMPT`` は BND-003 で
読み補正側へ移すまで ``yomiage.llm._compat`` に置く。旧 import 経路のために再 export だけを残す。
"""

from __future__ import annotations

from ..llm._compat import ROMANIZE_SYSTEM_PROMPT
from ..llm.json import extract_json

__all__ = ["ROMANIZE_SYSTEM_PROMPT", "extract_json"]
