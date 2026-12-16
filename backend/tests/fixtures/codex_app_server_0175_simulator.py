import json
import os
import sys
import time
from pathlib import Path

threads = {}
state_file = os.environ.get("AGENT_STUDIO_TEST_STATE_FILE")
if state_file and Path(state_file).is_file():
    threads = json.loads(Path(state_file).read_text(encoding="utf-8"))
counter = len(threads)
rpc_log = os.environ.get("AGENT_STUDIO_TEST_RPC_LOG")
resume_failure_used = any(thread.get("resume_rejected") for thread in threads.values())


def persist_threads():
    if state_file:
        Path(state_file).write_text(json.dumps(threads, separators=(",", ":")), encoding="utf-8")


def send(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def result_for(params):
    payload = json.loads(params["input"][0]["text"].split("\n\n", 1)[1])
    role, context = payload["role"], payload["context"]
    if role == "orchestrator":
        existing = context.get("task")
        if existing:
            return {**existing, "objective": "Correct the Validator finding within the same task."}
        return {
            "schema_version": "1.0",
            "execution_id": context["execution_id"],
            "milestone_id": context["milestone_id"],
            "task_id": context["task_id"],
            "requesting_role": "orchestrator",
            "recipient_role": "implementer",
            "parent_task_id": None,
            "objective": context["objective"],
            "scope": context["implementer_scope"],
            "constraints": ["no-recursive-delegation", "no-publication"],
            "acceptance_criteria": [item["id"] for item in context["acceptance_criteria"]],
            "references": [context["specification_ref"]],
            "base_sha": context["base_sha"],
            "workspace": context["workspace"],
            "model": "gpt-6-luna",
            "effort": context["authorized_effort"],
            "effort_escalation_reason": None,
            "permission": {**context["authorized_permission"], "allow_publish": False},
            "expected_deliverables": context["deliverables"],
        }
    if role == "implementer":
        task = context["task"]
        path = Path(task["workspace"]) / task["expected_deliverables"][0]
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.environ.get("AGENT_STUDIO_TEST_INVALID_RESULT") == "1":
            path.write_text("simulated implementation\n")
            return {"schema_version": "1.0", "unexpected": True}
        incomplete = (
            os.environ.get("AGENT_STUDIO_TEST_CORRECTION") == "1"
            and context["milestone_id"] == "SIM.01"
            and context["attempt"] == 0
        )
        path.write_text("missing behavior\n" if incomplete else "required behavior present\n")
        return {
            "schema_version": "1.0",
            "execution_id": context["execution_id"],
            "milestone_id": context["milestone_id"],
            "task_id": context["task_id"],
            "work_summary": "Implemented authorized deliverables using simulated runtime tools.",
            "changed_files": task["expected_deliverables"],
            "checks": [],
            "continuity": "",
        }
    if role == "validator":
        criteria = context["acceptance_criteria"]
        path = Path(context["workspace"]) / context["actual_changed_paths"][0]
        incomplete = path.exists() and path.read_text().startswith("missing behavior")
        findings = (
            [
                {
                    "finding_id": "FIXTURE.MISSING-BEHAVIOR",
                    "criterion_id": criteria[0]["id"],
                    "severity": "major",
                    "description": "The first implementation leaves required behavior absent.",
                    "reproduction_steps": ["Inspect the authorized deliverable."],
                    "expected": "Required behavior is present.",
                    "observed": "The fixture file reports missing behavior.",
                    "evidence_refs": [],
                }
            ]
            if incomplete
            else []
        )
        refs = ["command:" + item["command_id"] for item in context["checks"]]
        return {
            "schema_version": "1.0",
            "execution_id": context["execution_id"],
            "milestone_id": context["milestone_id"],
            "task_id": context["task_id"],
            "verdict": "CHANGES_REQUIRED" if incomplete else "APPROVED",
            "reviewed_tree_sha": context["reviewed_tree_sha"],
            "criteria_covered": [
                item["id"] for item in criteria if not incomplete or item == criteria[-1]
            ],
            "findings": findings,
            "evidence_refs": refs or context["evidence_refs"],
        }
    raise ValueError("unexpected role")


while True:
    line = sys.stdin.readline()
    if not line:
        break
    message = json.loads(line)
    method = message.get("method")
    params = message.get("params", {})
    if rpc_log and isinstance(method, str):
        with open(rpc_log, "a", encoding="utf-8") as log:
            log.write(method + "\n")
    if method == "initialized":
        continue
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"serverInfo": {"version": "0.175.0"}}})
    elif method == "account/read":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"account": {"type": "chatgpt"}}})
    elif method == "account/rateLimits/read":
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "ordinaryUsageAllowed": True,
                    "rateLimits": {
                        "primary": {
                            "windowDurationMins": 300,
                            "usedPercent": 10,
                            "resetsAt": 2000000000,
                        },
                        "secondary": {
                            "windowDurationMins": 10080,
                            "usedPercent": 20,
                            "resetsAt": 2000000000,
                        },
                    },
                },
            }
        )
    elif method == "model/list":
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "data": [
                        {
                            "model": "gpt-6-luna",
                            "hidden": False,
                            "supportedReasoningEfforts": [
                                {"reasoningEffort": v} for v in ("low", "medium", "high", "xhigh")
                            ],
                        }
                    ],
                    "nextCursor": None,
                },
            }
        )
    elif method == "hooks/list":
        cwds = params.get(
            "cwds", [threads[params["threadId"]]["cwd"]] if "threadId" in params else []
        )
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "data": [
                        {"cwd": cwd, "errors": [], "warnings": [], "hooks": []} for cwd in cwds
                    ]
                },
            }
        )
    elif method == "thread/start":
        if (
            params.get("model") != "gpt-6-luna"
            or params.get("serviceTier") != "default"
            or params.get("allowProviderModelFallback") is not False
            or not isinstance(params.get("developerInstructions"), str)
            or not params.get("config", {})
            .get("features", {})
            .get("multi_agent_v2", {})
            .get("disable_native_tools")
        ):
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32000, "message": "role session policy was not explicit"},
                }
            )
            continue
        counter += 1
        thread_id = "runtime-thread-" + str(counter)
        cwd = params["cwd"]
        thread = {
            "id": thread_id,
            "cwd": cwd,
            "model": "gpt-6-luna",
            "status": {"type": "idle", "activeFlags": []},
            "turns": [],
            "start_params": params,
        }
        threads[thread_id] = thread
        persist_threads()
        sandbox_type = {
            "read-only": "readOnly",
            "workspace-write": "workspaceWrite",
            "danger-full-access": "dangerFullAccess",
        }[params["sandbox"]]
        config = params.get("config", {}).get("sandbox_workspace_write", {})
        sandbox = (
            {
                "type": sandbox_type,
                "writableRoots": config.get("writable_roots", []),
                "networkAccess": config.get("network_access", False),
            }
            if sandbox_type != "dangerFullAccess"
            else {"type": sandbox_type}
        )
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "thread": thread,
                    "model": "gpt-6-luna",
                    "modelProvider": "openai",
                    "cwd": cwd,
                    "runtimeWorkspaceRoots": params["runtimeWorkspaceRoots"],
                    "serviceTier": "default",
                    "approvalPolicy": params["approvalPolicy"],
                    "sandbox": sandbox,
                },
            }
        )
    elif method == "thread/read":
        send(
            {"jsonrpc": "2.0", "id": request_id, "result": {"thread": threads[params["threadId"]]}}
        )
    elif method == "thread/resume":
        thread = threads[params["threadId"]]
        if os.environ.get("AGENT_STUDIO_TEST_RESUME_FAILURE") == "1" and not resume_failure_used:
            resume_failure_used = True
            thread["resume_rejected"] = True
            persist_threads()
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": -32003,
                        "message": "simulated resume rejection for confirmed idle thread",
                    },
                }
            )
            continue
        original = thread["start_params"]
        sandbox_type = {
            "read-only": "readOnly",
            "workspace-write": "workspaceWrite",
            "danger-full-access": "dangerFullAccess",
        }[original["sandbox"]]
        config = original.get("config", {}).get("sandbox_workspace_write", {})
        sandbox = (
            {
                "type": sandbox_type,
                "writableRoots": config.get("writable_roots", []),
                "networkAccess": config.get("network_access", False),
            }
            if sandbox_type != "dangerFullAccess"
            else {"type": sandbox_type}
        )
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "thread": thread,
                    "model": "gpt-6-luna",
                    "modelProvider": "openai",
                    "cwd": thread["cwd"],
                    "runtimeWorkspaceRoots": original["runtimeWorkspaceRoots"],
                    "serviceTier": "default",
                    "approvalPolicy": original["approvalPolicy"],
                    "sandbox": sandbox,
                },
            }
        )
    elif method == "thread/turns/list":
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"data": threads[params["threadId"]]["turns"], "nextCursor": None},
            }
        )
    elif method == "thread/compact/start":
        thread = threads[params["threadId"]]
        source = next(
            turn["id"] for turn in reversed(thread["turns"]) if turn["status"] == "failed"
        )
        send({"jsonrpc": "2.0", "id": request_id, "result": {}})
        send(
            {
                "jsonrpc": "2.0",
                "method": "thread/compacted",
                "params": {"threadId": params["threadId"], "turnId": source},
            }
        )
    elif method == "turn/start":
        thread = threads[params["threadId"]]
        payload = json.loads(params["input"][0]["text"].split("\n\n", 1)[1])
        if (
            not isinstance(params.get("outputSchema"), dict)
            or params["outputSchema"].get("type") != "object"
            or params.get("model") != "gpt-6-luna"
            or params.get("serviceTierForTurn") != "default"
            or params.get("effort") not in {"low", "medium", "high", "xhigh"}
        ):
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": -32000,
                        "message": "structured turn contract was not explicit",
                    },
                }
            )
            continue
        try:
            delay = float(os.environ.get("AGENT_STUDIO_TEST_DELAY_SECONDS", "0"))
            if 0 < delay <= 2:
                time.sleep(delay)
            context_failure = (
                os.environ.get("AGENT_STUDIO_TEST_CONTEXT_RECOVERY") == "1"
                and payload.get("role") == "implementer"
                and payload.get("context", {}).get("milestone_id") == "SIM.01"
                and (
                    os.environ.get("AGENT_STUDIO_TEST_CONTEXT_ALWAYS") == "1"
                    or not thread.get("context_failed")
                )
            )
            if context_failure:
                task = payload["context"]["task"]
                path = Path(task["workspace"]) / task["expected_deliverables"][0]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("partial implementation\n")
                thread["context_failed"] = True
                output = None
            else:
                output = result_for(params)
        except Exception as exc:
            try:
                payload = json.loads(params["input"][0]["text"].split("\n\n", 1)[1])
                detail = (
                    repr(exc)
                    + "; role="
                    + payload.get("role", "?")
                    + "; context_keys="
                    + ",".join(payload.get("context", {}).keys())
                )
            except Exception:
                detail = repr(exc)
            send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": detail}})
            continue
        turn_id = "runtime-turn-" + str(len(thread["turns"]) + 1)
        terminal = (
            {
                "id": turn_id,
                "status": "failed",
                "itemsView": "full",
                "error": {"codexErrorInfo": "contextWindowExceeded"},
                "items": [],
            }
            if context_failure
            else {
                "id": turn_id,
                "status": "completed",
                "itemsView": "full",
                "items": [
                    {
                        "id": turn_id + "-final",
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": json.dumps(output, separators=(",", ":")),
                    }
                ],
            }
        )
        thread["turns"].append(terminal)
        persist_threads()
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"turn": {"id": turn_id, "status": "inProgress"}},
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": params["threadId"],
                    "turnId": turn_id,
                    "tokenUsage": {
                        "last": {
                            "inputTokens": 12,
                            "outputTokens": 4,
                            "cachedInputTokens": 0,
                            "reasoningOutputTokens": 2,
                            "totalTokens": 16,
                        },
                        "total": {
                            "inputTokens": 12,
                            "outputTokens": 4,
                            "cachedInputTokens": 0,
                            "reasoningOutputTokens": 2,
                            "totalTokens": 16,
                        },
                    },
                },
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "method": "turn/started",
                "params": {
                    "threadId": params["threadId"],
                    "turn": {"id": turn_id, "status": "inProgress"},
                },
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "method": "turn/completed",
                "params": {"threadId": params["threadId"], "turn": terminal},
            }
        )
    else:
        send({"jsonrpc": "2.0", "id": request_id, "result": {}})
