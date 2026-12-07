"""Regression-gate test double for the fused switchboard.

Ships with the code under src/tests/fake-fused and is used ONLY by the
gate's pytest subprocess (ONE_FUSED_DIR points here while the gate runs).
It never touches a model, a relay, or a budget file: call_model returns a
fixed OK-TEST stub. It is NEVER used on any production path -- the real
service always loads /root/one-os/fused/."""
import json, os
MODELS = {
    "eyes": "google/gemini-3-flash-preview",
    "reviewer": "anthropic/claude-sonnet-5",
    "tester": "openai/gpt-5-mini",
    "commander-tech": "anthropic/claude-opus-5-5",
    "commander-strategy": "google/gemini-4-argon",
    "maker": "openai/gpt-6.2-sol",
    "room-reviewer": "deepseek/deepseek-v4-pro",
    "room-tester": "qwen/qwen4-max",
    "final": "xai/grok-4.7",
    "backup": "openai/gpt-5",
}
ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dummy.env")
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.jsonl")
class BudgetExceeded(Exception):
    pass
def load_env(path):
    env = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env
class _Enforce:
    @staticmethod
    def ensure_budget_file():
        return None
r4enforce = _Enforce()
def call_model(base_url, key, model, messages, max_tokens=1024, role="maker"):
    return ("OK-TEST", {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}, {"http_status": 200, "finish_reason": "stop"})
def log_call(model, role, usage, verdict=None, meta=None, error=None, project_id=None):
    meta = meta or {}
    entry = {"model": model, "role": role,
             "prompt_tokens": (usage or {}).get("prompt_tokens"),
             "completion_tokens": (usage or {}).get("completion_tokens"),
             "verdict": verdict, "project_id": project_id, "http_status": meta.get("http_status"),
             "finish_reason": meta.get("finish_reason")}
    if error is not None:
        entry["error"] = error
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
