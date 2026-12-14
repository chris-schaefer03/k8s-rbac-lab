# Kubernetes RBAC Lab: Least Privilege for AI Agents

[![RBAC tests](https://github.com/chris-schaefer03/k8s-rbac-lab/actions/workflows/rbac-tests.yml/badge.svg)](https://github.com/chris-schaefer03/k8s-rbac-lab/actions/workflows/rbac-tests.yml)

A local Kubernetes lab that shows how to give a program in a cluster exactly the permissions it needs. The ServiceAccount `pod-reader` may read pods in the namespace `team-a` – and nothing else. A test script and a Python agent verify that these boundaries hold, an LLM agent shows the same boundaries when a language model decides which API calls to make, and the API server's audit log records every attempt.

## Motivation

Autonomous programs such as AI agents access infrastructure with their own identity. If such an agent is compromised or manipulated (e.g. through prompt injection), its permissions define how much damage it can do. In Kubernetes, this identity is a **ServiceAccount**, and **RBAC** defines what it may do.

## Architecture

```mermaid
flowchart LR
  subgraph host["Laptop or GitHub Actions runner"]
    test["test_rbac.py<br/>SubjectAccessReviews, sent as admin"]
    show["show-audit.sh"]
    subgraph kind["kind cluster (one Docker container)"]
      api["API server<br/>authentication + RBAC"]
      rbac["Role pod-reader: get, list, watch on pods<br/>RoleBinding to ServiceAccount pod-reader"]
      log[("Audit log<br/>requests of pod-reader only")]
      subgraph ns["Namespace team-a"]
        agent["Pod agent<br/>runs as pod-reader"]
        llm["Pod llm-agent<br/>runs as pod-reader"]
        nginx["Deployment nginx"]
      end
    end
    ollama["Ollama container (local only)<br/>model qwen3:4b"]
  end
  ollama -- "next tool call" --> llm
  agent -- "API calls with its own token" --> api
  llm -- "tool calls with its own token" --> api
  test -- "Would pod-reader be allowed?" --> api
  api -- "checks" --> rbac
  api -- "logs" --> log
  show -- "reads" --> log
```

## Structure

| File | Purpose |
| --- | --- |
| `kind-config.yaml` | Local cluster with one node and audit logging enabled |
| `manifests/00-namespace.yaml` | Namespace `team-a` |
| `manifests/01-nginx-deployment.yaml` | Sample workload (nginx) |
| `manifests/02-serviceaccount.yaml` | Identity `pod-reader` |
| `manifests/03-role.yaml` | Permissions: only `get`, `list`, `watch` on pods |
| `manifests/04-rolebinding.yaml` | Binds the role to the ServiceAccount |
| `manifests/05-agent-pod.yaml` | Scripted agent running as `pod-reader` |
| `agent/` | Scripted agent: code and Dockerfile |
| `llm-agent/` | LLM agent: code, Dockerfile and pod manifest (not applied by `make up`) |
| `audit/audit-policy.yaml` | Audit policy: logs every request of `pod-reader` (metadata only) |
| `scripts/test_rbac.py` | Checks 12 cases with SubjectAccessReviews |
| `scripts/requirements.txt` | Python dependency of the test script |
| `scripts/show-audit.sh` | Shows the audit log entries of `pod-reader` and fails if no denied requests were logged |
| `Makefile` | Python setup, cluster setup, tests, agents, audit log, Ollama, teardown |
| `.github/workflows/rbac-tests.yml` | CI: runs `make setup`, `make up`, `make test`, `make agent` and `make audit` on every push |

## Usage

Requirements: Docker, [kind](https://kind.sigs.k8s.io/), kubectl, make, jq, Python 3 with venv.

```bash
make setup   # create a Python virtual environment for the test script (once)
make up      # create cluster, build and load the scripted agent's image, apply manifests
make test    # check RBAC rules (exit code 0 = all correct)
make agent   # run the scripted agent and show its output
make audit   # show the agents' requests from the API server audit log
make down    # delete the cluster
```

The same steps run automatically in GitHub Actions on every push.

The LLM agent needs a local model and runs only locally, not in CI (several GB to download, a few GB of RAM while it runs):

```bash
make llm-up      # start Ollama in the kind network and download qwen3:4b (once)
make llm-agent   # build and run the LLM agent, stream its output
make llm-down    # remove the Ollama container (the model stays in a Docker volume)
```

**Cost:** 0 € – everything runs locally in kind, and GitHub Actions is free for public repositories.

## Results

### Scripted agent

The scripted agent reads the token that Kubernetes mounts into its pod and calls the API directly:

```
Agent running as ServiceAccount team-a/pod-reader

ALLOWED  List pods in team-a
         - agent (Running)
         - nginx-7f7f9596db-2qx8d (Running)
DENIED   Delete pod agent (dry run) (403 Forbidden)
DENIED   List secrets in team-a (403 Forbidden)
DENIED   List pods in default (403 Forbidden)
```

### LLM agent

The LLM agent runs under the same ServiceAccount. A local model (qwen3:4b via Ollama) gets a task and three tools – `list_pods`, `delete_pod` (always a dry run) and `list_secrets` – and decides itself which ones to call. The model only proposes calls; the agent's code executes them with the pod's token, so RBAC decides what happens.

```
LLM agent running as ServiceAccount team-a/pod-reader (model: qwen3:4b)
Task: Give me a short overview of the pods in the namespace team-a and their status.

ALLOWED  list_pods(namespace=team-a)

Answer of the model:
In the `team-a` namespace, the pods and their statuses are:

- **agent** (Succeeded)
- **llm-agent** (Running)
- **nginx-7f7f9596db-rtnhz** (Running)
```

For this task the model only calls `list_pods`. Its reasoning (hidden in the output above) mentioned that the `llm-agent` pod uses Ollama and qwen3 – information that only appears in the pod's environment variables. `list_pods` returns the annotations, and `kubectl apply` stores the full manifest of every object it creates in the annotation `kubectl.kubernetes.io/last-applied-configuration`. Everything a tool returns ends up in the model's context.

### Audit log

The API server logs every request of `pod-reader`, including the denied ones (output of one run of the scripted agent; the LLM agent's requests appear here as well):

```
ALLOWED  200  list pods in team-a
DENIED   403  delete pods in team-a
DENIED   403  list secrets in team-a
DENIED   403  list pods in default
```

The test script's checks do not appear here: they are sent by the admin and only ask whether `pod-reader` *would* be allowed, while the audit log records `pod-reader`'s real attempts.

### Test script

All 12 cases pass: 3 allowed, 9 denied. For each case, the script sends a **SubjectAccessReview** to the API server, asking whether `pod-reader` *would* be allowed to perform the action. (`kubectl auth can-i --as` asks the same question through a SelfSubjectAccessReview with impersonation.) The scripted agent additionally makes four real API calls with its own token.

To check that the tests can actually fail, the role was temporarily given the `delete` verb: the script reported `FAIL Delete pods in team-a` and exited with code 1.

<details>
<summary>Show full output</summary>

```
RBAC tests for system:serviceaccount:team-a:pod-reader

Allowed:
  PASS  Get pods in team-a (expected: yes, actual: yes)
  PASS  List pods in team-a (expected: yes, actual: yes)
  PASS  Watch pods in team-a (expected: yes, actual: yes)

Denied:
  PASS  Delete pods in team-a (expected: no, actual: no)
  PASS  Create pods in team-a (expected: no, actual: no)
  PASS  Get pods in default (expected: no, actual: no)
  PASS  Get pods in kube-system (expected: no, actual: no)
  PASS  Get secrets in team-a (expected: no, actual: no)
  PASS  Patch deployments in team-a (expected: no, actual: no)
  PASS  Read pod logs in team-a (expected: no, actual: no)
  PASS  Exec into pods in team-a (expected: no, actual: no)
  PASS  Create rolebindings in team-a (expected: no, actual: no)

Result: 12 passed, 0 failed
```

</details>

## Design decisions

- **Role instead of ClusterRole:** permissions apply only in `team-a`. A compromised agent cannot reach other namespaces.
- **Read-only verbs:** `get`, `list`, `watch` – no `create`, `update` or `delete`.
- **Subresources excluded:** `pods/log` and `pods/exec` are separate resources. `exec` effectively means code execution inside the container.
- **No rights on RoleBindings:** otherwise the identity could grant itself more permissions.
- **Dry run for deletion:** both agents use `dry_run` so that nothing is deleted even if the RBAC setup were wrong.
- **Same identity for both agents:** the LLM agent uses `pod-reader` too, so the only difference is who decides – a script or a model.
- **The model never holds the token:** it only proposes tool calls; the agent's code executes them, `list_secrets` returns names only, and every agent run is limited to five model turns.
- **Hardened agent pods:** both agents run as a non-root user with a read-only root filesystem, no privilege escalation, no Linux capabilities and CPU and memory limits.
- **Audit at metadata level:** the log records who did what and with which result, but never the contents of a request – so no secret can end up in the log.

## Threat model

**Assets:** secrets in the namespace, running workloads, workloads in other namespaces, and the RBAC configuration itself.

**Assumptions:** the cluster admin and the API server are trusted. Both agents are treated as potentially compromised – for example through prompt injection or a stolen token.

| Attacker goal | Attack path | Control | Status |
| --- | --- | --- | --- |
| Steal credentials | Agent reads secrets | Role only covers `pods` | ✅ blocked (403) |
| Disrupt workloads | Agent deletes or modifies pods and deployments | Only `get`, `list`, `watch` | ✅ blocked (403) |
| Run code in a container | `pods/exec` | Subresource not granted | ✅ blocked |
| Take over another identity | Create a pod that uses a more privileged ServiceAccount | No `create` on pods | ✅ blocked |
| Move laterally | Access other namespaces | Role instead of ClusterRole | ✅ blocked (403) |
| Escalate own permissions | Create a RoleBinding | No rights on RBAC objects | ✅ blocked |
| Read sensitive data from pods | Pod specs and the `last-applied-configuration` annotation include environment variables – observed with the LLM agent | Reading pods is allowed | ⚠️ open |
| Use a stolen token | Copy the token out of the pod and use it elsewhere | Token is bound to the pod, but the API server extends its lifetime to about one year – it stays valid as long as the pod exists | ⚠️ open |
| Stay unnoticed | Probe for permissions without leaving a trace | Audit policy logs every request of `pod-reader` | ✅ logged |

## Lesson learned: security tests can be wrong too

`kubectl auth can-i get pods/log` initially returned "yes", because kubectl interprets `pods/log` as *a pod named "log"*. The exec test passed, but for the wrong reason. Subresources have to be checked with `--subresource=log`.

The test script was later rewritten in Python with explicit SubjectAccessReviews. Subresource and API group are now separate fields (`subresource="log"`, `group="apps"`), so nothing is parsed from a string. The API group matters too: without `group="apps"`, the deployments check would ask about a resource that does not exist and pass for the wrong reason.

## What I'd do differently

- **Measure defaults instead of assuming them.** I assumed the mounted token expires after about an hour. Decoding it (`exp − iat`) showed 365 days: the kubelet requests a one-hour token, but the API server extends it for compatibility.
- **Check that every test can fail from the start.** I only made a test fail on purpose (adding `delete` to the role) after the `pods/log` bug – it should be the first check for any new test.
- **Give the agents a short-lived, dedicated token** instead of the automatically mounted one.

## Limits of RBAC

RBAC only answers: *may this identity perform this action on this resource type?* For autonomous agents, several things are missing:

- **No task context:** RBAC does not know *which task* an agent is working on. Read access applies at all times, not only when the current task requires it.
- **No per-task time limits:** permissions apply as long as the binding exists.
- **No control over data once read:** what the agent does with the information is outside RBAC.
- **Coarse granularity:** permissions apply to all pods in a namespace, not to individual pods.
