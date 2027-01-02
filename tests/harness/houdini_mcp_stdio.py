# SPDX-License-Identifier: Apache-2.0
"""Bounded JSON-RPC stdio transport for the dedicated Houdini MCP server.

Starting this transport does not launch Houdini. The artist gate attaches an
already leased, identified GUI session; it never calls proof_session_launch.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from runtime_command import _terminate_owned_tree


class McpCallError(RuntimeError):
    def __init__(self, message: str, payload: dict):
        super().__init__(message)
        self.payload = payload


class HoudiniMcpStdio:
    def __init__(self, configuration: Path, output_dir: Path, timeout: float = 60):
        config = json.loads(configuration.read_text(encoding="utf-8"))
        command = config["command"]
        if not isinstance(command, list) or not command or not all(isinstance(v, str) for v in command):
            raise ValueError("MCP command must be an argument array, never shell text")
        environment = dict(os.environ)
        environment.update(config.get("env", {}))
        if environment.get("HOUDINIXCODEX_MOCK", "0").lower() in {"1", "true", "yes"}:
            raise ValueError("Artist acceptance cannot use a mock MCP bridge")
        output_dir.mkdir(parents=True, exist_ok=True)
        self.log = (output_dir / "mcp_stderr.log").open("wb")
        self.transcript = (output_dir / "mcp_transcript.jsonl").open("w", encoding="utf-8")
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.log, env=environment, text=True,
                                        encoding="utf-8", close_fds=True,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                        start_new_session=os.name != "nt")
        self.timeout = timeout
        self.sequence = 0
        self.responses: queue.Queue = queue.Queue()
        self.cleanup = {"attempted": False, "errors": []}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.responses.put(json.loads(line))
        except Exception as error:
            self.responses.put(error)
        finally:
            self.responses.put(EOFError("Dedicated MCP server closed stdout"))

    def request(self, method: str, params: dict | None = None) -> dict:
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}}
        self.transcript.write(json.dumps({"time": time.time(), "request": request}) + "\n")
        self.transcript.flush()
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                response = self.responses.get(timeout=max(.001, deadline - time.monotonic()))
            except queue.Empty as error:
                raise TimeoutError(f"Dedicated Houdini MCP timed out: {method}") from error
            if isinstance(response, Exception):
                raise response
            self.transcript.write(json.dumps({"time": time.time(), "response": response}) + "\n")
            self.transcript.flush()
            if "id" not in response:
                continue  # Protocol notifications cannot satisfy a request.
            if response["id"] != request["id"]:
                raise RuntimeError("MCP response ID does not match its request")
            if "error" in response:
                raise McpCallError(str(response["error"]), response)
            return response["result"]

    def call(self, name: str, arguments: dict | None = None) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        texts = [item["text"] for item in result.get("content", []) if item.get("type") == "text"]
        if len(texts) != 1:
            raise McpCallError("Expected one structured Houdini MCP result", result)
        payload = json.loads(texts[0])
        if result.get("isError") or payload.get("ok") is not True:
            raise McpCallError(f"Houdini MCP {name}: {payload.get('error')}", payload)
        return payload["result"]

    def close(self):
        try:
            if self.process.stdin:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.cleanup = _terminate_owned_tree(self.process, self.log, 5)
        finally:
            self.log.close()
            self.transcript.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
