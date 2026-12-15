from __future__ import annotations

import sys

import pytest

FAKE_APP_SERVER = r'''
import asyncio
import json
import sys

write_lock = asyncio.Lock()
waiting_for_server_response = {}

async def write(message):
    async with write_lock:
        message.pop("jsonrpc", None)
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()

async def delayed_response(request_id, value, delay):
    await asyncio.sleep(delay)
    await write({"jsonrpc": "2.0", "id": request_id, "result": {"value": value}})

async def main():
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
        elif method == "test/emit":
            params = message.get("params", {})
            await write({
                "jsonrpc": "2.0",
                "method": params.get("method", "thread/started"),
                "params": params.get("event", {}),
            })
            await write({"jsonrpc": "2.0", "id": request_id, "result": {"ok": True}})
        elif method == "test/error":
            await write({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": "simulated failure"},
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
'''


@pytest.fixture
def fake_server_command() -> tuple[str, ...]:
    return (sys.executable, "-u", "-c", FAKE_APP_SERVER)
