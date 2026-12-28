"""Run with: python3 -m unittest discover -s scripts/ci"""
import contextlib
import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

import gitops_ci as ci


def obj(kind, name, namespace=None, **rest):
    metadata = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"kind": kind, "metadata": metadata, **rest}


def index(*docs, namespace="dev"):
    return {ci.identity(namespace, doc): (namespace, doc) for doc in docs}


class Gate(unittest.TestCase):
    def test_renamed_pvc_is_blocked(self):
        base = index(obj("PersistentVolumeClaim", "release-name-nzbget-config", "media"))
        head = index(obj("PersistentVolumeClaim", "nzbget-config", "media"))
        self.assertEqual(
            ci.find_violations(base, head),
            {"PersistentVolumeClaim/media/release-name-nzbget-config": "removed or renamed"},
        )

    def test_namespace_move_is_blocked(self):
        base = index(obj("PersistentVolumeClaim", "data", "media"))
        head = index(obj("PersistentVolumeClaim", "data", "other"))
        self.assertEqual(len(ci.find_violations(base, head)), 1)

    def test_storageclass_provisioner_change_is_blocked(self):
        base = index(obj("StorageClass", "k8s-nfs", provisioner="cluster.local/release-name-nfs"))
        head = index(obj("StorageClass", "k8s-nfs", provisioner="cluster.local/nfs"))
        self.assertEqual(
            ci.find_violations(base, head),
            {"StorageClass/-/k8s-nfs": "immutable field changed: provisioner"},
        )

    def test_metallb_pool_and_speaker_are_protected(self):
        pod = {"spec": {"containers": [{"image": "quay.io/metallb/speaker:v0.15.2"}]}}
        base = index(
            obj("IPAddressPool", "local-pool", "metallb-system"),
            obj("DaemonSet", "speaker", "metallb-system", spec={"template": pod}),
        )
        self.assertEqual(len(ci.find_violations(base, {})), 2)

    def test_stateful_sets_count_only_with_storage(self):
        base = index(
            obj("StatefulSet", "loki", spec={"volumeClaimTemplates": [{}]}),
            obj("StatefulSet", "stateless", spec={}),
        )
        self.assertEqual(list(ci.find_violations(base, {})), ["StatefulSet/dev/loki"])

    def test_unprotected_removal_and_additions_pass(self):
        pvc = obj("PersistentVolumeClaim", "data", "media")
        base = index(pvc, obj("Deployment", "old", "media"))
        head = index(pvc, obj("PersistentVolumeClaim", "new", "media"))
        self.assertEqual(ci.find_violations(base, head), {})

    def run_gate(self, allow_text):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for side, docs in (("base", "kind: StorageClass\nmetadata: {name: nfs}\n"), ("head", "")):
                (tmp / side / "manifests").mkdir(parents=True)
                (tmp / side / "manifests/dev.yaml").write_text(docs)
                (tmp / side / "index.json").write_text(json.dumps({"dev": {"namespace": "dev"}}))
            allow = tmp / "allow.txt"
            allow.write_text(allow_text)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                ci.cmd_gate(Namespace(base=tmp / "base", head=tmp / "head", allow=allow))
            return output.getvalue()

    def test_gate_fails_without_exception(self):
        with self.assertRaises(ci.CIError):
            self.run_gate("# StorageClass/-/nfs\n")

    def test_gate_passes_with_exception_and_reports_stale_ones(self):
        output = self.run_gate("StorageClass/-/nfs # replaced\nStorageClass/-/gone\n")
        self.assertIn("ALLOWED StorageClass/-/nfs", output)
        self.assertIn("StorageClass/-/gone", output)

    def test_secret_values_are_not_printed(self):
        text = "\n".join(ci.printable(obj("Secret", "s", data={"password": "aHVudGVyMg=="})))
        self.assertIn("password", text)
        self.assertNotIn("aHVudGVyMg==", text)


class Discovery(unittest.TestCase):
    TEMPLATE = {"metadata": {"name": "{{path.basename}}"}, "spec": {"source": {"path": "{{path}}"}}}

    def appset(self, **generator):
        return obj("ApplicationSet", "envs", spec={"generators": [generator], "template": self.TEMPLATE})

    def test_new_environment_directory_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("dev", "staging"):
                (Path(tmp) / "environments" / name).mkdir(parents=True)
            appset = self.appset(git={"directories": [{"path": "environments/*"}]})
            apps = ci.expand_applicationset(appset, Path(tmp))
        self.assertEqual([a["metadata"]["name"] for a in apps], ["dev", "staging"])
        self.assertEqual(apps[0]["spec"]["source"]["path"], "environments/dev")

    def test_unknown_generator_is_an_error(self):
        with self.assertRaises(ci.CIError):
            ci.expand_applicationset(self.appset(list={"elements": []}), Path("."))

    def test_unsupported_source_settings_are_an_error(self):
        source = {"repoURL": "r", "path": "p", "helm": {"parameters": []}}
        with self.assertRaises(ci.CIError):
            ci.application_source(obj("Application", "a", spec={"source": source}))


class Schemas(unittest.TestCase):
    def test_unknown_fields_are_rejected_unless_preserved(self):
        schema = {
            "properties": {
                "spec": {"properties": {"a": {"type": "string"}}},
                "free": {"properties": {}, "x-kubernetes-preserve-unknown-fields": True},
            }
        }
        result = ci.strict(schema)
        self.assertIs(result["properties"]["spec"]["additionalProperties"], False)
        self.assertNotIn("additionalProperties", result["properties"]["free"])


class Jobs(unittest.TestCase):
    ALLOWED = {"vm-node-exporter", "kube-state-metrics", "coredns"}

    def unknown(self, expr):
        return list(ci.unknown_job_matchers(expr, self.ALLOWED))

    def test_unscraped_job_is_reported(self):
        """The #208 shape: the chart's node rules select a job nothing scrapes."""
        self.assertEqual(self.unknown('node_load1{job="node-exporter"} > 1'), [("=", "node-exporter")])

    def test_scraped_job_passes(self):
        self.assertEqual(self.unknown('up{job="vm-node-exporter"} == 0'), [])

    def test_cronjob_label_is_not_a_job_matcher(self):
        self.assertEqual(self.unknown('kube_cronjob_created{cronjob="lab-scout"}'), [])

    def test_regex_must_match_some_scraped_job(self):
        self.assertEqual(self.unknown('up{job=~"vm-node.*"}'), [])
        self.assertEqual(self.unknown('up{job=~"node-exporter|other"}'), [("=~", "node-exporter|other")])
        # Prometheus anchors regex matchers: "node" must not match "vm-node-exporter".
        self.assertEqual(self.unknown('up{job=~"node"}'), [("=~", "node")])

    def test_negative_matchers_are_ignored(self):
        self.assertEqual(self.unknown('up{job!~"kube-dns|coredns", job!="x"}'), [])

    def test_every_matcher_in_an_expression_is_checked(self):
        expr = 'a{namespace="m",job="kube-state-metrics"} * on(x) b{ job = "gone" }'
        self.assertEqual(self.unknown(expr), [("=", "gone")])

    def run_jobs(self, expr, stdout):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "rules/prometheus").mkdir(parents=True)
            spec = {"groups": [{"name": "g", "rules": [{"alert": "A", "expr": expr}]}]}
            (out / "rules/prometheus/r.yaml").write_text(json.dumps(spec))
            allowed = out / "jobs.txt"
            allowed.write_text("# comment\nvm-node-exporter  # trailing\n")
            with contextlib.redirect_stdout(stdout):
                ci.cmd_jobs(Namespace(out=out, allowed=allowed))

    def test_command_fails_and_names_the_rule(self):
        stdout = io.StringIO()
        with self.assertRaises(ci.CIError):
            self.run_jobs('up{job="node-exporter"}', stdout)
        self.assertIn('r / g / A: job="node-exporter"', stdout.getvalue())

    def test_command_passes_on_scraped_jobs(self):
        stdout = io.StringIO()
        self.run_jobs('up{job="vm-node-exporter"}', stdout)
        self.assertIn("against 1 scrape jobs", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
