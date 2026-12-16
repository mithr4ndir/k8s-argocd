"""MetalLB memberlist wiring. Run with: python3 -m unittest discover -s scripts/ci

The speaker mounts the memberlist Secret by name and reads the key
`secretkey`; the controller is told the same name. If the ExternalSecret that
makes the Secret drifts from those names, the speakers hang in
ContainerCreating (missing volume) or start without a shared key, and L2
failover silently stops working. Renders infrastructure/metallb for real.
"""
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "infrastructure" / "metallb"
SECRET_NAME = "release-name-metallb-system-memberlist"


def render():
    if shutil.which("kustomize"):
        cmd = ["kustomize", "build", str(APP)]
    else:
        cmd = ["kubectl", "kustomize", str(APP)]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    if len(found) != 1:
        raise AssertionError(f"expected one {kind}/{name}, found {len(found)}")
    return found[0]


class MemberlistSecret(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()

    def test_external_secret_makes_the_secret_the_chart_expects(self):
        es = one(self.docs, "ExternalSecret", "metallb-memberlist")
        target = es["spec"]["target"]
        self.assertEqual(target["name"], SECRET_NAME)
        self.assertEqual(list(target["template"]["data"]), ["secretkey"])

    def test_key_is_created_once_and_never_rotated(self):
        es = one(self.docs, "ExternalSecret", "metallb-memberlist")
        self.assertEqual(es["spec"]["refreshPolicy"], "CreatedOnce")

    def test_generator_exists_and_key_fills_the_32_bytes_the_speaker_uses(self):
        es = one(self.docs, "ExternalSecret", "metallb-memberlist")
        ref = es["spec"]["dataFrom"][0]["sourceRef"]["generatorRef"]
        gen = one(self.docs, ref["kind"], ref["name"])
        self.assertGreaterEqual(gen["spec"]["length"], 32)
        self.assertEqual(gen["metadata"]["namespace"], "metallb-system")


def env_of(container):
    return {e["name"]: e for e in container.get("env", [])}


class MemberlistEnabled(unittest.TestCase):
    """The speakers and the controller point at the Secret above, and the
    speakers can find each other. A wrong label selector here means every
    speaker joins a cluster of one and announces every IP itself."""

    @classmethod
    def setUpClass(cls):
        cls.docs = render()
        cls.ds = one(cls.docs, "DaemonSet", "release-name-metallb-system-speaker")
        pod = cls.ds["spec"]["template"]
        cls.pod_labels = pod["metadata"]["labels"]
        cls.pod_spec = pod["spec"]
        cls.speaker = next(c for c in cls.pod_spec["containers"] if c["name"] == "speaker")
        dep = one(cls.docs, "Deployment", "release-name-metallb-system-controller")
        cls.controller = next(
            c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "controller"
        )

    def test_speaker_mounts_the_secret_where_it_reads_the_key(self):
        volumes = {v["name"]: v for v in self.pod_spec["volumes"]}
        mounts = {m["mountPath"]: m["name"] for m in self.speaker["volumeMounts"]}
        path = env_of(self.speaker)["METALLB_ML_SECRET_KEY_PATH"]["value"]
        self.assertIn(path, mounts)
        self.assertEqual(volumes[mounts[path]]["secret"]["secretName"], SECRET_NAME)

    def test_controller_is_told_the_same_secret(self):
        self.assertEqual(env_of(self.controller)["METALLB_ML_SECRET_NAME"]["value"], SECRET_NAME)

    def test_member_label_selector_matches_the_speaker_pods(self):
        selector = env_of(self.speaker)["METALLB_ML_LABELS"]["value"]
        wanted = dict(term.split("=", 1) for term in selector.split(","))
        for key, value in wanted.items():
            self.assertEqual(self.pod_labels.get(key), value, key)

    def test_bind_port_is_declared_for_tcp_and_udp(self):
        port = int(env_of(self.speaker)["METALLB_ML_BIND_PORT"]["value"])
        declared = {(p["containerPort"], p.get("protocol", "TCP")) for p in self.speaker["ports"]}
        self.assertIn((port, "TCP"), declared)
        self.assertIn((port, "UDP"), declared)
        self.assertTrue(self.pod_spec["hostNetwork"])


if __name__ == "__main__":
    unittest.main()
