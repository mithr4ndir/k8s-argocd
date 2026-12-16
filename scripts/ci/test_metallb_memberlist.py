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


if __name__ == "__main__":
    unittest.main()
