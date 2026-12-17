"""Test double for kubectl, used only by test_k8s.py. It is never used against a real cluster.

It models just enough of a cluster for the Nexus Kubernetes workload: namespaces, one
deployment and service per namespace, and pod states derived from the deployment spec:
  image other than nginx:1.27   -> ErrImagePull / ImagePullBackOff (alternating, as in real clusters)
  command containing "exit 1"   -> CrashLoopBackOff, last state Error
  memory limit below 64 MiB     -> CrashLoopBackOff, last state OOMKilled (exit 137)
  replicas 0                    -> no pods
State lives in the JSON file named by FAKE_KUBE_STATE; every call is appended to FAKE_KUBE_LOG.
"""
import fcntl
import json
import os
import sys

GOOD_IMAGE = "nginx:1.27"


def health(spec):
    if spec["replicas"] == 0:
        return "zero"
    if spec["image"] != GOOD_IMAGE:
        return "image"
    if "exit 1" in " ".join(spec["command"]):
        return "crash"
    if spec["memory"] < 64:
        return "oom"
    return "healthy"


def pod_status(spec, tick):
    kind = health(spec)
    if kind == "healthy":
        return {"state": {"running": {}}, "lastState": {}, "ready": True}
    if kind == "image":
        reason = "ErrImagePull" if tick % 2 else "ImagePullBackOff"
        return {"state": {"waiting": {"reason": reason}}, "lastState": {}, "ready": False}
    last = {"reason": "OOMKilled", "exitCode": 137} if kind == "oom" else {"reason": "Error", "exitCode": 1}
    return {"state": {"waiting": {"reason": "CrashLoopBackOff"}}, "lastState": {"terminated": last}, "ready": False}


def main(argv):
    with open(os.environ["FAKE_KUBE_LOG"], "a") as log:
        log.write(json.dumps(argv) + "\n")
    if (len(argv) < 4 or argv[0] != "--kubeconfig" or not argv[1].endswith("/autoops-kind.yaml")
            or argv[2:4] != ["--context", "kind-autoops"]):
        print("fake kubectl: call is not pinned to the kind-autoops kubeconfig and context", file=sys.stderr)
        return 2
    args = argv[4:]
    with open(os.environ["FAKE_KUBE_STATE"], "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        text = handle.read()
        state = json.loads(text) if text else {"namespaces": {}, "tick": 0}
        state["tick"] += 1
        code = command(state, args)
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(state))
    return code


def command(state, args):
    spaces = state["namespaces"]
    if args[:2] == ["config", "view"]:
        context = os.environ.get("FAKE_KUBE_CONTEXT", "kind-autoops")
        server = os.environ.get("FAKE_KUBE_SERVER", "https://127.0.0.1:6443")
        print(json.dumps({"contexts": [{"name": context}], "clusters": [{"name": context, "cluster": {"server": server}}]}))
        return 0
    if args[:3] == ["apply", "-f", "-"]:
        for item in json.load(sys.stdin)["items"]:
            meta = item["metadata"]
            if item["kind"] == "Namespace":
                spaces.setdefault(meta["name"], {"deployment": None})
                continue
            space = spaces.get(meta["namespace"])
            if space is None:
                print(f'namespaces "{meta["namespace"]}" not found', file=sys.stderr)
                return 1
            if item["kind"] == "Deployment":
                container = item["spec"]["template"]["spec"]["containers"][0]
                space["deployment"] = {"replicas": item["spec"]["replicas"], "image": container["image"],
                                       "command": container["command"],
                                       "memory": int(container["resources"]["limits"]["memory"][:-2])}
        return 0
    if args[:2] == ["get", "namespaces"]:
        # Only Nexus creates namespaces in this fake, so every one carries the managed-by label.
        print(json.dumps({"items": [{"metadata": {"name": name, "labels": {"app.kubernetes.io/managed-by": "autoops-nexus"}}}
                                    for name in sorted(spaces)]}))
        return 0
    if args[:2] == ["delete", "namespace"]:
        spaces.pop(args[2], None)
        return 0
    namespace = args[args.index("-n") + 1] if "-n" in args else None
    if args[:2] == ["get", "--raw"]:
        namespace = args[2].split("/")[4]
        spec = (spaces.get(namespace) or {}).get("deployment")
        if spec and health(spec) == "healthy":
            print("<html><head><title>Welcome to nginx!</title></head></html>")
            return 0
        print("Error from server (ServiceUnavailable): no endpoints available", file=sys.stderr)
        return 1
    spec = (spaces.get(namespace) or {}).get("deployment")
    if args[:3] == ["get", "deployment", "orders"]:
        if not spec:
            print('deployments.apps "orders" not found', file=sys.stderr)
            return 1
        ready = spec["replicas"] if health(spec) == "healthy" else 0
        print(json.dumps({"spec": {"replicas": spec["replicas"], "template": {"spec": {"containers": [{
                              "image": spec["image"], "command": spec["command"],
                              "resources": {"limits": {"memory": f'{spec["memory"]}Mi'}}}]}}},
                          "status": {"replicas": spec["replicas"], "readyReplicas": ready,
                                     "updatedReplicas": spec["replicas"]}}))
        return 0
    if args[:2] == ["get", "pods"]:
        pods = [] if not spec else [{"status": {"containerStatuses": [pod_status(spec, state["tick"])]}}
                                    for _ in range(spec["replicas"])]
        print(json.dumps({"items": pods}))
        return 0
    print(f"fake kubectl: unsupported command {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
