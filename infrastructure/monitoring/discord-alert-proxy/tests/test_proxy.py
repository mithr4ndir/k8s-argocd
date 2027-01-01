"""Behaviour of the Alertmanager to Discord proxy against a fake Discord.

Run: pip install -r requirements.txt -r requirements-test.txt && pytest tests
"""

import importlib
import pathlib
import re
import sys

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

HERE = pathlib.Path(__file__).resolve().parents[1]
MONITORING = HERE.parent
WEBHOOK = "https://discord.invalid/api/webhooks/1/secret-token"
sys.path.insert(0, str(HERE))


class FakeDiscord:
    def __init__(self):
        self.calls = []
        self.messages = {}
        self.next_id = 100
        self.fail_with = None

    def __call__(self, request):
        if self.fail_with:
            raise self.fail_with
        self.calls.append((request.method, request.url.path))
        if request.method == "POST":
            self.next_id += 1
            self.messages[str(self.next_id)] = request.content
            return httpx.Response(200, json={"id": str(self.next_id)})
        msg = request.url.path.rsplit("/", 1)[-1]
        if msg not in self.messages:
            return httpx.Response(404, json={"message": "Unknown Message"})
        self.messages[msg] = request.content
        return httpx.Response(200, json={"id": msg})

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]

    def patches(self):
        return [c for c in self.calls if c[0] == "PATCH"]


class Pod:
    """One proxy process: its own module, so its own message_store."""

    def __init__(self, monkeypatch, discord, clock):
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", WEBHOOK)
        sys.modules.pop("proxy", None)
        self.mod = importlib.import_module("proxy")
        self.mod.now = lambda: clock[0]
        self.client = TestClient(self.mod.app)
        self.client.__enter__()
        self.mod.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(discord))

    def send(self, status, alertname="NodeDown"):
        return self.client.post("/webhook", json={
            "status": status,
            "groupLabels": {"alertname": alertname},
            "commonLabels": {"alertname": alertname, "severity": "warning"},
            "alerts": [{"status": status, "labels": {"alertname": alertname}, "annotations": {}}],
        })


@pytest.fixture
def discord():
    return FakeDiscord()


@pytest.fixture
def clock():
    return [1000.0]


@pytest.fixture
def pod(monkeypatch, discord, clock):
    return Pod(monkeypatch, discord, clock)


def test_updates_within_one_cycle_edit_in_place(pod, discord, clock):
    assert pod.send("firing").status_code == 200
    clock[0] += 300  # group_interval: another alert joined the group
    assert pod.send("firing").status_code == 200
    assert len(discord.posts()) == 1
    assert len(discord.patches()) == 1


def test_resolve_edits_the_firing_message(pod, discord):
    pod.send("firing")
    pod.send("resolved")
    assert len(discord.posts()) == 1
    assert len(discord.patches()) == 1


def test_firing_after_resolved_posts_a_new_message(pod, discord, clock):
    pod.send("firing")
    pod.send("resolved")
    clock[0] += 60
    pod.send("firing")
    assert len(discord.posts()) == 2
    assert len(discord.patches()) == 1


def test_repeat_after_the_edit_window_posts_a_new_message(pod, discord, clock):
    pod.send("firing")
    clock[0] += pod.mod.EDIT_WINDOW_SECONDS
    pod.send("firing")
    assert len(discord.posts()) == 2
    assert discord.patches() == []
    # And the new message is the one later updates edit.
    clock[0] += 300
    pod.send("firing")
    assert discord.patches()[-1][1].endswith(f"/messages/{discord.next_id}")


def test_two_replica_split_never_edits_a_stale_message(monkeypatch, discord, clock):
    """The 2026-12-13 bug: pod B keeps the id after pod A handled the resolve.

    The deployment now runs one replica, so this split should not happen. If
    it does (a second pod during a bad rollout), the edit window still bounds
    the damage: the next repeat after it posts a new message.
    """
    pod_a = Pod(monkeypatch, discord, clock)
    pod_b = Pod(monkeypatch, discord, clock)
    pod_b.send("firing")             # B stores the message id
    pod_a.send("resolved")           # A has nothing stored, posts "resolved"
    clock[0] += 4 * 3600             # next episode, one repeat_interval later
    pod_b.send("firing")
    assert len(discord.posts()) == 3
    assert discord.patches() == []


def test_deleted_message_is_reposted(pod, discord, clock):
    pod.send("firing")
    discord.messages.clear()
    clock[0] += 300
    assert pod.send("firing").status_code == 200
    assert len(discord.posts()) == 2


def test_discord_unreachable_returns_502_without_the_url(pod, discord, capsys):
    discord.fail_with = httpx.ConnectError(f"cannot connect to {WEBHOOK}")
    resp = pod.send("firing")
    assert resp.status_code == 502  # Alertmanager retries
    assert "secret-token" not in resp.text
    out = capsys.readouterr()
    assert "secret-token" not in out.out + out.err
    assert pod.mod.message_store == {}


def test_edit_window_is_shorter_than_every_discord_repeat_interval(pod):
    """A longer window would edit an old message on repeat instead of posting."""
    text = (MONITORING / "alertmanager-config.yaml").read_text()
    config = yaml.safe_load(yaml.safe_load(text)["stringData"]["alertmanager.yaml"])

    def seconds(value):
        n, unit = re.fullmatch(r"(\d+)([smh])", value).groups()
        return int(n) * {"s": 1, "m": 60, "h": 3600}[unit]

    root = config["route"]
    intervals = []

    def walk(route, inherited):
        rep = route.get("repeat_interval", inherited["repeat_interval"])
        grp = route.get("group_interval", inherited["group_interval"])
        if route.get("receiver", inherited["receiver"]) == "discord":
            intervals.append((seconds(rep), seconds(grp)))
        for child in route.get("routes", []):
            walk(child, {"repeat_interval": rep, "group_interval": grp,
                         "receiver": route.get("receiver", inherited["receiver"])})

    walk(root, {"repeat_interval": "4h", "group_interval": "5m", "receiver": None})
    assert intervals
    window = pod.mod.EDIT_WINDOW_SECONDS
    assert window < min(r for r, _ in intervals)
    assert window > max(g for _, g in intervals)


def test_runs_as_a_single_replica_that_is_never_doubled():
    deploy = yaml.safe_load((HERE / "deployment.yaml").read_text())
    assert deploy["spec"]["replicas"] == 1
    # RollingUpdate would run old and new pods side by side.
    assert deploy["spec"]["strategy"] == {"type": "Recreate"}


def test_duplicate_resolve_does_not_post_a_bare_resolved_message(pod, discord, clock):
    """2026-12-31: one MediaSessionFromNewNetwork episode left four RESOLVED
    posts. Each Alertmanager replica sent its own resolve; the first edited the
    firing message, the later ones found nothing stored and posted new ones."""
    pod.send("firing")
    pod.send("resolved")
    clock[0] += 600  # the other replica resolves later
    pod.send("resolved")
    assert len(discord.posts()) == 1
    assert len(discord.patches()) == 1


def test_resolve_long_after_the_last_one_still_posts(pod, discord, clock):
    pod.send("firing")
    pod.send("resolved")
    clock[0] += pod.mod.EDIT_WINDOW_SECONDS
    pod.send("resolved")
    assert len(discord.posts()) == 2


def test_new_episode_resolve_is_not_swallowed(pod, discord, clock):
    pod.send("firing")
    pod.send("resolved")
    clock[0] += 60
    pod.send("firing")
    pod.send("resolved")
    assert len(discord.posts()) == 2
    assert len(discord.patches()) == 2


def test_no_em_dashes_in_messages(pod):
    for name in ("CRITICAL_MESSAGES", "WARNING_MESSAGES", "INFO_MESSAGES", "RESOLVED_MESSAGES"):
        for msg in getattr(pod.mod, name, []):
            assert "\u2014" not in msg, msg


def test_each_notification_logs_its_action_without_the_url(pod, discord, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    pod.send("firing")
    pod.send("resolved")
    pod.send("resolved")
    actions = [r.getMessage().rsplit("action=", 1)[-1] for r in caplog.records if "notification from=" in r.getMessage()]
    assert actions == ["posted", "edited", "dropped-duplicate-resolve"]
    assert "secret-token" not in caplog.text
