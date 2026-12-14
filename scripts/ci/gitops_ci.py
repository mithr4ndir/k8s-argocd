#!/usr/bin/env python3
"""Render every ArgoCD application in this repo, the way ArgoCD does, and check it.

Subcommands:
  render <repo> <out>     find all applications and render them to <out>/manifests
  schemas <out>           turn the CRDs found in the render into kubeconform schemas
  rules <out>             extract Prometheus and Loki rule files from the render
  jobs <out> <allowed>    fail when a Prometheus rule selects a job nothing scrapes
  gate <base> <head>      print the object diff, fail on removed storage or IP pools

Applications are discovered, never listed here: start from the ApplicationSets in
bootstrap/, then follow every Application that a rendered application contains.
Anything this script does not understand is an error, not a skip, so a new kind of
source cannot go unchecked without someone noticing.
"""
import argparse
import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

KUBE_VERSION = os.environ.get("KUBE_VERSION", "1.33.11")
KUSTOMIZATION_FILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")
# ArgoCD passes the cluster's real API list to helm. Charts here only test for these.
API_VERSIONS = (
    "monitoring.coreos.com/v1",
    "monitoring.coreos.com/v1/PodMonitor",
    "monitoring.coreos.com/v1/PrometheusRule",
    "monitoring.coreos.com/v1/ServiceMonitor",
)
SUPPORTED_SOURCE_KEYS = {"repoURL", "targetRevision", "path", "helm"}
SUPPORTED_HELM_KEYS = {"valueFiles", "releaseName"}

# Losing or renaming one of these strands data or drops service addresses.
PROTECTED_KINDS = {
    "PersistentVolume",
    "PersistentVolumeClaim",
    "StorageClass",
    "IPAddressPool",
    "L2Advertisement",
}
CLUSTER_SCOPED = {"PersistentVolume", "StorageClass"}
# The API server rejects changes to these, so an edit fails the sync.
STORAGECLASS_IMMUTABLE = ("provisioner", "parameters", "reclaimPolicy", "volumeBindingMode")


class CIError(Exception):
    """A problem the pull request author has to look at."""


class Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    pass


# PyYAML cannot load a bare "=", which the prometheus-operator CRDs use as an enum value.
Loader.add_constructor("tag:yaml.org,2002:value", Loader.construct_yaml_str)


def load_yaml(text):
    docs = []
    for doc in yaml.load_all(text, Loader=Loader):
        if not doc:
            continue
        docs.extend(doc["items"] if doc.get("kind") == "List" else [doc])
    return docs


def run(args, cwd=None, env=None):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise CIError(f"{' '.join(map(str, args))}\n{result.stderr.strip()}")
    return result.stdout


# ---------------------------------------------------------------- discovery


def substitute(node, values):
    if isinstance(node, dict):
        return {k: substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute(v, values) for v in node]
    if isinstance(node, str):
        for key, value in values.items():
            node = node.replace("{{" + key + "}}", value)
        if "{{" in node:
            raise CIError(f"unsupported ApplicationSet template expression: {node}")
    return node


def expand_applicationset(appset, repo):
    """Expand git directory generators, the only kind this repo uses."""
    name = appset["metadata"]["name"]
    apps = []
    for generator in appset["spec"]["generators"]:
        entries = generator.get("git", {}).get("directories")
        if set(generator) != {"git"} or not entries:
            raise CIError(f"ApplicationSet {name}: unsupported generator {sorted(generator)}")
        excluded = [e["path"] for e in entries if e.get("exclude")]
        for entry in entries:
            if entry.get("exclude"):
                continue
            for directory in sorted(p for p in repo.glob(entry["path"]) if p.is_dir()):
                path = directory.relative_to(repo).as_posix()
                if any(fnmatch.fnmatch(path, pattern) for pattern in excluded):
                    continue
                values = {"path": path, "path.basename": directory.name}
                apps.append(substitute(appset["spec"]["template"], values))
    if not apps:
        raise CIError(f"ApplicationSet {name} matches no directory")
    return apps


def application_source(app):
    name, spec = app["metadata"]["name"], app["spec"]
    source = spec.get("source")
    if not source or "sources" in spec:
        raise CIError(f"Application {name}: only a single spec.source is supported")
    unknown = set(source) - SUPPORTED_SOURCE_KEYS
    unknown |= set(source.get("helm", {})) - SUPPORTED_HELM_KEYS
    if unknown or "path" not in source:
        raise CIError(f"Application {name}: unsupported source settings {sorted(unknown)}")
    return source


# ---------------------------------------------------------------- render


def render_helm(chart, app, source, home):
    env = {
        **os.environ,
        "HELM_CACHE_HOME": f"{home}/cache",
        "HELM_CONFIG_HOME": f"{home}/config",
        "HELM_DATA_HOME": f"{home}/data",
    }
    # helm writes charts/ into the directory, so work on a copy.
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / chart.name
        shutil.copytree(chart, work)
        meta = yaml.safe_load((work / "Chart.yaml").read_text())
        if meta.get("dependencies"):
            for dep in meta["dependencies"]:
                url = dep.get("repository", "")
                if url.startswith("https://"):
                    repo_name = url.split("//", 1)[1].strip("/").replace("/", "-")
                    run(["helm", "repo", "add", "--force-update", repo_name, url], env=env)
            run(["helm", "dependency", "build"], cwd=work, env=env)
        helm = source.get("helm", {})
        args = ["helm", "template", helm.get("releaseName", app["metadata"]["name"]), "."]
        args += ["--namespace", app["spec"]["destination"]["namespace"]]
        args += ["--kube-version", KUBE_VERSION, "--include-crds"]
        for version in API_VERSIONS:
            args += ["--api-versions", version]
        for value_file in helm.get("valueFiles", []):
            args += ["--values", value_file]
        return run(args, cwd=work, env=env)


def render_app(app, repo, home):
    """Return (tool, manifests) using ArgoCD's own tool detection."""
    source = application_source(app)
    path = (repo / source["path"]).resolve()
    if not path.is_relative_to(repo) or not path.is_dir():
        raise CIError(f"Application {app['metadata']['name']}: no directory {source['path']}")
    if (path / "Chart.yaml").is_file():
        return "helm", render_helm(path, app, source, home)
    if any((path / name).is_file() for name in KUSTOMIZATION_FILES):
        return "kustomize", run(["kustomize", "build", str(path)])
    files = sorted(p for p in path.iterdir() if p.suffix in (".yaml", ".yml", ".json"))
    return "directory", "\n---\n".join(p.read_text() for p in files)


def cmd_render(args):
    repo, out = args.repo.resolve(), args.out
    manifests = out / "manifests"
    manifests.mkdir(parents=True)
    queue = []
    bootstrap = []
    for file in sorted((repo / "bootstrap").glob("*.yaml")):
        bootstrap += load_yaml(file.read_text())
    # bootstrap/ is applied by hand, so validate it as well.
    (manifests / "_bootstrap.yaml").write_text(yaml.safe_dump_all(bootstrap, sort_keys=False))
    for doc in bootstrap:
        if doc["kind"] == "ApplicationSet":
            queue += expand_applicationset(doc, repo)
        elif doc["kind"] == "Application":
            queue.append(doc)
    if not queue:
        raise CIError("no applications found from bootstrap/")
    root_url = queue[0]["spec"]["source"]["repoURL"]

    index = {}
    failures = []
    with tempfile.TemporaryDirectory() as home:
        while queue:
            app = queue.pop(0)
            name = app["metadata"]["name"]
            if name in index:
                raise CIError(f"Application {name} is defined twice")
            index[name] = {"namespace": app["spec"]["destination"]["namespace"]}
            try:
                source = application_source(app)
                if source["repoURL"] != root_url:
                    raise CIError(f"Application {name}: source is another repository")
                tool, text = render_app(app, repo, home)
                docs = load_yaml(text)
            except (CIError, yaml.YAMLError) as error:
                print(f"::error title=render {name}::{str(error).splitlines()[0]}")
                print(error)
                failures.append(name)
                continue
            (manifests / f"{name}.yaml").write_text(text)
            index[name].update(path=source["path"], tool=tool, objects=len(docs))
            print(f"{name:26} {tool:10} {len(docs):4} objects  {source['path']}")
            if not docs:
                print(f"::warning title=empty application::{name} renders no objects")
            queue += [doc for doc in docs if doc["kind"] == "Application"]
            for doc in docs:
                if doc["kind"] == "ApplicationSet":
                    queue += expand_applicationset(doc, repo)
    (out / "index.json").write_text(json.dumps(index, indent=2))
    if failures:
        raise CIError(f"failed to render: {', '.join(failures)}")


def load_render(out):
    """Yield (default namespace, object) for everything in a render."""
    index = json.loads((out / "index.json").read_text())
    for name, app in index.items():
        for doc in load_yaml((out / "manifests" / f"{name}.yaml").read_text()):
            yield app["namespace"], doc


# ---------------------------------------------------------------- schemas


def strict(schema):
    """Reject unknown fields, as kubeconform -strict does for built-in kinds."""
    if isinstance(schema, list):
        return [strict(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {key: strict(value) for key, value in schema.items()}
    if isinstance(schema.get("properties"), dict):
        if not schema.get("x-kubernetes-preserve-unknown-fields"):
            result.setdefault("additionalProperties", False)
    if schema.get("x-kubernetes-int-or-string"):
        result.pop("type", None)
        result["anyOf"] = [{"type": "integer"}, {"type": "string"}]
    return result


def cmd_schemas(args):
    """The rendered CRDs match the deployed version, a public catalog may not."""
    target = args.out / "schemas"
    target.mkdir()
    count = 0
    for _, doc in load_render(args.out):
        if doc["kind"] != "CustomResourceDefinition":
            continue
        for version in doc["spec"]["versions"]:
            schema = version.get("schema", {}).get("openAPIV3Schema")
            if not schema:
                continue
            schema = strict(schema)
            # Optional at the top level of a CRD schema, but always legal.
            for key in ("apiVersion", "kind", "metadata"):
                schema.setdefault("properties", {})[key] = {
                    "type": "object" if key == "metadata" else "string"
                }
            group, kind = doc["spec"]["group"], doc["spec"]["names"]["kind"].lower()
            (target / group).mkdir(exist_ok=True)
            (target / group / f"{kind}_{version['name']}.json").write_text(json.dumps(schema))
            count += 1
    print(f"{count} schemas from rendered CRDs")


# ---------------------------------------------------------------- rules


def cmd_rules(args):
    prometheus, loki = args.out / "rules/prometheus", args.out / "rules/loki"
    prometheus.mkdir(parents=True)
    loki.mkdir(parents=True)
    for _, doc in load_render(args.out):
        name = doc["metadata"]["name"]
        if doc["kind"] == "PrometheusRule":
            text = yaml.safe_dump(doc["spec"], sort_keys=False, width=10000)
            (prometheus / f"{name}.yaml").write_text(text)
        elif doc["kind"] == "ConfigMap" and "loki_rule" in (doc["metadata"].get("labels") or {}):
            for key, text in doc["data"].items():
                (loki / f"{name}-{key}").write_text(text)
    for directory in (prometheus, loki):
        found = len(list(directory.iterdir()))
        print(f"{found} files in {directory}")
        if not found:
            raise CIError(f"no rules found for {directory.name}, the extraction is broken")


# ---------------------------------------------------------------- jobs

# A rule whose selector names a job that nothing scrapes matches no series, so
# it loads, looks fine in Grafana and can never fire. 27 node alerts sat like
# that for months, selecting job="node-exporter" while node_exporter is scraped
# as job="vm-node-exporter" (#208). CI cannot ask the live Prometheus, so the
# real scrape jobs are listed in a file, and a rule may only name those.
# `job` must be the whole label name: cronjob="x" is not a job matcher.
JOB_MATCHER = re.compile(r'[{,]\s*job\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')


def read_allowed_jobs(path):
    jobs = set()
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            jobs.add(line)
    if not jobs:
        raise CIError(f"{path} lists no jobs")
    return jobs


def unknown_job_matchers(expr, allowed):
    """Yield (operator, value) for each job matcher in expr that can match no allowed job."""
    for match in JOB_MATCHER.finditer(expr):
        operator, value = match.groups()
        if operator == "=" and value not in allowed:
            yield operator, value
        elif operator == "=~":
            try:
                pattern = re.compile(f"(?:{value})")
            except re.error:
                yield operator, value
                continue
            if not any(pattern.fullmatch(job) for job in allowed):
                yield operator, value
        # != and !~ exclude jobs; they cannot make a selector vacuous by themselves.


def cmd_jobs(args):
    allowed = read_allowed_jobs(args.allowed)
    problems = []
    files = sorted((args.out / "rules/prometheus").glob("*.yaml"))
    if not files:
        raise CIError("no Prometheus rule files to check, run `rules` first")
    for path in files:
        spec = yaml.load(path.read_text(), Loader=Loader) or {}
        for group in spec.get("groups") or []:
            for rule in group.get("rules") or []:
                name = rule.get("alert") or rule.get("record")
                for operator, value in unknown_job_matchers(str(rule.get("expr", "")), allowed):
                    problems.append(f"{path.stem} / {group['name']} / {name}: job{operator}\"{value}\"")
    print(f"checked job matchers in {len(files)} rule files against {len(allowed)} scrape jobs")
    if problems:
        print("\n".join(problems))
        raise CIError(
            f"{len(problems)} rule selectors name a job that is not scraped, so they match "
            f"nothing. Fix the job label, or if this is a new scrape job, add it to "
            f"{args.allowed} (`count by (job) (up)` on Prometheus lists the real ones)."
        )


# ---------------------------------------------------------------- gate


def identity(namespace, doc):
    kind, meta = doc["kind"], doc["metadata"]
    scope = "-" if kind in CLUSTER_SCOPED else meta.get("namespace", namespace)
    return f"{kind}/{scope}/{meta['name']}"


def is_protected(namespace, doc):
    kind = doc["kind"]
    if kind in PROTECTED_KINDS:
        return True
    if kind == "StatefulSet":
        return bool(doc["spec"].get("volumeClaimTemplates"))
    if kind in ("Prometheus", "Alertmanager"):
        return bool(doc["spec"].get("storage"))
    if kind == "DaemonSet":
        return any(
            "metallb/speaker" in container.get("image", "")
            for container in doc["spec"]["template"]["spec"]["containers"]
        )
    return False


def printable(doc):
    """Text for the public job log. Secret values are never printed."""
    if doc["kind"] == "Secret":
        doc = {**doc}
        for field in ("data", "stringData"):
            if doc.get(field):
                doc[field] = {key: "(hidden)" for key in doc[field]}
    return yaml.safe_dump(doc, width=10000).splitlines()


def find_violations(base, head):
    """Both arguments map identity to (namespace, object)."""
    violations = {}
    for key, (namespace, old) in base.items():
        if not is_protected(namespace, old):
            continue
        if key not in head:
            violations[key] = "removed or renamed"
        elif old["kind"] == "StorageClass":
            new = head[key][1]
            changed = [f for f in STORAGECLASS_IMMUTABLE if old.get(f) != new.get(f)]
            if changed:
                violations[key] = f"immutable field changed: {', '.join(changed)}"
    return violations


def cmd_gate(args):
    base, head = (
        {identity(ns, doc): (ns, doc) for ns, doc in load_render(out)}
        for out in (args.base, args.head)
    )
    changed = 0
    for key in sorted(set(base) | set(head)):
        before = printable(base[key][1]) if key in base else []
        after = printable(head[key][1]) if key in head else []
        diff = list(difflib.unified_diff(before, after, f"main/{key}", f"head/{key}", lineterm=""))
        if diff:
            changed += 1
            print("\n".join(diff))
    print(f"\n{changed} of {len(set(base) | set(head))} objects differ from main")
    print(f"{sum(is_protected(ns, doc) for ns, doc in base.values())} protected objects on main")

    allowed = set()
    if args.allow and args.allow.is_file():
        lines = (line.split("#")[0].strip() for line in args.allow.read_text().splitlines())
        allowed = {line for line in lines if line}
    violations = find_violations(base, head)
    for key in sorted(allowed - set(violations)):
        print(f"::warning title=stale exception::{key} in {args.allow} matches nothing, remove it")
    blocked = 0
    for key, reason in sorted(violations.items()):
        if key in allowed:
            print(f"ALLOWED {key}: {reason}")
        else:
            blocked += 1
            print(f"::error title=protected resource::{key}: {reason}")
    if blocked:
        raise CIError(
            f"{blocked} protected resources would be lost. If that is intended, "
            f"add them to {args.allow} in this pull request."
        )
    print("storage and IP pool gate passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(required=True)
    sub = commands.add_parser("render")
    sub.add_argument("repo", type=Path)
    sub.add_argument("out", type=Path)
    sub.set_defaults(func=cmd_render)
    for name, func in (("schemas", cmd_schemas), ("rules", cmd_rules)):
        sub = commands.add_parser(name)
        sub.add_argument("out", type=Path)
        sub.set_defaults(func=func)
    sub = commands.add_parser("jobs")
    sub.add_argument("out", type=Path)
    sub.add_argument("allowed", type=Path)
    sub.set_defaults(func=cmd_jobs)
    sub = commands.add_parser("gate")
    sub.add_argument("base", type=Path)
    sub.add_argument("head", type=Path)
    sub.add_argument("--allow", type=Path)
    sub.set_defaults(func=cmd_gate)
    args = parser.parse_args()
    try:
        args.func(args)
    except CIError as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    main()
