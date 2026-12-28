"""Every Grafana panel must lead somewhere: to the run, host, pod or log behind it.

Grafana shows a broken link like any other, so these checks catch what a click
would: a panel with no link, a link to a dashboard that does not exist, one that
sets a variable the target does not have, and an Explore link it cannot parse.
"""

import json
import pathlib
import re
import unittest
import urllib.parse

import yaml

DASHBOARDS = pathlib.Path(__file__).resolve().parents[2] / "infrastructure/monitoring/grafana-dashboards"
# These hold no data of their own.
NO_DATA = {"row", "text", "dashlist"}
PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")
# What Grafana fills in by itself. Anything else must be a variable of the dashboard.
BUILT_IN = ("__field.labels.", "__data.fields.", "__data.fields[", "__value.", "__url_time_range", "__from", "__to")


def load() -> dict[str, dict]:
    found = {}
    for path in sorted(DASHBOARDS.glob("grafana-dashboard-*.yaml")):
        for text in yaml.safe_load(path.read_text())["data"].values():
            dashboard = json.loads(text)
            found[dashboard["uid"]] = dashboard
    return found


def panels(dashboard: dict):
    for panel in dashboard.get("panels", []):
        yield panel
        yield from panel.get("panels", [])


def links(panel: dict) -> list[dict]:
    config = panel.get("fieldConfig", {})
    found = [*panel.get("links", []), *config.get("defaults", {}).get("links", [])]
    for override in config.get("overrides", []):
        for prop in override.get("properties", []):
            if prop["id"] == "links":
                found += prop["value"]
    return found


def variables(dashboard: dict) -> set[str]:
    return {item["name"] for item in dashboard.get("templating", {}).get("list", [])}


def problems(url: str, own: set[str], boards: dict[str, set[str]]) -> list[str]:
    """What is wrong with one link, given its dashboard's variables and all dashboards."""
    found = []
    for name in PLACEHOLDER.findall(url):
        if not name.startswith(BUILT_IN) and name.split(":")[0] not in own:
            found.append(f"unknown variable {name}")
    if url.startswith("/d/"):
        target, _, query = url[3:].partition("?")
        target = target.split("/")[0]
        if target not in boards:
            return [*found, f"no dashboard {target}"]
        for key in re.findall(r"(?:^|&)var-([^=&]+)=", query):
            if key not in boards[target]:
                found.append(f"{target} has no variable {key}")
    elif url.startswith("/explore?"):
        try:
            panes = json.loads(urllib.parse.parse_qs(url.split("?", 1)[1])["panes"][0])
            if not all(query["expr"] for pane in panes.values() for query in pane["queries"]):
                found.append("Explore link with an empty query")
        except (KeyError, ValueError) as error:
            found.append(f"Explore link does not parse: {error!r}")
    # A lone placeholder is an address carried by the data, such as ara_url.
    elif not (url.startswith(("http://", "https://", "/dashboards?")) or PLACEHOLDER.fullmatch(url)):
        found.append("neither a dashboard, Explore nor an http(s) address")
    return found


class DashboardLinks(unittest.TestCase):
    def setUp(self):
        self.dashboards = load()
        self.variables = {uid: variables(d) for uid, d in self.dashboards.items()}

    def test_every_panel_has_a_link(self):
        self.assertGreater(len(self.dashboards), 30)
        missing = [
            f"{d['title']}: {p.get('title')}"
            for d in self.dashboards.values()
            for p in panels(d)
            if p["type"] not in NO_DATA and not links(p)
        ]
        self.assertEqual(missing, [], "panels nobody can click through")

    def test_every_link_has_a_target(self):
        broken = [
            f"{d['title']}: {p.get('title')}: {link['title']}: {problem}"
            for uid, d in self.dashboards.items()
            for p in panels(d)
            for link in links(p)
            for problem in problems(link["url"], self.variables[uid], self.variables)
        ]
        self.assertEqual(broken, [])


class Problems(unittest.TestCase):
    BOARDS = {"host": {"instance"}}

    def check(self, url):
        return problems(url, {"node"}, self.BOARDS)

    def test_good_links(self):
        for url in (
            "/d/host?var-instance=${__field.labels.instance}&${__url_time_range}",
            "/d/host?var-instance=${node:raw}",
            "https://example.test/${__value.raw}",
            "${__data.fields.ara_url}",
            "/explore?schemaVersion=1&panes=%7B%22x%22%3A%7B%22queries%22%3A%5B%7B%22expr%22%3A%22up%22%7D%5D%7D%7D",
        ):
            self.assertEqual(self.check(url), [], url)

    def test_bad_links(self):
        for url in (
            "/d/gone?var-instance=a",
            "/d/host?var-node=a",
            "/d/host?var-instance=${nope}",
            "/explore?panes=%7Bnot-json",
            "/explore?schemaVersion=1",
            "javascript:alert(1)",
        ):
            self.assertEqual(len(self.check(url)), 1, url)


if __name__ == "__main__":
    unittest.main()
