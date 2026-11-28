"""評価 fixture の各箇所を、LLM なしでエンジンがどう読むかを VOICEVOX で測って ``engine`` に書く。

    uv run python -I scripts/measure_engine_readings.py \
        tests/fixtures/pronunciation/eval_stories.json

文全体・箇所より前・箇所より後をそれぞれ ``/accent_phrases`` に渡し、文全体の mora 列から前後を
除いた部分をその箇所の読みとする。取れなければ「文頭から箇所の末尾まで」との前方差分を使う
（BND-006 の probe の近似）。差分が取れない箇所は
``engine`` を書かない。VOICEVOX は ``--url``（既定 http://127.0.0.1:50021）で起動しておく。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

_SENTENCE_END = re.compile(r"[。！？!?]")


def _moras(url: str, text: str, speaker: int) -> str:
    if not text:
        return ""
    query = urllib.parse.urlencode({"text": text, "speaker": speaker})
    request = urllib.request.Request(f"{url}/accent_phrases?{query}", method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - local engine
        phrases = json.load(response)
    return "".join(mora["text"] for phrase in phrases for mora in phrase["moras"])


def measure(path: Path, url: str, speaker: int) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    measured = 0
    for document in data["documents"]:
        text = document["text"]
        for row in document["gold"]:
            start = -1
            for _ in range(row.get("occurrence", 1)):
                start = text.find(row["surface"], start + 1)
            end = start + len(row["surface"])
            sentence_start = max(
                (m.end() for m in _SENTENCE_END.finditer(text, 0, start)), default=0
            )
            match = _SENTENCE_END.search(text, end)
            sentence_end = match.end() if match else len(text)
            before = _moras(url, text[sentence_start:start], speaker)
            after = _moras(url, text[end:sentence_end], speaker)
            whole = _moras(url, text[sentence_start:sentence_end], speaker)
            through = _moras(url, text[sentence_start:end], speaker)
            # 文全体から前後を除く（送り仮名を含む文脈で読ませる）。だめなら前方差分。
            if whole.startswith(before) and whole.endswith(after) and (
                len(whole) > len(before) + len(after)
            ):
                row["engine"] = whole[len(before) : len(whole) - len(after)]
                measured += 1
            elif through.startswith(before) and len(through) > len(before):
                row["engine"] = through[len(before) :]
                measured += 1
            else:
                row.pop("engine", None)
                print(f"unaligned: {document['id']} {row['surface']}", file=sys.stderr)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return measured


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:50021")
    parser.add_argument("--speaker", type=int, default=1)
    args = parser.parse_args()
    print(f"measured: {measure(args.fixture, args.url.rstrip('/'), args.speaker)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
