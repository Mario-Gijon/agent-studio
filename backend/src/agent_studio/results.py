"""Deterministic, bounded execution reports and portable result bundles."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import stat
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit, urlunsplit

MAX_EVIDENCE_FILES = 128
MAX_EVIDENCE_FILE_BYTES = 12 * 1024 * 1024
MAX_BUNDLE_BYTES = 48 * 1024 * 1024
MAX_BUNDLE_FILES = 256
REPORT_NAMES = {"FINAL_REPORT.md", "SUMMARY.md", "git.json", "usage.csv", "evidence-index.json"}
SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|sk-proj)-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"),
    re.compile(
        r"(?i)\b(?:password|passwd|secret|access[_-]?token|api[_-]?key)\s*[:=]\s*['\"]?[^\s,;'\"]+"
    ),
)
URL_PATTERN = re.compile(r"(?:https?|ssh|git|file)://[^\s\"'<>]+", re.IGNORECASE)
LOCAL_PATH_PATTERN = re.compile(
    r"(?<![A-Za-z0-9._~-])/(?:home|Users|tmp|private|var|mnt|media|run/media|root|"
    r"opt|srv|workspace|workspaces|app|data|etc|usr|dev|Volumes|System)/[^\s`\"'<>),;\]]*"
)
WINDOWS_PATH_PATTERN = re.compile(r"(?i)(?<![A-Za-z0-9])(?:[A-Z]:\\Users\\)[^\s\"'<>),;]*")


class ResultsError(RuntimeError):
    """Result data cannot be exported safely."""


def build_reports(
    execution: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    generated_at: str | None = None,
    evidence_root: Path | None = None,
    revision: int | None = None,
    budget: dict[str, Any] | None = None,
    structured_results: dict[str, dict[str, Any]] | None = None,
) -> dict[str, bytes]:
    """Build reports from one persisted state/event snapshot, without inference."""
    generated_at = generated_at or datetime.now(UTC).isoformat()
    evidence, payloads = _read_evidence(evidence_root, execution)
    report_state = dict(execution)
    report_state["checks"] = _associate_check_milestones(execution.get("checks", []), events)
    files: dict[str, bytes] = {
        "FINAL_REPORT.md": _final_report(
            report_state, events, generated_at, evidence, revision, structured_results or {}
        ).encode(),
        "SUMMARY.md": _summary(report_state, evidence).encode(),
        "git.json": _json(_git_summary(report_state, generated_at)),
        "usage.csv": _usage_csv(report_state, budget or {}),
        "evidence-index.json": _json(evidence),
    }
    files.update(payloads)
    for milestone_id in execution.get("milestone_order", []):
        milestone = execution.get("milestones", {}).get(milestone_id, {})
        prefix = f"milestones/{_safe_id(milestone_id)}/"
        files[prefix + "IMPLEMENTATION.md"] = _milestone_implementation(
            milestone_id, milestone, execution, structured_results or {}
        ).encode()
        files[prefix + "VALIDATION.md"] = _milestone_validation(
            milestone_id, milestone, report_state, structured_results or {}
        ).encode()
        files[prefix + "tests.json"] = _json(_tests_for(report_state, milestone_id))
        continuity = [
            _safe_row(item)
            for item in execution.get("continuity", [])
            if item.get("milestone_id") == milestone_id
        ]
        files[prefix + "continuity.json"] = _json(continuity)
    _validate_bundle(files)
    return _sanitize_export_files(files)


def preview_bundle(files: dict[str, bytes], revision: int, generated_at: str) -> dict[str, Any]:
    entries = [
        {
            "path": name,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "kind": _kind(name),
        }
        for name, content in sorted(files.items())
    ]
    manifest = {
        "revision": revision,
        "generated_at": generated_at,
        "file_count": len(entries),
        "total_size": sum(item["size"] for item in entries),
        "files": entries,
    }
    manifest["manifest_sha256"] = hashlib.sha256(_json(manifest)).hexdigest()
    return manifest


def create_zip(files: dict[str, bytes]) -> bytes:
    _validate_bundle(files)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            archive.writestr(info, content)
    data = output.getvalue()
    if len(data) > MAX_BUNDLE_BYTES:
        raise ResultsError("result bundle exceeds the supported size limit")
    return data


def _final_report(
    state: dict[str, Any],
    events: list[dict[str, Any]],
    generated_at: str,
    evidence: dict[str, Any],
    revision: int | None,
    structured_results: dict[str, dict[str, Any]],
) -> str:
    plan = state.get("plan", {})
    title = _text(plan.get("title") or plan.get("implementation_id") or "Implementación")
    milestone_lines = []
    for item in state.get("milestone_order", []):
        milestone = state.get("milestones", {}).get(item, {})
        status = (
            "Completado"
            if item in state.get("completed_milestones", [])
            else _text(milestone.get("state", "Pendiente"))
        )
        milestone_lines.append(f"- **{item} — {_text(milestone.get('title', item))}:** {status}")
    if not milestone_lines:
        milestone_lines.append("- No hay hitos persistidos.")
    agents = []
    for turn in state.get("role_turns", []):
        role = _text(turn.get("role", "desconocido"))
        model = _text(turn.get("requested_model", "desconocido"))
        effort = _text(turn.get("requested_effort", "desconocido"))
        status = _text(turn.get("status", "desconocido"))
        task = _text(turn.get("task_id", "—"))
        source = _text(turn.get("source", "desconocido"))
        agents.append(
            f"- {role} · {model} · esfuerzo solicitado {effort} · {status} · "
            f"tarea {task} · origen {source}"
        )
    if not agents:
        agents = ["- No hay turnos persistidos."]
    structured_lines = _structured_role_lines(state.get("role_turns", []), structured_results)
    decisions = [
        f"- {_text(event.get('timestamp'))}: {_text(event.get('event'))} — "
        f"{_text(_event_note(event))}"
        for event in events
        if event.get("event")
        in {
            "execution.blocked",
            "execution.stopped",
            "execution.completed",
            "execution.cancelled",
            "execution.interruption_unconfirmed",
            "execution.publication_verified",
            "execution.recovered",
            "codex.context_compacted",
        }
    ]
    checks = _tests_for(state, None)
    check_lines = [
        f"- `{_text(row.get('command_id', 'validación'))}`"
        f" ({_text(row.get('milestone_id') or 'hito desconocido')}): "
        f"{_text(row.get('result_status'))}, exit {row.get('exit_code', 'desconocido')}, "
        f"{row.get('duration_ms', '—')} ms, árbol `{_text(row.get('tree_sha', '—'))}`, "
        f"relación {_text(row.get('tree_relation'))}"
        for row in checks
    ] or ["- No hay resultados de comandos persistidos."]
    findings = state.get("findings", [])
    finding_lines = [
        f"- [{_text(row.get('severity', 'sin severidad'))}] "
        f"{_text(row.get('description', row.get('finding_id', 'Hallazgo')))}"
        for row in findings
    ] or ["- No hay hallazgos persistidos."]
    checkpoint_lines = [
        f"- {_text(row.get('milestone_id', 'Hito'))}: "
        f"commit `{_text(row.get('commit_sha', 'sin commit'))}`, "
        f"árbol `{_text(row.get('tree_sha', '—'))}`"
        for row in state.get("checkpoints", [])
    ] or ["- Sin checkpoints registrados."]
    pending = [
        item
        for item in state.get("milestone_order", [])
        if item not in state.get("completed_milestones", [])
    ]
    pending_tasks = [row for row in state.get("tasks", []) if row.get("state") != "COMPLETED"]
    pending_summary = ", ".join(pending) if pending else "ninguno"
    if state.get("state") == "COMPLETED" and not pending:
        pending_summary = "ninguno; no queda trabajo pendiente"
    milestone_criteria = [
        f"### {item} — {_text(state.get('milestones', {}).get(item, {}).get('title', item))}\n"
        + "\n".join(_criteria_lines(state.get("milestones", {}).get(item, {})))
        for item in state.get("milestone_order", [])
    ]
    persisted_stop_reason = (
        state.get("stop_reason")
        if state.get("state") != "COMPLETED"
        else "ninguno; estado completado"
    )
    return f"""# Informe final — {title}

- Proyecto: `{_text(state.get("project_id"))}`
- Implementación: `{_text(plan.get("implementation_id"))}`
- Plan: `{_text(plan.get("plan_hash"))}`
- Rama: `{_text(state.get("branch"))}`
- SHA base: `{_text(state.get("base_sha"))}`
- Último SHA validado: `{_text(state.get("last_validated_sha"))}`
- Estado final o actual: **{_text(state.get("state"))}**
- Hito actual: `{_text(state.get("current_milestone") or "ninguno")}`
- Generado: {generated_at}
- Revisión de eventos: {revision if revision is not None else "desconocida"}

## Hitos

{chr(10).join(milestone_lines)}

Pendientes: {pending_summary}.

## Criterios de aceptación

{chr(10).join(milestone_criteria) if milestone_criteria else "No hay criterios persistidos."}

## Agentes y turnos

{chr(10).join(agents)}

El esfuerzo efectivo se presenta únicamente cuando está confirmado por el runtime.
No se asigna consumo exacto de cuota a roles.

## Resultados estructurados de agentes

{chr(10).join(structured_lines)}

## Decisiones, correcciones e interrupciones

{chr(10).join(decisions) if decisions else "- Sin decisiones técnicas registradas como eventos."}

Motivo persistido: {_text(persisted_stop_reason)}.

Trabajo pendiente: {len(pending)} hito(s), {len(pending_tasks)} tarea(s) no completada(s).
Las tareas sin intentos persistidos se identifican como información ausente.

## Pruebas registradas

{chr(10).join(check_lines)}

## Hallazgos

{chr(10).join(finding_lines)}

## Checkpoints y publicación

{chr(10).join(checkpoint_lines)}

Estado de publicación: {_text(state.get("publication", {}).get("state", "sin publicación"))}.

## Evidencias y limitaciones

Índice de evidencias: {len(evidence.get("items", []))} artefactos verificados.
El índice marca los artefactos simulados u obsoletos, que no validan resultados actuales.

Se incluyen datos persistidos del supervisor y evidencia Git.
El informe identifica los turnos simulados y no afirma inferencia real.
La autonomía real permanece sujeta a autorización posterior.

## Continuidad

Continuar desde la rama `{_text(state.get("branch"))}` y el SHA validado
`{_text(state.get("last_validated_sha"))}`. Revisar primero el estado
**{_text(state.get("state"))}**, el trabajo pendiente y los cambios preservados
en el worktree administrado por Agent Studio. La ruta local se omite de esta exportación.
"""


def _summary(state: dict[str, Any], evidence: dict[str, Any]) -> str:
    plan = state.get("plan", {})
    completed = len(state.get("completed_milestones", []))
    total = len(state.get("milestone_order", []))
    pending = [
        item
        for item in state.get("milestone_order", [])
        if item not in state.get("completed_milestones", [])
    ]
    if state.get("state") == "COMPLETED" and not pending:
        pending_text = "No queda trabajo pendiente."
    elif pending:
        pending_text = "Pendientes: " + ", ".join(pending)
    else:
        pending_text = (
            "No hay hitos pendientes registrados; revisar el estado y motivo de la ejecución."
        )
    if state.get("stop_reason") and state.get("state") not in {"COMPLETED", "READY"}:
        pending_text += f" Motivo: {_text(state.get('stop_reason'))}."
    return f"""# Resumen para revisión

- Implementación: {_text(plan.get("implementation_id"))}
- Proyecto / rama: `{_text(state.get("project_id"))}` / `{_text(state.get("branch"))}`
- Estado: **{_text(state.get("state"))}**
- Hitos completados: {completed}/{total}
- SHA validado: `{_text(state.get("last_validated_sha"))}`
- Publicación: {_text(state.get("publication", {}).get("state", "desconocida"))}
- Trabajo pendiente: {pending_text}
- Pruebas objetivas registradas: {len(_tests_for(state, None))}
- Evidencias listadas: {len(evidence.get("items", []))}
- Riesgos y límites: el origen de cada turno identifica si fue simulado.
  AS.08 conserva la validación integral real.

Ver `FINAL_REPORT.md`, `git.json`, `usage.csv` e `evidence-index.json` para el detalle.
"""


def _git_summary(state: dict[str, Any], generated_at: str) -> dict[str, Any]:
    commits = []
    for row in state.get("checkpoints", []):
        intent = _matching_checkpoint_intent(state, row)
        persisted_parent = row.get("parent_sha")
        intent_parent = intent.get("identity", {}).get("parent_sha") if intent is not None else None
        parent_conflict = bool(
            intent
            and _is_git_sha(persisted_parent)
            and _is_git_sha(intent_parent)
            and persisted_parent != intent_parent
        )
        if parent_conflict:
            parent_sha = None
            parent_source = "conflicting_persisted_values"
        elif _is_git_sha(persisted_parent):
            parent_sha = persisted_parent
            parent_source = "checkpoint_record"
        elif _is_git_sha(intent_parent):
            parent_sha = intent_parent
            parent_source = "verified_intent"
        else:
            parent_sha = None
            parent_source = "unknown_or_ambiguous"
        commit_verified = bool(
            intent
            and intent.get("status") == "verified"
            and intent.get("commit_sha") == row.get("commit_sha")
            and intent.get("tree_sha") == row.get("tree_sha")
            and not parent_conflict
        )
        commits.append(
            {
                "milestone_id": row.get("milestone_id"),
                "commit_sha": row.get("commit_sha"),
                "commit_identity_status": "verified_intent"
                if commit_verified
                else "persisted_checkpoint",
                "parent_sha": parent_sha,
                "parent_sha_status": parent_source,
                "tree_sha": row.get("tree_sha"),
                "validated": row.get("validated", True),
                "operation_id": row.get("operation_id") or (intent or {}).get("operation_id"),
                "intent_status": (intent or {}).get("status", "unknown"),
            }
        )
    publication = state.get("publication", {})
    current_intent = publication.get("intent") if isinstance(publication, dict) else None
    publication_history = []
    for item in publication.get("history", []) if isinstance(publication, dict) else []:
        publication_history.append(_publication_history_item(state, item))
    public_publication = {
        "state": publication.get("state", "unknown")
        if isinstance(publication, dict)
        else "unknown",
        "remote_sha": publication.get("remote_sha") if isinstance(publication, dict) else None,
        "milestone_id": publication.get("milestone_id") if isinstance(publication, dict) else None,
        "intent_status": (
            current_intent.get("status", "unknown")
            if isinstance(current_intent, dict)
            else "unknown"
        ),
        "history": publication_history,
    }
    return {
        "repository": state.get("project_id"),
        "branch": state.get("branch"),
        "sha_initial": state.get("base_sha")
        or state.get("plan", {}).get("bindings", {}).get("base_sha"),
        "sha_validated": state.get("last_validated_sha"),
        "commits": commits,
        "trees": sorted({item["tree_sha"] for item in commits if item.get("tree_sha")}),
        "checkpoints": commits,
        "publication": public_publication,
        "remote": _sanitize_remote(state.get("remote")),
        "remote_verification": _safe_row(state.get("remote_verification", {})),
        "generated_at": generated_at,
    }


def _publication_history_item(
    state: dict[str, Any], history_item: dict[str, Any]
) -> dict[str, Any]:
    recorded_intent = history_item.get("intent", {})
    reconciled = _matching_publication_intent(state, history_item)
    identity = reconciled.get("identity", {}) if reconciled else {}
    remote_sha = history_item.get("remote_sha")
    verified = bool(
        history_item.get("state") == "VERIFIED"
        and reconciled
        and reconciled.get("status") == "verified"
        and _is_git_sha(remote_sha)
        and remote_sha == identity.get("local_sha")
    )
    return {
        "milestone_id": history_item.get("milestone_id"),
        "operation_id": history_item.get("operation_id"),
        "historical_state": history_item.get("state", "unknown"),
        "intent_status_at_record": recorded_intent.get("status", "unknown"),
        "reconciled_intent_status": reconciled.get("status", "unknown")
        if reconciled
        else "unknown",
        "reconciled_result": "verified" if verified else "pending_or_unknown",
        "remote_sha": remote_sha,
        "identity": _safe_row(identity),
    }


def _matching_publication_intent(
    state: dict[str, Any], history_item: dict[str, Any]
) -> dict[str, Any] | None:
    operation_id = history_item.get("operation_id")
    milestone_id = history_item.get("milestone_id")
    matches = []
    for intent in state.get("git_intents", []):
        if not isinstance(intent, dict) or intent.get("kind") != "push":
            continue
        identity = intent.get("identity")
        if not isinstance(identity, dict):
            continue
        intent_operation_id = intent.get("operation_id") or identity.get("operation_id")
        if (
            intent_operation_id == operation_id
            and (intent.get("milestone_id") or identity.get("milestone_id")) == milestone_id
            and identity.get("execution_id") == state.get("execution_id")
            and identity.get("project_id") == state.get("project_id")
            and identity.get("plan_hash") == state.get("plan", {}).get("plan_hash")
            and identity.get("branch") == state.get("branch")
            and identity.get("operation_id") == operation_id
        ):
            matches.append(intent)
    return matches[0] if len(matches) == 1 else None


def _usage_csv(state: dict[str, Any], budget: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "timestamp",
            "authorization_id",
            "window",
            "observation",
            "status",
            "observed_increment_points",
            "remaining_percent",
            "resets_at",
            "source",
        ]
    )
    authorizations = budget.get("authorizations", []) if isinstance(budget, dict) else []
    quota_rows = budget.get("usage_rows", []) if isinstance(budget, dict) else []
    current_id = budget.get("current_authorization_id") if isinstance(budget, dict) else None
    fallback_windows = budget.get("window_progress", {}) if isinstance(budget, dict) else {}
    emitted: set[tuple[str, str, str, str]] = set()

    def write_row(
        timestamp: Any,
        authorization_id: Any,
        window: str,
        observation: str,
        status: Any,
        increment: Any,
        remaining: Any,
        resets_at: Any,
        source: str,
    ) -> None:
        writer.writerow(
            [
                _text(timestamp) if timestamp else "unknown",
                _text(authorization_id) if authorization_id else "unknown",
                window,
                observation,
                _text(status) if status else "unknown",
                increment if increment is not None else "unknown",
                remaining if remaining is not None else "unknown",
                _text(resets_at) if resets_at else "unknown",
                source,
            ]
        )

    # Persisted quota CSV rows are the objective time-series observations. They
    # are supplied by the quota service filtered to this execution only.
    for item in quota_rows if isinstance(quota_rows, list) else []:
        if not isinstance(item, dict) or item.get("window") not in {"five_hours", "weekly"}:
            continue
        timestamp = item.get("timestamp")
        authorization_id = _authorization_at(authorizations, timestamp) or "unknown"
        used = _number(item.get("used_percent"))
        key = (
            str(timestamp or "unknown"),
            str(authorization_id),
            item["window"],
            str(item.get("event", "unknown")),
        )
        if key in emitted:
            continue
        emitted.add(key)
        write_row(
            timestamp,
            authorization_id,
            item["window"],
            item.get("event", "account_observation"),
            item.get("state", "unknown"),
            _number(item.get("account_increment_observed")),
            None if used is None else max(0.0, 100.0 - used),
            item.get("reset_at"),
            "synthetic" if state.get("mode") == "simulation" else "quota_ledger",
        )

    # Include every authorized baseline and the latest persisted progress for
    # each authorization/window. Missing observations stay explicit.
    for auth in authorizations if isinstance(authorizations, list) else []:
        if not isinstance(auth, dict):
            continue
        auth_id = auth.get("authorization_id") or "unknown"
        tracking = auth.get("tracking") if isinstance(auth.get("tracking"), dict) else {}
        for window in ("five_hours", "weekly"):
            rule = (
                auth.get("windows", {}).get(window, {})
                if isinstance(auth.get("windows"), dict)
                else {}
            )
            baseline = (
                _number(rule.get("baseline_used_percent")) if isinstance(rule, dict) else None
            )
            reset = rule.get("baseline_resets_at") if isinstance(rule, dict) else None
            baseline_already_in_history = (
                auth.get("authorized_at"),
                str(auth_id),
                window,
                "budget_authorized",
            ) in emitted
            if (baseline is not None or reset is not None) and not baseline_already_in_history:
                write_row(
                    auth.get("authorized_at"),
                    auth_id,
                    window,
                    "authorized_baseline",
                    "observed_at_authorization",
                    0.0,
                    None if baseline is None else max(0.0, 100.0 - baseline),
                    reset,
                    "synthetic" if state.get("mode") == "simulation" else "authorization",
                )
            else:
                write_row(
                    auth.get("authorized_at"),
                    auth_id,
                    window,
                    "authorized_baseline",
                    "unknown",
                    None,
                    None,
                    None,
                    "unknown",
                )
            progress = None
            for key in ("latest_progress", "stop_progress"):
                candidate = tracking.get(key)
                if isinstance(candidate, dict) and isinstance(candidate.get(window), dict):
                    progress = candidate[window]
            if (
                auth_id == current_id
                and isinstance(fallback_windows, dict)
                and isinstance(fallback_windows.get(window), dict)
            ):
                progress = fallback_windows[window]
            used = (
                _number(progress.get("last_account_used_percent"))
                if isinstance(progress, dict)
                else None
            )
            increment = (
                _number(progress.get("cumulative_account_increment_points"))
                if isinstance(progress, dict)
                else None
            )
            progress_reset = progress.get("resets_at") if isinstance(progress, dict) else None
            if used is not None or increment is not None or progress_reset is not None:
                write_row(
                    "unknown",
                    auth_id,
                    window,
                    "persisted_window_progress",
                    tracking.get("final_balance_freshness") or budget.get("status", "unknown"),
                    increment,
                    None if used is None else max(0.0, 100.0 - used),
                    progress_reset or reset,
                    "synthetic" if state.get("mode") == "simulation" else "quota_ledger",
                )
            elif (
                auth_id == current_id
                and isinstance(fallback_windows, dict)
                and window in fallback_windows
            ):
                write_row(
                    "unknown",
                    auth_id,
                    window,
                    "persisted_window_progress",
                    "unknown",
                    None,
                    None,
                    reset,
                    "unknown",
                )
            else:
                write_row(
                    "unknown",
                    auth_id,
                    window,
                    "not_observed",
                    "unknown",
                    None,
                    None,
                    reset,
                    "unknown",
                )

    if not authorizations:
        for window in ("five_hours", "weekly"):
            detail = fallback_windows.get(window) if isinstance(fallback_windows, dict) else None
            if isinstance(detail, dict):
                used = _number(detail.get("last_account_used_percent"))
                write_row(
                    "unknown",
                    current_id,
                    window,
                    "persisted_window_progress",
                    budget.get("status", "unknown"),
                    _number(detail.get("cumulative_account_increment_points")),
                    None if used is None else max(0.0, 100.0 - used),
                    detail.get("resets_at"),
                    "synthetic" if state.get("mode") == "simulation" else "quota_ledger",
                )
            else:
                write_row(
                    "unknown",
                    current_id,
                    window,
                    "not_observed",
                    "unknown",
                    None,
                    None,
                    None,
                    "unknown",
                )
    return output.getvalue().encode()


def _tests_for(state: dict[str, Any], milestone_id: str | None) -> list[dict[str, Any]]:
    rows = []
    for row in state.get("checks", []):
        if milestone_id is not None and row.get("milestone_id") != milestone_id:
            continue
        result = {
            key: _text(value) if isinstance(value, str) else value
            for key, value in row.items()
            if key
            in {
                "command_id",
                "milestone_id",
                "exit_code",
                "duration_ms",
                "required",
                "tree_sha",
                "truncated",
                "status",
                "evidence_ref",
            }
        }
        milestone_id_value = row.get("milestone_id")
        milestone = state.get("milestones", {}).get(milestone_id_value, {})
        check_tree = row.get("tree_sha")
        result["result_status"] = (
            "passed"
            if row.get("exit_code") == 0
            else "failed"
            if isinstance(row.get("exit_code"), int)
            else "unknown"
        )
        result["tree_relation"] = _check_tree_relation(
            state,
            milestone_id_value,
            check_tree,
            milestone if isinstance(milestone, dict) else {},
        )
        rows.append(result)
    return rows


def _check_tree_relation(
    state: dict[str, Any],
    milestone_id: Any,
    check_tree: Any,
    milestone: dict[str, Any],
) -> str:
    if not isinstance(check_tree, str) or not check_tree:
        return "unbound"

    current_tree = milestone.get("tree_sha")
    if isinstance(current_tree, str) and current_tree and check_tree == current_tree:
        return "current"

    validated_sha = milestone.get("validated_sha")
    validated_tree_sha = milestone.get("validated_tree_sha")
    checkpoints = state.get("checkpoints", [])
    matches = []
    if isinstance(checkpoints, list):
        for checkpoint in checkpoints:
            if (
                not isinstance(checkpoint, dict)
                or checkpoint.get("milestone_id") != milestone_id
                or checkpoint.get("tree_sha") != check_tree
                or not isinstance(checkpoint.get("commit_sha"), str)
            ):
                continue
            if isinstance(validated_sha, str) and checkpoint["commit_sha"] != validated_sha:
                continue
            if isinstance(validated_tree_sha, str) and checkpoint["tree_sha"] != validated_tree_sha:
                continue
            # A checkpoint is a validated local result. Prefer durable milestone
            # identity, and otherwise require its exact verified Git intent.
            milestone_binds_checkpoint = (
                isinstance(validated_sha, str)
                and isinstance(validated_tree_sha, str)
                and checkpoint["commit_sha"] == validated_sha
                and checkpoint["tree_sha"] == validated_tree_sha
            )
            if milestone_binds_checkpoint or _matching_checkpoint_intent(state, checkpoint):
                matches.append(checkpoint)
    if len(matches) == 1:
        return "validated_checkpoint"

    if isinstance(validated_tree_sha, str) and validated_tree_sha:
        if check_tree == validated_tree_sha:
            return "validated_tree"
        return "historical"
    if isinstance(current_tree, str) and current_tree:
        return "historical"
    return "unbound"


def _associate_check_milestones(checks: Any, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use durable validation events to associate legacy check rows to milestones."""
    rows = (
        [dict(row) for row in checks if isinstance(row, dict)] if isinstance(checks, list) else []
    )
    available = set(range(len(rows)))
    for event in events:
        if not isinstance(event, dict) or event.get("event") not in {
            "validation.completed",
            "validation.failed",
        }:
            continue
        details = event.get("details")
        if not isinstance(details, dict):
            continue
        milestone_id = details.get("milestone_id")
        command_id = details.get("command_id")
        if not isinstance(milestone_id, str) or not isinstance(command_id, str):
            continue
        candidates = [
            index
            for index in sorted(available)
            if rows[index].get("command_id") == command_id
            and rows[index].get("milestone_id") in {None, milestone_id}
            and rows[index].get("exit_code", details.get("exit_code"))
            == details.get("exit_code", rows[index].get("exit_code"))
            and rows[index].get("tree_sha", details.get("tree_sha"))
            == details.get("tree_sha", rows[index].get("tree_sha"))
        ]
        if not candidates:
            continue
        index = candidates[0]
        if not rows[index].get("milestone_id"):
            rows[index]["milestone_id"] = milestone_id
        for key in ("exit_code", "tree_sha"):
            if key not in rows[index] and key in details:
                rows[index][key] = details[key]
        available.remove(index)
    return rows


def _criteria_lines(milestone: dict[str, Any]) -> list[str]:
    criteria = milestone.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return ["- No hay criterios registrados."]
    lines = []
    for index, criterion in enumerate(criteria, start=1):
        if isinstance(criterion, dict):
            criterion_id = (
                criterion.get("id") or criterion.get("criterion_id") or f"Criterio {index}"
            )
            description = (
                criterion.get("text") or criterion.get("description") or criterion.get("title")
            )
            if description is None:
                description = "Descripción no registrada"
            evidence = criterion.get("evidence") or criterion.get("evidence_ref")
            validation = criterion.get("validation_result") or criterion.get("result")
        else:
            criterion_id = f"Criterio {index}"
            description = criterion
            evidence = None
            validation = None
        result_text = (
            _format_report_value(validation)
            if validation is not None
            else "sin resultado individual persistido"
        )
        evidence_text = (
            _format_report_value(evidence) if evidence is not None else "sin evidencia asociada"
        )
        lines.append(
            f"- **{_text(criterion_id)}:** {_text(description)}. "
            f"Resultado registrado: {result_text}. Evidencia: {evidence_text}."
        )
    return lines


def _matching_checkpoint_intent(
    state: dict[str, Any], checkpoint: dict[str, Any]
) -> dict[str, Any] | None:
    matches = []
    for intent in state.get("git_intents", []):
        if not isinstance(intent, dict) or intent.get("kind") != "checkpoint":
            continue
        identity = intent.get("identity")
        if not isinstance(identity, dict):
            continue
        if (
            intent.get("status") == "verified"
            and intent.get("milestone_id") == checkpoint.get("milestone_id")
            and intent.get("commit_sha") == checkpoint.get("commit_sha")
            and intent.get("tree_sha") == checkpoint.get("tree_sha")
            and identity.get("execution_id") == state.get("execution_id")
            and identity.get("project_id") == state.get("project_id")
            and identity.get("plan_hash") == state.get("plan", {}).get("plan_hash")
            and identity.get("branch") == state.get("branch")
            and (
                not checkpoint.get("operation_id")
                or intent.get("operation_id") == checkpoint.get("operation_id")
            )
        ):
            matches.append(intent)
    return matches[0] if len(matches) == 1 else None


def _is_git_sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40,64}", value) is not None


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = float(value)
        except ValueError:
            return None
        return parsed if parsed == parsed and abs(parsed) != float("inf") else None
    return None


def _authorization_at(authorizations: Any, timestamp: Any) -> str | None:
    if not isinstance(authorizations, list) or not isinstance(timestamp, str):
        return None
    eligible = [
        item
        for item in authorizations
        if isinstance(item, dict)
        and isinstance(item.get("authorized_at"), str)
        and item["authorized_at"] <= timestamp
    ]
    if not eligible:
        return None
    latest = max(item["authorized_at"] for item in eligible)
    selected_items = [item for item in eligible if item["authorized_at"] == latest]
    if len(selected_items) != 1:
        return None
    selected = selected_items[0]
    return (
        selected.get("authorization_id")
        if isinstance(selected.get("authorization_id"), str)
        else None
    )


def _milestone_implementation(
    mid: str,
    milestone: dict[str, Any],
    state: dict[str, Any],
    structured_results: dict[str, dict[str, Any]],
) -> str:
    tasks = [row for row in state.get("tasks", []) if row.get("milestone_id") == mid]
    turns = [row for row in state.get("role_turns", []) if row.get("milestone_id") == mid]
    task_lines = [
        f"- {_text(row.get('task_id'))}: {_state_label(row.get('state'))}; "
        f"intento {_text(row.get('attempt') or 'no registrado')}; "
        f"rol {_text(row.get('role') or 'no registrado')}"
        for row in tasks
    ] or ["- No hay tareas persistidas; no se puede inferir si no existieron o si faltan datos."]
    turn_lines = [
        f"- {_text(row.get('role'))}: {_text(row.get('status'))}, "
        f"tarea {_text(row.get('task_id'))}, esfuerzo solicitado "
        f"{_text(row.get('requested_effort'))}, origen {_text(row.get('source'))}"
        for row in turns
    ] or ["- Sin turnos registrados."]
    structured_lines = _structured_role_lines(turns, structured_results)
    return f"""# Implementación — {mid}

Estado: **{_text(milestone.get("state", "Pendiente"))}**

{_text(milestone.get("title", mid))}

## Tareas

{chr(10).join(task_lines)}

## Evidencia solicitada por el plan

```json
{_json(_safe_row(milestone.get("evidence_requirements", {}))).decode()}
```

## Turnos

{chr(10).join(turn_lines)}

## Resultados estructurados

{chr(10).join(structured_lines)}
"""


def _milestone_validation(
    mid: str,
    milestone: dict[str, Any],
    state: dict[str, Any],
    structured_results: dict[str, dict[str, Any]],
) -> str:
    findings = [row for row in state.get("findings", []) if row.get("milestone_id") == mid]
    tests = _tests_for(state, mid)
    criteria = _criteria_lines(milestone)
    test_lines = [
        f"- `{_text(row.get('command_id'))}`: {_text(row.get('result_status'))}; "
        f"exit {row.get('exit_code', 'desconocido')}; duración "
        f"{row.get('duration_ms', 'no registrada')} ms; árbol "
        f"`{_text(row.get('tree_sha') or 'desconocido')}`; relación de árbol "
        f"{_text(row.get('tree_relation'))}"
        for row in tests
    ] or ["- Sin pruebas registradas."]
    finding_lines = [
        f"- [{_text(row.get('severity'))}] {_text(row.get('description', row.get('finding_id')))}"
        for row in findings
    ] or ["- Sin hallazgos registrados."]
    validation_turns = [
        row
        for row in state.get("role_turns", [])
        if row.get("milestone_id") == mid and row.get("role") == "validator"
    ]
    validation_lines = _structured_role_lines(validation_turns, structured_results)
    return f"""# Validación — {mid}

Estado: **{_text(milestone.get("state", "Pendiente"))}**

## Criterios de aceptación

{chr(10).join(criteria)}

## Pruebas

{chr(10).join(test_lines)}

## Hallazgos

{chr(10).join(finding_lines)}

## Evidencia solicitada por el plan

```json
{_json(_safe_row(milestone.get("evidence_requirements", {}))).decode()}
```

El resultado del agente Validator se conserva en el ledger.
Su texto no sustituye los checks objetivos ni el tree SHA validado.

## Resultado estructurado del Validator

{chr(10).join(validation_lines)}
"""


def _structured_role_lines(
    turns: list[dict[str, Any]], structured_results: dict[str, dict[str, Any]]
) -> list[str]:
    lines: list[str] = []
    fields_by_role = {
        "implementer": (
            ("work_summary", "Trabajo realizado"),
            ("changed_files", "Archivos declarados"),
            ("limitations", "Limitaciones"),
            ("pending_problems", "Pendientes"),
        ),
        "validator": (
            ("verdict", "Veredicto del agente"),
            ("reviewed_tree_sha", "Árbol revisado"),
            ("criteria_covered", "Criterios revisados"),
            ("findings", "Hallazgos"),
        ),
        "orchestrator": (
            ("state", "Resultado del hito"),
            ("tasks_completed", "Tareas propuestas como completadas"),
            ("decisions", "Decisiones declaradas"),
            ("pending_findings", "Pendientes declarados"),
            ("blocking_reason", "Bloqueo declarado"),
        ),
    }
    for turn in turns:
        role = turn.get("role")
        fields = fields_by_role.get(role)
        reference = turn.get("result_ref")
        if not fields or not isinstance(reference, str):
            continue
        result = structured_results.get(reference)
        if not isinstance(result, dict):
            continue
        lines.append(
            f"### {_text(role)} · {_text(turn.get('milestone_id'))} · "
            f"tarea {_text(turn.get('task_id'))} · intento {_text(turn.get('attempt'))}"
        )
        for key, label in fields:
            value = result.get(key)
            if value is None or value == "" or value == [] or value == {}:
                continue
            lines.append(f"- **{label}:** {_format_report_value(value)}")
    return lines or ["- No hay resultados estructurados persistidos para estos turnos."]


def _format_report_value(value: Any) -> str:
    if isinstance(value, list):
        parts = [
            _json(_safe_row(item)).decode() if isinstance(item, dict) else _text(item)
            for item in value[:128]
        ]
        return "; ".join(parts)
    if isinstance(value, dict):
        return _json(_safe_row(value)).decode()
    return _text(value)


def _read_evidence(
    root: Path | None, state: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, bytes]]:
    items: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}
    if root is None:
        return {"execution_id": state.get("execution_id"), "items": items}, payloads
    folder = root / str(state.get("execution_id")) / "results" / "evidence"
    if not folder.exists():
        return {"execution_id": state.get("execution_id"), "items": items}, payloads
    if folder.is_symlink() or not folder.is_dir():
        raise ResultsError("evidence directory is unsafe")
    manifest_path = folder / "index.json"
    if not manifest_path.exists():
        return {"execution_id": state.get("execution_id"), "items": items}, payloads
    if (
        manifest_path.is_symlink()
        or not manifest_path.is_file()
        or manifest_path.stat().st_size > 512 * 1024
    ):
        raise ResultsError("evidence manifest is unsafe")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ResultsError("evidence manifest cannot be read") from exc
    records = manifest.get("items") if isinstance(manifest, dict) else None
    if not isinstance(records, list) or len(records) > MAX_EVIDENCE_FILES:
        raise ResultsError("evidence manifest exceeds supported limits")
    seen: set[str] = set()
    total_evidence_bytes = 0
    for item in records:
        if not isinstance(item, dict) or item.get("execution_id") != state.get("execution_id"):
            raise ResultsError("evidence identity does not match the execution")
        required = {
            "execution_id",
            "milestone_id",
            "task_id",
            "attempt",
            "role",
            "type",
            "path",
            "created_at",
            "tree_sha",
            "result",
            "source",
            "size",
            "sha256",
        }
        if frozenset(item) not in {frozenset(required), frozenset(required | {"execution_state"})}:
            raise ResultsError("evidence metadata is invalid")
        if (
            item.get("role") not in {"orchestrator", "implementer", "validator", "user"}
            or item.get("type")
            not in {
                "screenshot",
                "browser_report",
                "test_result",
                "implementation_report",
                "validation_report",
                "other",
            }
            or item.get("source")
            not in {"user_submitted", "synthetic", "simulated", "real", "incomplete"}
            or not isinstance(item.get("size"), int)
            or isinstance(item.get("size"), bool)
            or not isinstance(item.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        ):
            raise ResultsError("evidence classification or integrity metadata is invalid")
        rel = item.get("path")
        if not isinstance(rel, str) or not _safe_relative(rel) or rel in seen:
            raise ResultsError("evidence path is invalid or duplicated")
        if Path(rel).suffix.lower() not in {
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".json",
            ".txt",
            ".csv",
            ".md",
        }:
            raise ResultsError("evidence file type is not allowed")
        seen.add(rel)
        path = folder / rel
        current = folder
        has_symlink_parent = False
        for part in PurePosixPath(rel).parts:
            current = current / part
            has_symlink_parent = has_symlink_parent or current.is_symlink()
        if has_symlink_parent or path.is_symlink() or not path.is_file():
            raise ResultsError("evidence file is missing or unsafe")
        data = path.read_bytes()
        total_evidence_bytes += len(data)
        if (
            len(data) > MAX_EVIDENCE_FILE_BYTES
            or total_evidence_bytes > 48 * 1024 * 1024
            or len(data) != item.get("size")
        ):
            raise ResultsError("evidence file size does not match its manifest")
        digest = hashlib.sha256(data).hexdigest()
        if digest != item.get("sha256"):
            raise ResultsError("evidence integrity verification failed")
        milestone = item.get("milestone_id")
        if not isinstance(milestone, str) or milestone not in state.get("milestone_order", []):
            raise ResultsError("evidence milestone identity is invalid")
        current_tree = state.get("milestones", {}).get(milestone, {}).get("tree_sha")
        bound_tree = item.get("tree_sha")
        stale = bool(bound_tree and current_tree and bound_tree != current_tree)
        captured_state = item.get("execution_state", "UNKNOWN")
        current_state = state.get("state", "UNKNOWN")
        if stale:
            freshness = "stale"
        elif captured_state == "UNKNOWN":
            freshness = "historical_context_unknown" if current_state != "UNKNOWN" else "unknown"
        elif captured_state != current_state:
            freshness = "historical"
        elif bound_tree is None:
            freshness = "unbound"
        else:
            freshness = "current"
        item_copy = dict(item)
        item_copy.update(
            {
                # The stored filename is generated from a UUID plus a
                # sanitized original name. Keep only the display basename;
                # the portable ZIP path remains content-addressed.
                "display_name": Path(rel).name.partition("-")[2] or Path(rel).name,
                "captured_execution_state": captured_state,
                "current_execution_state": current_state,
                "tree_relationship": (
                    "unbound" if bound_tree is None else "stale_tree" if stale else "tree_bound"
                ),
                "tree_sha_current": current_tree,
                "freshness": freshness,
                "tree_matches_current": bool(
                    bound_tree and current_tree and bound_tree == current_tree and not stale
                ),
                "provenance": item.get("source", "unknown"),
            }
        )
        export_path = f"evidence/{milestone}/{digest[:16]}{Path(rel).suffix.lower()}"
        item_copy["path"] = export_path
        items.append(_safe_row(item_copy))
        payloads[export_path] = data
    return {"execution_id": state.get("execution_id"), "items": items}, payloads


def _validate_bundle(files: dict[str, bytes]) -> None:
    if len(files) > MAX_BUNDLE_FILES:
        raise ResultsError("result bundle contains too many files")
    total = 0
    seen: set[str] = set()
    for name, content in files.items():
        if not isinstance(content, bytes) or not _safe_relative(name) or name in seen:
            raise ResultsError("result bundle contains an unsafe path or duplicate")
        seen.add(name)
        total += len(content)
    if total > MAX_BUNDLE_BYTES:
        raise ResultsError("result bundle exceeds the supported size limit")


def _safe_relative(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(value)
        and "\\" not in value
        and not path.is_absolute()
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def _safe_id(value: Any) -> str:
    text = str(value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", text):
        raise ResultsError("milestone identity is invalid")
    return text


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()


def _text(value: Any) -> str:
    if value is None:
        return "—"
    return _sanitize_string(str(value), 4000)


def _sanitize_string(value: str, limit: int | None = None) -> str:
    raw = value.replace("\x00", "")
    if limit is not None:
        raw = raw[:limit]
    raw = URL_PATTERN.sub(lambda match: _sanitize_url(match.group(0)), raw)
    for pattern in SECRET_PATTERNS:
        raw = pattern.sub("[REDACTED]", raw)
    raw = LOCAL_PATH_PATTERN.sub("[LOCAL_PATH]", raw)
    raw = WINDOWS_PATH_PATTERN.sub("[LOCAL_PATH]", raw)
    # Keep only host and repository identity for common SSH/scp Git remotes.
    raw = re.sub(
        r"(?<![A-Za-z0-9._-])[^\s/@:]+@([A-Za-z0-9.-]+):(/?[^\s,;]+)",
        r"\1:\2",
        raw,
    )
    return raw.replace("\r", "")


def _safe_row(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[RUTA LOCAL OMITIDA]"
            if str(key).lower() in {"workspace", "worktree_path", "repository_path"}
            or str(key).lower() in {"path", "remote", "fetch_url", "push_url"}
            and isinstance(item, str)
            and (Path(item).is_absolute() or item.startswith("file://"))
            else _safe_row(item)
            for key, item in value.items()
            if not re.search(
                r"prompt|token|credential|password|passwd|secret|api[_-]?key|email|conversation|payload|private_key",
                str(key),
                re.I,
            )
            and key not in {"stdout", "stderr", "raw"}
        }
    if isinstance(value, list):
        return [_safe_row(item) for item in value[:256]]
    if isinstance(value, str):
        return _text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _text(value)


def _event_note(event: dict[str, Any]) -> str:
    details = event.get("details", {})
    keys = ("reason", "milestone_id", "task_id", "role", "status", "tree_sha", "commit_sha")
    return (
        ", ".join(
            f"{key}={_text(details[key])}"
            for key in keys
            if isinstance(details, dict) and key in details
        )
        or "sin detalles resumibles"
    )


def _sanitize_remote(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if "://" in raw:
        try:
            parsed = urlsplit(raw)
            host = parsed.hostname
            if not host:
                return "[REMOTE OMITTED]"
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            if parsed.port is not None:
                host = f"{host}:{parsed.port}"
            if parsed.scheme == "file" or Path(parsed.path).is_absolute() and not host:
                return "[LOCAL REMOTE OMITTED]"
            return _sanitize_string(urlunsplit((parsed.scheme, host, parsed.path, "", "")), 512)
        except ValueError:
            return "[REMOTE OMITTED]"
    scp_remote = re.fullmatch(r"(?:[^/@:]+@)?([^:/]+):(.+)", raw)
    if scp_remote:
        host, repository_path = scp_remote.groups()
        if repository_path.startswith("/"):
            return "[LOCAL REMOTE OMITTED]"
        return _sanitize_string(f"{host}:{repository_path}", 512)
    if Path(raw).is_absolute():
        return "[LOCAL REMOTE OMITTED]"
    return _sanitize_string(raw, 512)


def _sanitize_url(value: str) -> str:
    trailing = ""
    while value and value[-1] in ".,;)]}":
        trailing = value[-1] + trailing
        value = value[:-1]
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if not host:
            return "[URL OMITTED]" + trailing
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", "")) + trailing
    except ValueError:
        return "[URL OMITTED]" + trailing


def _sanitize_export_files(files: dict[str, bytes]) -> dict[str, bytes]:
    sanitized: dict[str, bytes] = {}
    for path, content in files.items():
        if Path(path).suffix.lower() in {".md", ".json", ".csv", ".txt"}:
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ResultsError("text result file is not valid UTF-8") from exc
            sanitized[path] = "\n".join(
                _sanitize_string(line) for line in text.split("\n")
            ).encode()
        else:
            sanitized[path] = content
    _validate_bundle(sanitized)
    return sanitized


def _state_label(value: Any) -> str:
    labels = {
        "PENDING": "Pendiente",
        "READY": "Preparada",
        "RUNNING": "En curso",
        "STOPPING": "Interrumpiendo",
        "PAUSED": "Pausada",
        "BLOCKED": "Bloqueada",
        "FAILED": "Fallida",
        "CANCELLED": "Cancelada",
        "COMPLETED": "Completada",
        "VALIDATING": "Validando",
        "IMPLEMENTING": "Implementando",
        "CORRECTING": "Corrigiendo",
    }
    return labels.get(str(value), _text(value or "desconocido"))


def _kind(path: str) -> str:
    if path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "image"
    if path.endswith(".csv"):
        return "csv"
    if path.endswith(".json"):
        return "json"
    return "markdown"
