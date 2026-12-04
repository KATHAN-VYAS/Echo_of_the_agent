"""Capture a real Codex invocation, its reported usage and optional live tool evidence."""

import json
import subprocess
import time

from evaluate import now, save_json


def completed_tool(event):
    item = event.get("item", {})
    if event.get("type") != "item.completed" or not isinstance(item, dict):
        return None
    kind = item.get("type")
    if kind not in ("command_execution", "mcp_tool_call", "file_change", "web_search", "dynamic_tool_call"):
        return None
    return {"tool": item.get("tool") or kind, "item_id": item.get("id"),
            "exit_code": item.get("exit_code"), "status": item.get("status")}


def usage_from_events(events):
    """Codex exec turn.completed counters are per turn. Cached input is a subset of input."""
    turns = [event.get("usage") for event in events if event.get("type") == "turn.completed"]
    failed = any(event.get("type") == "turn.failed" for event in events)
    usage = {}
    for field in ("input_tokens", "output_tokens", "cached_input_tokens"):
        values = [u.get(field) if isinstance(u, dict) else None for u in turns]
        available = values and all(type(v) is int and v >= 0 for v in values)
        usage[field] = sum(values) if available and not failed else None
    usage["tool_calls"] = sum(completed_tool(e) is not None for e in events) if turns and not failed else None
    return usage


def invoke(run_id, workspace, output, prompt, model, monitor=False):
    output.mkdir(parents=True, exist_ok=False)
    (output / "prompt.txt").write_text(prompt, encoding="utf-8")
    command = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
               "--ignore-user-config", "--sandbox", "read-only", "--model", model,
               "-c", 'model_reasoning_effort="low"', "-"]
    events = []
    metrics = {"run_id": run_id, "started_at": now(), "resource_method": "unavailable",
               "cpu_seconds": None, "peak_rss_bytes": None, "exit_code": None, "status": "failed"}
    start = time.perf_counter()
    with (output / "events.jsonl").open("wb") as transcript, (output / "stderr.log").open("wb") as err:
        trace = (output / "tool-events.jsonl").open("w", encoding="utf-8") if monitor else None
        try:
            with (output / "prompt.txt").open("rb") as stdin, subprocess.Popen(
                command, cwd=workspace, stdin=stdin, stdout=subprocess.PIPE, stderr=err,
            ) as child:
                for line_number, raw in enumerate(child.stdout, 1):
                    transcript.write(raw)
                    try:
                        e = json.loads(raw)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(e, dict):
                        continue
                    events.append(e)
                    tool = completed_tool(e)
                    item = e.get("item", {})
                    message = e.get("type") == "item.completed" and item.get("type") == "agent_message"
                    if trace is not None and (tool or message):
                        record = {"id": f"codex-line-{line_number}",
                                  "event_type": "agent_tool_call" if tool else "agent_response",
                                  "source": "codex_exec_jsonl", "run_id": run_id,
                                  "payload": {"payload": {"raw": tool or {"model": model, "item_id": item.get("id")}}}}
                        trace.write(json.dumps(record) + "\n")
                        trace.flush()
                metrics["exit_code"] = child.wait()
        except OSError as exc:
            metrics["error"] = str(exc)
        finally:
            if trace is not None:
                trace.close()
    metrics.update(ended_at=now(), wall_seconds=time.perf_counter() - start)
    messages = [e["item"]["text"] for e in events if e.get("type") == "item.completed"
                and e.get("item", {}).get("type") == "agent_message" and isinstance(e["item"].get("text"), str)]
    completed = any(e.get("type") == "turn.completed" for e in events)
    if metrics["exit_code"] == 0 and completed and messages and not any(e.get("type") == "turn.failed" for e in events):
        metrics["status"] = "success"
    if messages:
        (output / "response.txt").write_text(messages[-1], encoding="utf-8")
    save_json(output / "metrics.json", metrics)
    usage = usage_from_events(events)
    save_json(output / "usage.json", usage)
    return metrics, usage
