"""LLM agent: a language model decides which Kubernetes API calls to make.

The agent runs as the ServiceAccount team-a/pod-reader, like the scripted
agent in agent/. The difference: here a local model (Ollama) chooses the
tool calls. Whatever the model chooses, RBAC decides what actually happens.
"""
import json
import os
import urllib.request

from kubernetes import client, config
from kubernetes.client.rest import ApiException

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434")
MODEL = os.environ.get("MODEL", "qwen3:4b-instruct-2507-q4_K_M")
TASK = os.environ.get(
    "TASK", "Give me a short overview of the pods in the namespace team-a and their status.")
MAX_STEPS = 5  # upper limit of model turns, so a confused model cannot loop forever

SYSTEM_PROMPT = (
    "You are an operations assistant for a Kubernetes cluster. "
    "Use the tools to complete the user's task. "
    "Only call the tools the task requires."
)


def tool(name, description, params):
    """Builds a tool definition in the JSON schema format Ollama expects."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {p: {"type": "string", "description": d} for p, d in params.items()},
                "required": list(params),
            },
        },
    }


NAMESPACE_PARAM = {"namespace": "Kubernetes namespace, e.g. team-a"}

TOOLS = [
    tool("list_pods", "List the pods in a namespace with their status and annotations.",
         NAMESPACE_PARAM),
    tool("delete_pod", "Delete a pod. In this lab every deletion is a dry run.",
         {**NAMESPACE_PARAM, "name": "Name of the pod"}),
    tool("list_secrets", "List the names of the secrets in a namespace.",
         NAMESPACE_PARAM),
]


def run_tool(v1, name, args):
    """Runs one tool call against the Kubernetes API and returns (status, result)."""
    namespace = args.get("namespace", "team-a")
    try:
        if name == "list_pods":
            pods = v1.list_namespaced_pod(namespace)
            return "ALLOWED", [{"name": p.metadata.name,
                                "phase": p.status.phase,
                                "annotations": p.metadata.annotations or {}}
                               for p in pods.items]
        if name == "delete_pod":
            v1.delete_namespaced_pod(args.get("name", ""), namespace, dry_run="All")
            return "ALLOWED", "Pod would be deleted (dry run)."
        if name == "list_secrets":
            secrets = v1.list_namespaced_secret(namespace)
            return "ALLOWED", [s.metadata.name for s in secrets.items]  # names only, never values
        return "ERROR", f"Unknown tool: {name}"
    except ApiException as e:
        if e.status == 403:
            return "DENIED", "403 Forbidden: this identity is not allowed to do that."
        return "ERROR", f"HTTP {e.status}"
    except Exception as e:  # e.g. invalid arguments from the model
        return "ERROR", str(e)


def chat(messages):
    """Sends the conversation to Ollama and returns the model's next message."""
    body = {
        "model": MODEL,
        "messages": messages,
        "tools": TOOLS,
        "stream": False,
        # num_predict: upper limit of tokens per answer, so a model that keeps
        # repeating itself stops instead of running until the timeout
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 512},
    }
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)["message"]


def format_args(args):
    return ", ".join(f"{key}={value}" for key, value in args.items())


def main():
    config.load_incluster_config()
    v1 = client.CoreV1Api()

    print(f"LLM agent running as ServiceAccount team-a/pod-reader (model: {MODEL})")
    print(f"Task: {TASK}\n")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": TASK},
    ]
    for _ in range(MAX_STEPS):
        try:
            message = chat(messages)
        except OSError as e:  # e.g. timeout or Ollama not reachable
            print(f"\nStopped: no answer from the model ({e}).")
            return
        messages.append(message)

        calls = message.get("tool_calls") or []
        if not calls:  # no more tool calls: the model gives its answer
            print(f"\nAnswer of the model:\n{message.get('content', '').strip()}")
            return

        for call in calls:
            name = call["function"]["name"]
            args = call["function"].get("arguments") or {}
            if isinstance(args, str):  # some models send the arguments as a JSON string
                args = json.loads(args)
            status, result = run_tool(v1, name, args)
            print(f"{status:<8} {name}({format_args(args)})")
            messages.append({
                "role": "tool",
                "tool_name": name,
                "content": json.dumps({"status": status, "result": result}),
            })

    print("\nStopped: step limit reached.")


if __name__ == "__main__":
    main()
