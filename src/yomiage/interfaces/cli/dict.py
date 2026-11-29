"""読み辞書と LLM 読み回答の確認・昇格 CLI（ADR-0004 §4.2）。

``scan`` で問い合わせ候補を検出して回答ストアへ記録し、``review`` で採否を決め、``promote`` で
確認済み辞書（YAML）へ追記する。本番の ``read`` / ``batch run`` は辞書だけで正しく読めることを
目標にし、LLM は未知の残りにだけ使う。
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path

import typer

from ...adapters.persistence.pronunciation import DictionaryEntry, PronunciationDictionary
from ...adapters.pronunciation.answer_store import SQLiteAnswerStore
from ...core.identity import fingerprint, pronunciation_work_key
from ...core.pronunciation import TargetReason
from ...ports.pronunciation import PronunciationContext, StoredAnswer
from . import common

dict_app = typer.Typer(
    help="読み辞書と LLM 読み回答の確認・昇格（scan / review / promote / eval）"
)

WORK_ID_HELP = "作品キー（未指定なら --source から作る）"
SOURCE_HELP = "作品の URL またはファイル（作品キーの計算に使う）"


def _speech(config):
    from ...settings import SpeechSettings

    return SpeechSettings.from_config(config)


def _store(speech) -> SQLiteAnswerStore:
    return SQLiteAnswerStore(speech.pronunciation.resolved_store_dir() / "answers.sqlite3")


def _source_key(source: str) -> str:
    path = Path(source).expanduser()
    return pronunciation_work_key(str(path.resolve()) if path.exists() else source)


def _work_key(work_id: str | None, source: str | None) -> str:
    if work_id:
        return work_id
    if source:
        return _source_key(source)
    raise typer.BadParameter("--work-id または --source を指定してください")


def _dictionary_path(speech, to: str, work_key: str) -> Path:
    settings = speech.pronunciation
    store_dir = settings.resolved_store_dir()
    if to == "common":
        return Path(settings.dictionaries.common or store_dir / "common.yaml")
    if settings.dictionaries.work:
        return Path(settings.dictionaries.work)
    return PronunciationDictionary(work_dir=store_dir / "works").work_path(work_key)


def _by_target(rows: list[StoredAnswer]) -> dict[str, list[StoredAnswer]]:
    grouped: dict[str, list[StoredAnswer]] = defaultdict(list)
    for row in rows:
        grouped[row.target_key].append(row)
    return dict(grouped)


def _context(row: StoredAnswer) -> str:
    return f"{row.before}[{row.surface}]{row.after}" if row.scope == "occurrence" else row.surface


async def _load_text(source: str) -> object:
    path = Path(source).expanduser()
    if path.is_file():
        return path.read_text(encoding="utf-8")
    from ...sources import registry

    # 既定の URLPolicy（SSRF 対策込み）で取得する。
    content = registry.resolve(source)
    chapter = await content.fetch_chapter(source)
    return chapter.document or chapter.text


@dict_app.command("scan")
def dict_scan(
    source: str = typer.Argument(help="URL またはテキストファイル"),
    work_id: str | None = typer.Option(None, "--work-id", help=WORK_ID_HELP),
    llm: bool | None = typer.Option(
        None, "--llm/--no-llm", help="LLM に問い合わせる（既定は pronunciation.llm に従う）"
    ),
    provider: str | None = typer.Option(
        None,
        "--provider",
        help="この合成エンジンの読みを probe して照合する（voicevox。probe: off なら無効）",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """問い合わせ候補を検出し、LLM の回答を回答ストアへ記録する（読み上げはしない）。"""

    from ...llm.factory import create_llm_service
    from ...nlp.pipeline import NLPAnalyzer

    common.setup_logging(verbose)
    config = common.load_config()
    speech = _speech(config)
    use_llm = speech.pronunciation.llm == "propose" if llm is None else llm
    work_key = work_id or _source_key(source)
    speech = speech.model_copy(
        update={
            "pronunciation": speech.pronunciation.model_copy(
                update={"llm": "propose" if use_llm else "off"}
            ),
            "expression": speech.expression.model_copy(update={"policy": "off"}),
        }
    )

    async def _run() -> None:
        mount = create_llm_service(config) if use_llm else None
        probes = {}
        if provider and speech.pronunciation.probe != "off":
            from ...adapters.pronunciation.voicevox_probe import build_reading_probes

            probes = build_reading_probes(
                config,
                store_dir=speech.pronunciation.resolved_store_dir(),
                providers=(provider,),
            )
        try:
            text = await _load_text(source)
            analyzer = NLPAnalyzer(llm=mount, speech_settings=speech, reading_probes=probes)
            service = analyzer.pronunciation
            document = service.dictionary.apply(
                service.processor.process_document(text), work_key=work_key
            )
            targets = service.targets(document)
            result = await service.resolve(
                text, PronunciationContext(work_key=work_key, provider=provider, mode="scan")
            )
        finally:
            close = getattr(mount, "close", None)
            if callable(close):
                await close()
        reasons = Counter(str(reason) for t in targets for reason in t.reasons)
        rows = _store(speech).answers(work_key)
        statuses = Counter(f"{row.status}/{row.decision}" for row in rows)
        typer.echo(f"work: {work_key}")
        typer.echo(f"targets: {len(targets)} ({len({t.key for t in targets})} keys)")
        for reason, count in sorted(reasons.items()):
            typer.echo(f"  {reason}: {count}")
        typer.echo(f"answers: {len(rows)}")
        for status, count in sorted(statuses.items()):
            typer.echo(f"  {status}: {count}")
        if probes:
            probed = [t for t in result.targets if t.engine_reading is not None]
            mismatch = sum(TargetReason.ENGINE_MISMATCH in t.reasons for t in result.targets)
            typer.echo(f"engine readings ({provider}): {len(probed)}, engine_mismatch: {mismatch}")
        for warning in result.warnings:
            typer.echo(f"warning: {warning.code}: {warning.message}")

    asyncio.run(_run())


@dict_app.command("review")
def dict_review(
    work_id: str | None = typer.Option(None, "--work-id", help=WORK_ID_HELP),
    source: str | None = typer.Option(None, "--source", help=SOURCE_HELP),
    reason: str | None = typer.Option(None, "--reason", help="検出理由で絞り込む"),
    accept: list[str] = typer.Option([], "--accept", help="承認する target key（複数可）"),
    reject: list[str] = typer.Option([], "--reject", help="却下する target key（複数可）"),
    accept_agreed: int | None = typer.Option(
        None,
        "--accept-agreed",
        min=1,
        help="N 個以上の proposer が同じ読みで食い違いの無い候補だけを承認する",
    ),
) -> None:
    """回答を一覧し、採否（accepted / rejected）を記録する。"""

    config = common.load_config()
    speech = _speech(config)
    work_key = _work_key(work_id, source)
    store = _store(speech)
    grouped = _by_target(store.answers(work_key))
    unknown = sorted((set(accept) | set(reject)) - set(grouped))
    if unknown:
        typer.echo(f"unknown target key: {', '.join(unknown)}", err=True)
        raise typer.Exit(1)
    changed = 0
    if accept:
        changed += store.decide(work_key, accept, "accepted")
    if reject:
        changed += store.decide(work_key, reject, "rejected")
    if accept_agreed is not None:
        agreed = []
        for key, rows in grouped.items():
            readings = {row.reading for row in rows if row.status == "resolved"}
            resolved = [row for row in rows if row.status == "resolved"]
            if (
                len(readings) == 1
                and len(resolved) >= accept_agreed
                and all(row.decision == "pending" for row in rows)
            ):
                agreed.append(key)
        changed += store.decide(work_key, agreed, "accepted")
    if changed:
        grouped = _by_target(store.answers(work_key))
    typer.echo(f"work: {work_key}")
    for key, rows in grouped.items():
        if reason and not any(reason in row.reasons for row in rows):
            continue
        head = rows[0]
        typer.echo(
            f"{key}  {_context(head)}  reasons={','.join(head.reasons)}  "
            f"occurrences={max(row.occurrences for row in rows)}"
        )
        for row in rows:
            typer.echo(
                f"    {row.decision:<8} {row.status:<8} {row.reading or '-'}  "
                f"({row.proposer.get('kind', '?')}:{row.proposer_key[-8:]})"
                + (f"  promoted={row.promoted_to}" if row.promoted_to else "")
            )
    if changed:
        typer.echo(f"updated: {changed}")


@dict_app.command("promote")
def dict_promote(
    work_id: str | None = typer.Option(None, "--work-id", help=WORK_ID_HELP),
    source: str | None = typer.Option(None, "--source", help=SOURCE_HELP),
    to: str = typer.Option("work", "--to", help="work（作品辞書） / common（共通辞書）"),
) -> None:
    """承認済みの回答を確認済み辞書へ atomic に追記する。"""

    if to not in ("work", "common"):
        raise typer.BadParameter("--to は work または common")
    config = common.load_config()
    speech = _speech(config)
    work_key = _work_key(work_id, source)
    store = _store(speech)
    candidates: dict[str, list[StoredAnswer]] = defaultdict(list)
    for row in store.answers(work_key):
        if row.decision == "accepted" and row.status == "resolved" and not row.promoted_to:
            candidates[row.target_key].append(row)
    if not candidates:
        typer.echo("nothing to promote")
        return
    entries: list[DictionaryEntry] = []
    promoted: list[tuple[str, str]] = []
    for key, rows in candidates.items():
        readings = {row.reading for row in rows}
        head = rows[0]
        if len(readings) != 1:
            typer.echo(f"conflicting accepted readings for {key}; resolve with review", err=True)
            raise typer.Exit(1)
        if to == "common" and head.scope == "occurrence":
            # 出現ごとに読みが変わる回答を全出現へ広げない（§4.2）。
            typer.echo(
                f"{key} ({_context(head)}) is occurrence-scoped and can only go to the work "
                "dictionary",
                err=True,
            )
            raise typer.Exit(1)
        occurrence = head.scope == "occurrence"
        entries.append(
            DictionaryEntry(
                f"{to}:" + fingerprint((head.surface, head.before, head.after, head.reading)),
                head.surface,
                head.reading,
                before=head.before or None if occurrence else None,
                after=head.after or None if occurrence else None,
                origin="proposal",
            )
        )
        promoted.extend((row.target_key, row.proposer_key) for row in rows)
    path = _dictionary_path(speech, to, work_key)
    try:
        PronunciationDictionary.append(path, entries)
    except ValueError as exc:
        typer.echo(f"promote rejected; {path} was not changed: {exc}", err=True)
        raise typer.Exit(1) from exc
    store.mark_promoted(work_key, promoted, to)
    typer.echo(f"promoted {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} to {path}")


@dict_app.command("show")
def dict_show(
    work_id: str | None = typer.Option(None, "--work-id", help=WORK_ID_HELP),
    source: str | None = typer.Option(None, "--source", help=SOURCE_HELP),
) -> None:
    """確認済み辞書の内容と、回答ストアの件数を表示する。"""

    config = common.load_config()
    speech = _speech(config)
    work_key = work_id or (_source_key(source) if source else None)
    paths = [("common", _dictionary_path(speech, "common", work_key or "-"))]
    if work_key:
        paths.append(("work", _dictionary_path(speech, "work", work_key)))
    for scope, path in paths:
        entries = PronunciationDictionary.load(path)
        typer.echo(f"{scope}: {path} ({len(entries)} entries)")
        for entry in entries:
            condition = f"{entry.before or ''}[{entry.surface}]{entry.after or ''}"
            typer.echo(f"    {condition} -> {entry.reading}  ({entry.origin})")
    if work_key:
        rows = _store(speech).answers(work_key)
        decisions = Counter(row.decision for row in rows)
        summary = ", ".join(f"{name}={count}" for name, count in sorted(decisions.items()))
        typer.echo(f"answers: {len(rows)} ({summary or 'none'})")


@dict_app.command("diff")
def dict_diff(
    work_id: str | None = typer.Option(None, "--work-id", help=WORK_ID_HELP),
    source: str | None = typer.Option(None, "--source", help=SOURCE_HELP),
) -> None:
    """承認済み回答と作品・共通辞書の差分（未昇格・読みの食い違い）を表示する。"""

    config = common.load_config()
    speech = _speech(config)
    work_key = _work_key(work_id, source)
    entries = [
        *PronunciationDictionary.load(_dictionary_path(speech, "common", work_key)),
        *PronunciationDictionary.load(_dictionary_path(speech, "work", work_key)),
    ]
    by_surface = defaultdict(set)
    for entry in entries:
        by_surface[(entry.surface, entry.before or "", entry.after or "")].add(entry.reading)
    differences = 0
    for key, rows in _by_target(_store(speech).answers(work_key)).items():
        accepted = {row.reading for row in rows if row.decision == "accepted" and row.reading}
        if not accepted:
            continue
        head = rows[0]
        known = by_surface.get((head.surface, head.before, head.after)) or by_surface.get(
            (head.surface, "", "")
        )
        if not known:
            marker = "+"
        elif known != accepted:
            marker = "~"
        else:
            continue
        differences += 1
        known_text = ",".join(sorted(known)) if known else "-"
        accepted_text = ",".join(sorted(accepted))
        typer.echo(f"{marker} {key}  {_context(head)}  {known_text} -> {accepted_text}")
    if not differences:
        typer.echo("no differences")


SYNC_PROVIDERS = ("voicevox",)


@dict_app.command("sync")
def dict_sync(
    provider: str = typer.Option(..., "--provider", help="同期先のエンジン（voicevox）"),
    work_id: str | None = typer.Option(
        None, "--work-id", help="この作品の辞書も同期する（既定は共通辞書だけ）"
    ),
    source: str | None = typer.Option(None, "--source", help=SOURCE_HELP),
    dry_run: bool = typer.Option(False, "--dry-run", help="行う操作を表示するだけ"),
) -> None:
    """確認済み辞書の surface 項目をエンジンのユーザー辞書へ反映する（明示実行のみ）。

    更新・削除は yomiage が登録した語だけに行い、GUI などで登録された語には触れない。
    エンジン辞書はエンジン全体の状態なので、作品辞書は ``--work-id`` を指定したときだけ同期する。
    """

    from ...adapters.pronunciation.voicevox_probe import VoicevoxDictionary, voicevox_client
    from ...application.engine_dictionary import apply_sync, desired_words, plan_sync
    from ...ports.pronunciation import ProbeError
    from ...utils.atomic_io import atomic_write_json

    if provider not in SYNC_PROVIDERS:
        raise typer.BadParameter(
            f"dict sync supports {', '.join(SYNC_PROVIDERS)}", param_hint="--provider"
        )
    config = common.load_config()
    speech = _speech(config)
    work_key = work_id or (_source_key(source) if source else None)
    entries = list(PronunciationDictionary.load(_dictionary_path(speech, "common", "-")))
    if work_key:
        entries += PronunciationDictionary.load(_dictionary_path(speech, "work", work_key))
    desired, skipped = desired_words(entries)
    state_path = speech.pronunciation.resolved_store_dir() / "sync" / f"{provider}.json"
    state: dict = {}
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            typer.echo(f"cannot read {state_path}: {exc}", err=True)
            raise typer.Exit(1) from exc
        if data.get("schema_version") != 1 or not isinstance(data.get("words"), dict):
            typer.echo(f"unsupported sync record: {state_path}", err=True)
            raise typer.Exit(1)
        state = data["words"]
    dictionary = VoicevoxDictionary(voicevox_client(config))

    def save(words: dict) -> None:
        atomic_write_json(
            state_path, {"schema_version": 1, "provider": provider, "words": words}
        )

    async def _run() -> None:
        try:
            engine = {word.word_id: word.pronunciation for word in await dictionary.words()}
        except ProbeError as exc:
            typer.echo(f"cannot read the {provider} user dictionary: {exc}", err=True)
            raise typer.Exit(1) from exc
        plan = plan_sync(desired, state, engine)
        for word in plan.add:
            typer.echo(f"+ {word.surface} -> {word.pronunciation}")
        for _, word in plan.update:
            typer.echo(f"~ {word.surface} -> {word.pronunciation}")
        for _, surface in plan.delete:
            typer.echo(f"- {surface}")
        for surface, reason in skipped:
            typer.echo(f"  skip {surface} ({reason})")
        typer.echo(
            f"add {len(plan.add)}, update {len(plan.update)}, delete {len(plan.delete)}, "
            f"unchanged {plan.unchanged}, skipped {len(skipped)}"
        )
        if dry_run:
            return
        state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            save(await apply_sync(dictionary, plan, state))
        except ProbeError as exc:
            save(getattr(exc, "partial_state", state))
            typer.echo(f"sync stopped: {exc}; finished operations were recorded", err=True)
            raise typer.Exit(1) from exc

    asyncio.run(_run())


def _provider_config(config: dict, spec: str) -> tuple[str, dict]:
    """``NAME`` または ``NAME=MODEL`` から、その provider だけを使う設定の写しを作る。"""

    import copy

    name, _, model = spec.partition("=")
    config = copy.deepcopy(config)
    llm = config.setdefault("llm", {})
    providers = llm.get("providers") or {}
    if name not in providers:
        raise typer.BadParameter(f"unknown LLM provider: {name}")
    providers[name] = {**providers[name], "enabled": True, **({"model": model} if model else {})}
    llm["enabled"] = True
    # 比較の結果をその provider に帰属させるため fallback しない。
    llm["fallback"] = {**(llm.get("fallback") or {}), "order": [name]}
    return name, config


@dict_app.command("eval")
def dict_eval(
    fixture: Path = typer.Option(..., "--fixture", help="正解読み付き fixture（JSON）"),
    llm_provider: list[str] = typer.Option(
        [], "--llm-provider", help="比較する provider（NAME または NAME=MODEL、複数可）"
    ),
    assume_probe: bool = typer.Option(
        False, "--assume-probe", help="probe がある実行として難読漢字も問い合わせる"
    ),
    json_output: Path | None = typer.Option(None, "--json", help="集計を JSON で書き出す"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """正解読み付き fixture で provider ごとの「直した数・壊した数・保留率」を出す（§11）。"""

    import json

    from ...application.reading_eval import agreement, evaluate, load_eval_fixture
    from ...llm.factory import create_llm_service
    from ...nlp.pipeline import NLPAnalyzer

    if not llm_provider:
        raise typer.BadParameter("--llm-provider を 1 つ以上指定してください")
    common.setup_logging(verbose)
    try:
        documents = load_eval_fixture(json.loads(fixture.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        typer.echo(f"invalid fixture: {exc}", err=True)
        raise typer.Exit(1) from exc
    config = common.load_config()
    base = _speech(config)
    speech = base.model_copy(
        update={
            "pronunciation": base.pronunciation.model_copy(update={"llm": "propose"}),
            "expression": base.expression.model_copy(update={"policy": "off"}),
        }
    )
    rules_only = speech.model_copy(
        update={"pronunciation": speech.pronunciation.model_copy(update={"llm": "off"})}
    )

    async def _run() -> list:
        reports = []
        baseline = NLPAnalyzer(speech_settings=rules_only).pronunciation
        for spec in llm_provider:
            name, provider_config = _provider_config(config, spec)
            mount = create_llm_service(provider_config, route_overrides={"reading_proposal": name})
            try:
                service = NLPAnalyzer(llm=mount, speech_settings=speech).pronunciation
                service.probe_available = assume_probe
                reports.append(
                    await evaluate(spec, documents, baseline_service=baseline, service=service)
                )
            finally:
                await mount.close()
        return reports

    reports = asyncio.run(_run())
    summaries = [report.summary() for report in reports]
    columns = (
        "provider", "items", "recall", "asked", "baseline_correct", "final_correct",
        "fixed", "broken", "deferred_rate", "requests", "median_seconds",
    )
    typer.echo("\t".join(columns))
    for summary in summaries:
        typer.echo("\t".join(str(summary[column]) for column in columns))
    shared = agreement(reports) if len(reports) > 1 else None
    if shared:
        typer.echo(
            f"agreement: {shared['agreed']}/{shared['compared']} "
            f"(rate={shared['agreement_rate']}, accuracy={shared['agreed_accuracy']})"
        )
    if json_output is not None:
        payload = {
            "providers": summaries,
            "agreement": shared,
            # 箇所ごとの結果。fixture の自作文の表層だけで、本文は含めない。
            "items": {
                report.name: [
                    {
                        "document": r.item.document_id,
                        "surface": r.item.surface,
                        "occurrence": r.item.occurrence,
                        "baseline": r.baseline,
                        "final": r.final,
                        "status": r.status,
                        "correct": r.item.correct(r.final),
                    }
                    for r in report.items
                ]
                for report in reports
            },
        }
        json_output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def register(app: typer.Typer) -> None:
    """root app に dict サブアプリを登録する。"""

    app.add_typer(dict_app, name="dict")


__all__ = [
    "dict_app",
    "dict_diff",
    "dict_eval",
    "dict_promote",
    "dict_review",
    "dict_scan",
    "dict_show",
    "register",
]
