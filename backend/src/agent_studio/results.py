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
)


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
    files: dict[str, bytes] = {
        "FINAL_REPORT.md": _final_report(
            execution, events, generated_at, evidence, revision, structured_results or {}
        ).encode(),
        "SUMMARY.md": _summary(execution, evidence).encode(),
        "git.json": _json(_git_summary(execution, generated_at)),
        "usage.csv": _usage_csv(execution, budget or {}),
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
            milestone_id, milestone, execution, structured_results or {}
        ).encode()
        files[prefix + "tests.json"] = _json(_tests_for(execution, milestone_id))
        continuity = [
            _safe_row(item)
            for item in execution.get("continuity", [])
            if item.get("milestone_id") == milestone_id
        ]
        files[prefix + "continuity.json"] = _json(continuity)
    _validate_bundle(files)
    return files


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
    structured_lines = _structured_role_lines(
        state.get("role_turns", []), structured_results
    )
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
        f"- `{_text(row.get('command_id', 'validación'))}`: "
        f"exit {row.get('exit_code', 'desconocido')}, "
        f"{row.get('duration_ms', '—')} ms, árbol `{_text(row.get('tree_sha', '—'))}`"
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

Pendientes: {", ".join(pending) if pending else "ninguno"}.

## Agentes y turnos

{chr(10).join(agents)}

El esfuerzo efectivo se presenta únicamente cuando está confirmado por el runtime.
No se asigna consumo exacto de cuota a roles.

## Resultados estructurados de agentes

{chr(10).join(structured_lines)}

## Decisiones, correcciones e interrupciones

{chr(10).join(decisions) if decisions else "- Sin decisiones técnicas registradas como eventos."}

Motivo persistido: {_text(state.get("stop_reason") or "ninguno")}.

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
    return f"""# Resumen para revisión

- Implementación: {_text(plan.get("implementation_id"))}
- Proyecto / rama: `{_text(state.get("project_id"))}` / `{_text(state.get("branch"))}`
- Estado: **{_text(state.get("state"))}**
- Hitos completados: {completed}/{total}
- SHA validado: `{_text(state.get("last_validated_sha"))}`
- Trabajo pendiente: {_text(state.get("stop_reason") or "consultar hitos aún no completados")}
- Pruebas objetivas registradas: {len(state.get("checks", []))}
- Evidencias listadas: {len(evidence.get("items", []))}
- Riesgos y límites: el origen de cada turno identifica si fue simulado.
  AS.08 conserva la validación integral real.

Ver `FINAL_REPORT.md`, `git.json`, `usage.csv` e `evidence-index.json` para el detalle.
"""


def _git_summary(state: dict[str, Any], generated_at: str) -> dict[str, Any]:
    commits = []
    for row in state.get("checkpoints", []):
        commits.append(
            {
                "milestone_id": row.get("milestone_id"),
                "commit_sha": row.get("commit_sha"),
                "parent_sha": row.get("parent_sha"),
                "tree_sha": row.get("tree_sha"),
                "validated": row.get("validated", True),
            }
        )
    return {
        "repository": state.get("project_id"),
        "branch": state.get("branch"),
        "sha_initial": state.get("base_sha"),
        "sha_validated": state.get("last_validated_sha"),
        "commits": commits,
        "trees": sorted({item["tree_sha"] for item in commits if item.get("tree_sha")}),
        "checkpoints": commits,
        "publication": _safe_row(state.get("publication", {})),
        "remote": _sanitize_remote(state.get("remote")),
        "remote_verification": _safe_row(state.get("remote_verification", {})),
        "generated_at": generated_at,
    }


def _usage_csv(state: dict[str, Any], budget: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "timestamp",
            "authorization_id",
            "window",
            "status",
            "observed_increment_points",
            "remaining_percent",
            "resets_at",
        ]
    )
    authorizations = budget.get("authorizations", []) if isinstance(budget, dict) else []
    rows = budget.get("history", []) if isinstance(budget, dict) else []
    windows = budget.get("window_progress", {}) if isinstance(budget, dict) else {}
    for observation in rows:
        for window, detail in (observation.get("windows", {}) or {}).items():
            writer.writerow(
                [
                    observation.get("timestamp", ""),
                    observation.get("authorization_id", ""),
                    window,
                    observation.get("status", ""),
                    detail.get("cumulative_account_increment_points", ""),
                    detail.get("remaining_percent", ""),
                    detail.get("resets_at", ""),
                ]
            )
    if not rows:
        for window, detail in windows.items():
            writer.writerow(
                [
                    budget.get("observed_at", ""),
                    budget.get("current_authorization_id", ""),
                    window,
                    budget.get("status", ""),
                    detail.get("cumulative_account_increment_points", ""),
                    detail.get("remaining_percent", ""),
                    detail.get("resets_at", ""),
                ]
            )
    for item in authorizations:
        if not rows:
            writer.writerow(
                [
                    item.get("authorized_at", ""),
                    item.get("authorization_id", ""),
                    "",
                    item.get("status", "authorized"),
                    "",
                    "",
                    "",
                ]
            )
    return output.getvalue().encode()


def _tests_for(state: dict[str, Any], milestone_id: str | None) -> list[dict[str, Any]]:
    rows = []
    for row in state.get("checks", []):
        if milestone_id is not None and row.get("milestone_id") != milestone_id:
            continue
        rows.append(
            {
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
        )
    return rows


def _milestone_implementation(
    mid: str,
    milestone: dict[str, Any],
    state: dict[str, Any],
    structured_results: dict[str, dict[str, Any]],
) -> str:
    tasks = [row for row in state.get("tasks", []) if row.get("milestone_id") == mid]
    turns = [row for row in state.get("role_turns", []) if row.get("milestone_id") == mid]
    task_lines = [
        f"- {_text(row.get('task_id'))}: {_text(row.get('state'))} "
        f"(intento {_text(row.get('attempt', '—'))})"
        for row in tasks
    ] or ["- Sin tareas persistidas."]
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
    criteria = ", ".join(str(item) for item in milestone.get("criteria", [])) or "no registrados"
    test_lines = [
        f"- {_text(row.get('command_id'))}: exit {row.get('exit_code', 'desconocido')}"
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

Criterios revisados: {criteria}.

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
        if set(item) != required:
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
        stale = bool(item.get("tree_sha") and current_tree and item["tree_sha"] != current_tree)
        item_copy = dict(item)
        item_copy["freshness"] = "stale" if stale else "current_or_unbound"
        items.append(_safe_row(item_copy))
        if not stale:
            payloads["evidence/" + rel] = data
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
    raw = str(value).replace("\x00", "")[:4000]
    for pattern in SECRET_PATTERNS:
        raw = pattern.sub("[REDACTED]", raw)
    raw = re.sub(r"(?<![A-Za-z0-9])/(?:home|Users)/[^/\s]+", "[LOCAL_HOME]", raw)
    return raw.replace("\r", "")


def _safe_row(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[RUTA LOCAL OMITIDA]"
            if str(key).lower() in {"workspace", "worktree_path", "repository_path"}
            else _safe_row(item)
            for key, item in value.items()
            if not re.search(r"prompt|token|credential|email|conversation|payload", str(key), re.I)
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
            return urlunsplit((parsed.scheme, host, parsed.path, "", ""))[:512]
        except ValueError:
            return "[REMOTE OMITTED]"
    if re.fullmatch(r"[^/@:]+@[^:/]+:.+", raw):
        raw = raw.split("@", 1)[1]
    if Path(raw).is_absolute():
        return "[LOCAL REMOTE OMITTED]"
    return raw[:512]


def _kind(path: str) -> str:
    if path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "image"
    if path.endswith(".csv"):
        return "csv"
    if path.endswith(".json"):
        return "json"
    return "markdown"
