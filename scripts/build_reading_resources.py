"""読み補正の同梱リソース（常用漢字表・同形異音語表）を外部データから生成する（BND-004）。

入力は ``data/external/``（コミットしない。出典は ``data/external/PROVENANCE.md``）::

    uv run python -I scripts/build_reading_resources.py            # 生成
    uv run python -I scripts/build_reading_resources.py --check    # 生成結果と同梱物の一致確認

- ``joyo_kanji.txt``: cjkvi-tables の ``joyo2010.txt`` を、常用漢字表（平成22年内閣告示第2号）の
  PDF 抽出テキストと照合し、2,136 字すべてが告示本文に出現し、削除字（勺・匁・脹・銑・錘）が
  出現しないことを確かめてから書き出す。告示が同字と認める「叱」などの通用字形は別に列挙する。
- ``homographs.yaml``: 表層の一覧は言語処理学会 2022 論文（CC BY 4.0）の付録 205 語。読みの候補は
  本スクリプトの ``CURATED`` に人が標準のかなで書き、国立国会図書館の振り仮名注釈コーパス
  （青空文庫コーパス、No Copyright）での出現数を照合して記録する。コーパスに現れない候補は
  ``UNATTESTED_OK`` に明示したものだけ残す。
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ROOT / "data" / "external"
OUTPUT = ROOT / "src" / "yomiage" / "resources" / "config"
REMOVED_IN_2010 = "勺匁脹銑錘"
#: 告示の字体についての解説で同字と認める字と、現に印刷で通用している字形（JIS X 0208）。
JOYO_ALTERNATES = {"叱": "𠮟", "填": "塡", "剥": "剝", "頬": "頰"}

#: 表層 → (種類, 標準のかなの候補)。種類は homograph / numeric_unit。
#: 一字の語（表・角・骨・係・魚）は送り仮名の語幹と区別できないため初版から外した。
CURATED: dict[str, tuple[str, tuple[str, ...]]] = {
    "大分": ("homograph", ("だいぶ", "だいぶん", "おおいた")),
    "人気": ("homograph", ("にんき", "ひとけ", "じんき")),
    "市場": ("homograph", ("いちば", "しじょう")),
    "気質": ("homograph", ("きしつ", "かたぎ", "きだて")),
    "上方": ("homograph", ("かみがた", "じょうほう")),
    "上手": ("homograph", ("じょうず", "かみて", "うわて")),
    "下手": ("homograph", ("へた", "しもて", "したて")),
    "人事": ("homograph", ("じんじ", "ひとごと")),
    "仮名": ("homograph", ("かな", "かめい")),
    "礼拝": ("homograph", ("らいはい", "れいはい")),
    "遺言": ("homograph", ("ゆいごん", "いごん", "いげん")),
    "後世": ("homograph", ("こうせい", "ごせ")),
    "一途": ("homograph", ("いちず", "いっと")),
    "一言": ("homograph", ("ひとこと", "いちごん", "いちげん")),
    "最中": ("homograph", ("さいちゅう", "さなか", "もなか")),
    "一目": ("homograph", ("ひとめ", "いちもく")),
    "足跡": ("homograph", ("あしあと", "そくせき")),
    "今日": ("homograph", ("きょう", "こんにち")),
    "明日": ("homograph", ("あす", "あした", "みょうにち")),
    "生物": ("homograph", ("せいぶつ", "いきもの", "なまもの")),
    "変化": ("homograph", ("へんか", "へんげ")),
    "大事": ("homograph", ("だいじ", "おおごと")),
    "水車": ("homograph", ("すいしゃ", "みずぐるま")),
    "大家": ("homograph", ("たいか", "たいけ", "おおや")),
    "心中": ("homograph", ("しんじゅう", "しんちゅう")),
    "一時": ("homograph", ("いちじ", "いっとき", "いちどき", "ひととき")),
    "一定": ("homograph", ("いってい", "いちじょう")),
    "一方": ("homograph", ("いっぽう", "ひとかた")),
    "一夜": ("homograph", ("ひとよ", "いちや")),
    "火口": ("homograph", ("かこう", "ひぐち", "ほくち")),
    "花弁": ("homograph", ("かべん", "はなびら")),
    "玩具": ("homograph", ("おもちゃ", "がんぐ")),
    "強力": ("homograph", ("きょうりょく", "ごうりき")),
    "金色": ("homograph", ("きんいろ", "こんじき")),
    "経緯": ("homograph", ("いきさつ", "けいい")),
    "故郷": ("homograph", ("こきょう", "ふるさと")),
    "紅葉": ("homograph", ("もみじ", "こうよう")),
    "根本": ("homograph", ("こんぽん", "ねもと")),
    "山陰": ("homograph", ("さんいん", "やまかげ")),
    "上下": ("homograph", ("じょうげ", "うえした", "かみしも")),
    "身体": ("homograph", ("からだ", "しんたい")),
    "水面": ("homograph", ("すいめん", "みなも", "みのも")),
    "世論": ("homograph", ("よろん", "せろん")),
    "清水": ("homograph", ("しみず", "きよみず", "せいすい")),
    "大手": ("homograph", ("おおて", "おおで")),
    "大人": ("homograph", ("おとな", "たいじん", "うし")),
    "大勢": ("homograph", ("おおぜい", "たいせい")),
    "中間": ("homograph", ("ちゅうかん", "ちゅうげん")),
    "日向": ("homograph", ("ひなた", "ひゅうが")),
    "牧場": ("homograph", ("ぼくじょう", "まきば")),
    "末期": ("homograph", ("まっき", "まつご")),
    "利益": ("homograph", ("りえき", "りやく")),
    "工夫": ("homograph", ("くふう", "こうふ")),
    "施行": ("homograph", ("しこう", "せこう", "せぎょう")),
    "博士": ("homograph", ("はかせ", "はくし")),
    "文書": ("homograph", ("ぶんしょ", "もんじょ")),
    "見物": ("homograph", ("けんぶつ", "みもの")),
    "清浄": ("homograph", ("せいじょう", "しょうじょう")),
    "谷間": ("homograph", ("たにま", "たにあい")),
    "追従": ("homograph", ("ついしょう", "ついじゅう")),
    "墓石": ("homograph", ("はかいし", "ぼせき")),
    "大文字": ("homograph", ("おおもじ", "だいもんじ")),
    "兵法": ("homograph", ("へいほう", "ひょうほう")),
    "現世": ("homograph", ("げんせ", "げんせい", "げんぜ")),
    "日中": ("homograph", ("にっちゅう", "にちじゅう", "ひなか")),
    "夜中": ("homograph", ("よなか", "やちゅう")),
    "大人気": ("homograph", ("おとなげ", "だいにんき")),
    "半月": ("homograph", ("はんつき", "はんげつ")),
    "外面": ("homograph", ("がいめん", "そとづら", "げめん")),
    "法衣": ("homograph", ("ころも", "ほうえ", "ほうい")),
    "昨日": ("homograph", ("きのう", "さくじつ")),
    "氷柱": ("homograph", ("つらら", "ひょうちゅう")),
    "風車": ("homograph", ("かざぐるま", "ふうしゃ")),
    "寒気": ("homograph", ("かんき", "さむけ")),
    "逆手": ("homograph", ("さかて", "ぎゃくて")),
    "色紙": ("homograph", ("しきし", "いろがみ")),
    "白髪": ("homograph", ("しらが", "はくはつ")),
    "一所": ("homograph", ("いっしょ", "ひとところ")),
    "一声": ("homograph", ("ひとこえ", "いっせい")),
    "一片": ("homograph", ("いっぺん", "ひとひら", "ひときれ")),
    "何時": ("homograph", ("いつ", "なんじ", "なんどき")),
    "芥子": ("homograph", ("けし", "からし")),
    "気骨": ("homograph", ("きぼね", "きこつ")),
    "銀杏": ("homograph", ("いちょう", "ぎんなん")),
    "後々": ("homograph", ("のちのち", "あとあと")),
    "御供": ("homograph", ("おとも", "ごくう", "おそなえ")),
    "細々": ("homograph", ("こまごま", "ほそぼそ")),
    "細目": ("homograph", ("ほそめ", "さいもく")),
    "疾風": ("homograph", ("しっぷう", "はやて")),
    "菖蒲": ("homograph", ("あやめ", "しょうぶ")),
    "世路": ("homograph", ("せいろ", "せろ")),
    "船底": ("homograph", ("ふなぞこ", "せんてい")),
    "早急": ("homograph", ("さっきゅう", "そうきゅう")),
    "造作": ("homograph", ("ぞうさ", "ぞうさく")),
    "二重": ("homograph", ("ふたえ", "にじゅう")),
    "目下": ("homograph", ("もっか", "めした")),
    "夜話": ("homograph", ("やわ", "よばなし")),
    "野馬": ("homograph", ("のうま", "やば")),
    "野分": ("homograph", ("のわき", "のわけ")),
    "冷水": ("homograph", ("れいすい", "ひやみず")),
    "連中": ("homograph", ("れんじゅう", "れんちゅう")),
    "飛沫": ("homograph", ("しぶき", "ひまつ")),
    "翡翠": ("homograph", ("ひすい", "かわせみ")),
    "意気地": ("homograph", ("いくじ", "いきじ")),
    "一昨日": ("homograph", ("おととい", "いっさくじつ", "おとつい")),
    "一昨年": ("homograph", ("おととし", "いっさくねん")),
    "明後日": ("homograph", ("あさって", "みょうごにち")),
    "読本": ("homograph", ("とくほん", "よみほん")),
    "町家": ("homograph", ("まちや", "ちょうか")),
    # 数字＋助数詞。分かち書きの都合でコーパスに出にくい読みは UNATTESTED_OK で残す。
    "一日": ("numeric_unit", ("ついたち", "いちにち", "ひとひ", "いちじつ")),
    "一分": ("numeric_unit", ("いちぶ", "いちぶん", "いっぷん")),
    "何分": ("numeric_unit", ("なにぶん", "なんぷん")),
    "十分": ("numeric_unit", ("じゅうぶん", "じっぷん", "じゅっぷん")),
    "五分": ("numeric_unit", ("ごぶ", "ごふん")),
    "一月": ("numeric_unit", ("ひとつき", "いちがつ")),
}
#: コーパス（分かち書き）に現れないが辞書的に確かな読み。
UNATTESTED_OK = {
    ("遺言", "いごん"),
    ("外面", "そとづら"),
    ("一分", "いっぷん"),
    ("十分", "じっぷん"),
    ("十分", "じゅっぷん"),
    ("五分", "ごぶ"),
    ("五分", "ごふん"),
    ("一月", "いちがつ"),
}
#: 決定的に読みが決まる前後条件。``before`` / ``after`` は正規表現で、原文の直前・直後に一致させる。
RULES: dict[str, list[dict[str, str]]] = {
    # 「四月一日」「十一月一日」は月の初日。
    "一日": [{"before": "[一二三四五六七八九十〇0-9０-９]月$", "reading": "ついたち"}],
}
_LONG_AFTER = "おこそとのほもよろごぞどぼぽうくすつぬふむゆるぐずづぶぷょゅ"


def braille_form(reading: str) -> str:
    """標準のかなを、コーパスの点字由来表記（オ段・ウ段の後の「う」を「ー」）へ写す。"""

    return re.sub(f"(?<=[{_LONG_AFTER}])う", "ー", reading)


def _cjk(char: str) -> bool:
    return unicodedata.name(char, "").startswith("CJK")


def build_joyo() -> str:
    source = EXTERNAL / "joyo" / "cjkvi-joyo2010.txt"
    official = (EXTERNAL / "joyo" / "joyokanjihyo_20101130.txt").read_text(encoding="utf-8")
    chars = [
        line.split("\t", 1)[0]
        for line in source.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    if len(chars) != 2136 or len(set(chars)) != 2136 or not all(map(_cjk, chars)):
        raise SystemExit(f"unexpected jōyō list: {len(chars)} entries")
    missing = [char for char in chars if char not in official]
    if missing:
        raise SystemExit(f"characters missing from the official text: {missing}")
    if any(char in official or char in chars for char in REMOVED_IN_2010):
        raise SystemExit("characters removed in 2010 are present")
    for alternate, canonical in JOYO_ALTERNATES.items():
        if canonical not in chars or alternate in chars:
            raise SystemExit(f"unexpected alternate mapping: {alternate}->{canonical}")
    header = (
        "# 常用漢字表（平成22年内閣告示第2号）2,136 字。1 行 1 字、告示の字体。\n"
        "# 生成: scripts/build_reading_resources.py（出典は data/external/PROVENANCE.md）\n"
        "# alternates 行は告示が同字と認める字・通用字形（検出では常用として扱う）。\n"
    )
    alternates = "# alternates: " + " ".join(f"{a}={c}" for a, c in JOYO_ALTERNATES.items())
    return header + alternates + "\n" + "\n".join(chars) + "\n"


def corpus_counts(words: list[str]) -> dict[str, collections.Counter]:
    root = EXTERNAL / "ndl-aozora" / "aozora_dataset"
    wanted = set(words)
    counts = {word: collections.Counter() for word in words}
    for dirpath, _, names in os.walk(root):
        for name in names:
            with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as stream:
                for raw in stream:
                    parts = raw.rstrip("\r\n").split("\t")
                    if len(parts) == 3 and parts[2] == "漢字" and parts[0] in wanted:
                        counts[parts[0]][parts[1]] += 1
    return counts


def build_homographs() -> str:
    paper = [
        word
        for word in (EXTERNAL / "analysis" / "homographs203.txt")
        .read_text(encoding="utf-8")
        .split()
        if word
    ]
    extra = sorted(set(CURATED) - set(paper))
    counts = corpus_counts(sorted(set(CURATED)))
    entries = []
    for surface, (kind, candidates) in CURATED.items():
        observed = counts[surface]
        evidence = {}
        for reading in candidates:
            if not re.fullmatch(r"[ぁ-ゖー]+", reading):
                raise SystemExit(f"candidate must be hiragana: {surface} {reading}")
            # 「のうま」のように長音でない「う」もあるため、変換前の表記も数える。
            forms = {reading, braille_form(reading)}
            count = sum(observed.get(form, 0) for form in forms)
            if count == 0 and (surface, reading) not in UNATTESTED_OK:
                raise SystemExit(f"unattested candidate: {surface} {reading}")
            evidence[reading] = count
        entry = {"surface": surface, "kind": kind, "candidates": list(candidates)}
        entry["corpus_counts"] = evidence
        if surface in RULES:
            entry["rules"] = RULES[surface]
        entries.append(entry)
    used_for_suffix = (
        f"（{'・'.join(extra)} は追加）" if extra else "（一字の語などを除いた部分集合）"
    )
    payload = {
        "schema_version": 1,
        "sources": [
            {
                "name": "大規模振り仮名注釈付きコーパスを用いた同形異音語の読み分類"
                "（言語処理学会第28回年次大会, 2022）付録",
                "url": "https://anlp.jp/proceedings/annual_meeting/2022/pdf_dir/E7-2.pdf",
                "license": "CC BY 4.0",
                "used_for": "表層の一覧" + used_for_suffix,
            },
            {
                "name": "国立国会図書館 振り仮名注釈コーパス（青空文庫コーパス）",
                "url": "https://github.com/ndl-lab/huriganacorpus-aozora",
                "license": "No Copyright",
                "used_for": "corpus_counts（候補ごとの出現数。点字由来の表記を照合）",
            },
        ],
        "entries": entries,
    }
    header = (
        "# 同形異音語・数字＋助数詞の読み候補（BND-004）。\n"
        "# 生成: scripts/build_reading_resources.py。手で編集せず、スクリプトの CURATED を直す。\n"
    )
    return header + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, width=100)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="同梱物が生成結果と一致するか確認する")
    args = parser.parse_args()
    outputs = {"joyo_kanji.txt": build_joyo(), "homographs.yaml": build_homographs()}
    status = 0
    for name, content in outputs.items():
        path = OUTPUT / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                print(f"out of date: {path}", file=sys.stderr)
                status = 1
        else:
            path.write_text(content, encoding="utf-8")
            print(f"wrote {path}")
    summary = json.dumps({"homographs": len(CURATED)}, ensure_ascii=False)
    print(summary)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
