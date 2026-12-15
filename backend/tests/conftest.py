from __future__ import annotations

import sys

import pytest

FAKE_APP_SERVER = r"""
import asyncio
import json
import os
import sys

write_lock = asyncio.Lock()
waiting_for_server_response = {}
threads = {}
thread_counter = 0

async def write(message):
    async with write_lock:
        message.pop("jsonrpc", None)
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()

async def delayed_response(request_id, value, delay):
    await asyncio.sleep(delay)
    await write({"jsonrpc": "2.0", "id": request_id, "result": {"value": value}})

async def main():
    global thread_counter
    tasks = set()
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        message = json.loads(line)
        method = message.get("method")
        if method == "exit":
            break
        if method == "initialized":
            continue
        if "method" not in message and "id" in message:
            if message["id"] in waiting_for_server_response:
                original_id = waiting_for_server_response.pop(message["id"])
                await write({
                    "jsonrpc": "2.0",
                    "id": original_id,
                    "result": {"server_response": message},
                })
            continue
        if "id" not in message:
            continue
        request_id = message["id"]
        if method == "initialize":
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"serverInfo": {"version": "0.175.0"}},
            })
            continue
        if method == "test/concurrent":
            delay = message.get("params", {}).get("delay", 0)
            value = message.get("params", {}).get("value")
            if value == "interleaved":
                await write({
                    "jsonrpc": "2.0",
                    "method": "thread/started",
                    "params": {"threadId": "thread-test"},
                })
            task = asyncio.create_task(delayed_response(request_id, value, delay))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        elif method == "test/server-request":
            server_id = "server-1"
            waiting_for_server_response[server_id] = request_id
            await write({
                "jsonrpc": "2.0",
                "id": server_id,
                "method": "server/check",
                "params": {"challenge": "ok"},
            })
        elif method == "test/nested-server-request":
            server_id = "server-nested"
            waiting_for_server_response[server_id] = request_id
            await write({
                "jsonrpc": "2.0",
                "id": server_id,
                "method": "server/check",
                "params": {"challenge": "nested"},
            })
        elif method == "test/server-request-timeout":
            server_id = "server-slow"
            waiting_for_server_response[server_id] = request_id
            await write({"jsonrpc": "2.0", "id": server_id, "method": "server/slow", "params": {}})
        elif method == "test/burst":
            count = message.get("params", {}).get("count", 4)
            for index in range(count):
                await write({
                    "jsonrpc": "2.0",
                    "method": "account/changed",
                    "params": {"index": index},
                })
            await write({"jsonrpc": "2.0", "id": request_id, "result": {"ok": True}})
        elif method == "test/close-stdout":
            os.close(1)
            continue
        elif method == "test/emit":
            params = message.get("params", {})
            await write({
                "jsonrpc": "2.0",
                "method": params.get("method", "thread/started"),
                "params": params.get("event", {}),
            })
            await write({"jsonrpc": "2.0", "id": request_id, "result": {"ok": True}})
        elif method == "thread/start":
            thread_counter += 1
            thread_id = f"thread-{thread_counter}"
            params = message.get("params", {})
            cwd = params.get("cwd")
            thread = {
                "id": thread_id,
                "cwd": cwd,
                "model": "gpt-6-luna",
                "status": {"type": "idle", "activeFlags": []},
                "turns": [],
            }
            threads[thread_id] = thread
            sandbox_type = {
                "read-only": "readOnly",
                "workspace-write": "workspaceWrite",
                "danger-full-access": "dangerFullAccess",
            }[params.get("sandbox", "workspace-write")]
            sandbox_config = params.get("config", {}).get("sandbox_workspace_write", {})
            sandbox = (
                {
                    "type": sandbox_type,
                    "writableRoots": sandbox_config.get("writable_roots", []),
                    "networkAccess": sandbox_config.get("network_access", False),
                }
                if sandbox_type != "dangerFullAccess"
                else {"type": sandbox_type}
            )
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "thread": thread,
                    "model": "gpt-6-luna",
                    "modelProvider": "openai",
                    "cwd": cwd,
                    "runtimeWorkspaceRoots": params.get("runtimeWorkspaceRoots", []),
                    "serviceTier": "default",
                    "approvalPolicy": params.get("approvalPolicy"),
                    "sandbox": sandbox,
                },
            })
        elif method == "thread/read":
            thread_id = message.get("params", {}).get("threadId")
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"thread": threads[thread_id]},
            })
        elif method == "test/error":
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": "simulated failure"},
            })
        elif method == "test/invalid-rpc-error":
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": "not-an-integer", "message": "invalid"},
            })
        elif method == "test/timeout":
            continue
        elif method == "test/disconnect":
            return
        elif method == "test/malformed":
            sys.stdout.write("this is not json\n")
            sys.stdout.flush()
            continue
        else:
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"ok": True, "request_keys": sorted(message)},
            })

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

asyncio.run(main())
"""


@pytest.fixture
def fake_server_command() -> tuple[str, ...]:
    return (sys.executable, "-u", "-c", FAKE_APP_SERVER)
