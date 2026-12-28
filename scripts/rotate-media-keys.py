#!/usr/bin/env python3
"""Require a login on Sonarr, Radarr, Prowlarr and Bazarr, replace their API
keys, and hand the new keys to everything that uses them.

  rotate-media-keys.py --check   read only: show what would change
  rotate-media-keys.py           do it (asks for a login and a confirmation)
  rotate-media-keys.py --sync    no new keys and no login change: only hand the
                                 current keys out again, after a run that stopped
  rotate-media-keys.py --save-login
                                 change nothing in the apps: check the login you
                                 type against all four, then save it in 1Password

Order: 1Password and every app are proven writable first, by saving what they
already hold, because a key that cannot be handed on must not be changed. Then
login (saved in 1Password once all four accept it), new keys, 1Password, the apps
that hold each other's keys, Kubernetes, and a final check. No key or password is
printed, written to disk, or passed as a command argument. Runbook: docs/runbooks/media-api-keys.md
"""
import argparse
import base64
import getpass
import hashlib
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = os.environ.get("MEDIA_HOST", "192.168.1.226")
ARRS = {"sonarr": (8989, "v3"), "radarr": (7878, "v3"), "prowlarr": (9696, "v1")}
APPS = [*ARRS, "bazarr"]
OP_ITEM, OP_VAULT = "okv4rf5mwte6shyrzxbc3ohacy", "Infrastructure"
OP_LOGIN_ITEM = "w3czrynuymszefwsswuonhrfri"  # "Media apps login (Sonarr, Radarr, Prowlarr, Bazarr)"
OP_FIELD = {a: f"{a.capitalize()} API Key" for a in APPS}
OP_TOKEN = pathlib.Path.home() / ".op_service_account_token"


def die(msg):
    sys.exit(f"\nSTOPPED: {msg}")


def fp(value):
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False, **kw)


def pod_cat(app, path):
    out = run(["kubectl", "-n", "media", "exec", f"deploy/{app}", "--", "cat", path], stdin=subprocess.DEVNULL)
    if out.returncode:
        die(f"could not read the configuration of {app}")
    return out.stdout


def current_key(app):
    if app == "bazarr":
        text = pod_cat(app, "/config/config/config.yaml")
        found = re.search(r"^auth:\n(?:  .*\n)*?  apikey: '?\"?([0-9A-Za-z]+)", text, re.MULTILINE)
    else:
        found = re.search(r"<ApiKey>([0-9a-fA-F]+)</ApiKey>", pod_cat(app, "/config/config.xml"))
    if not found:
        die(f"no API key found in the configuration of {app}")
    return found.group(1)


def call(url, key=None, method="GET", body=None, form=None, quiet=False):
    """(status, parsed json or text). Never raises on an HTTP status."""
    data, headers = None, {"X-Api-Key": key} if key else {}
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, text = r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as e:
        return 0, str(getattr(e, "reason", e))
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def errors_only(answer):
    """Validation messages without the values that were sent."""
    if isinstance(answer, list):
        return "; ".join(f"{e.get('propertyName')}: {e.get('errorMessage')}" for e in answer if isinstance(e, dict))
    if isinstance(answer, dict) and isinstance(answer.get("message"), str):
        return answer["message"][:200]
    return "no details"


def must(what, result, ok=(200, 201, 202, 204)):
    status, answer = result
    if status not in ok:
        die(f"{what} answered {status} ({errors_only(answer)}). Fix that, then run with --sync if keys were "
            f"already replaced.")
    return answer


def base(app):
    port = {"bazarr": 6767, "seerr": 5055}.get(app) or ARRS[app][0]
    return f"http://{HOST}:{port}"


def api(app):
    return f"{base(app)}/api/{ARRS[app][1]}"


def leaks(app):
    if app == "bazarr":
        _, page = call(base(app) + "/")
        return '"apiKey"' in str(page)
    _, page = call(base(app) + "/initialize.json")
    return isinstance(page, dict) and bool(page.get("apiKey"))


def seerr_key():
    return json.loads(pod_cat("jellyseerr", "/app/config/settings.json"))["main"]["apiKey"]


# --- 1Password ---------------------------------------------------------------

def op(args, stdin=None):
    env = dict(os.environ, OP_SERVICE_ACCOUNT_TOKEN=OP_TOKEN.read_text().strip())
    kw = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
    return run(["op", *args], env=env, **kw)


def op_write(item_id, labels, new):
    """Write `new` ({label: value}) into one item. {} writes it back as it is.
    Every one of `labels` has to be there exactly once, also when it is not written."""
    got = op(["item", "get", item_id, "--vault", OP_VAULT, "--format", "json"])
    if got.returncode:
        die("could not read the 1Password item. " + got.stderr.strip()[:200])
    item = json.loads(got.stdout)
    before = {f["id"]: f.get("value", "") for f in item["fields"]}
    want = dict(before)
    for label in labels:
        hits = [f for f in item["fields"] if f.get("label") == label]
        if len(hits) != 1:
            die(f"the 1Password item has {len(hits)} fields named '{label}', expected 1")
        if label in new:
            hits[0]["value"] = want[hits[0]["id"]] = new[label]
    put = op(["item", "edit", item_id, "--vault", OP_VAULT, "--format", "json"], stdin=json.dumps(item))
    if put.returncode:
        die("1Password refused the change. " + put.stderr.strip()[:200])
    back = json.loads(op(["item", "get", item_id, "--vault", OP_VAULT, "--format", "json"]).stdout or "{}")
    if {f["id"]: f.get("value", "") for f in back.get("fields", [])} != want:
        die("1Password does not hold what was written. Compare the item's version history in 1Password.")


def op_store(new):
    """Store API keys ({app: key}) in the shared item."""
    op_write(OP_ITEM, OP_FIELD.values(), {OP_FIELD[app]: key for app, key in new.items()})


def op_store_login(login):
    """Store the login ({"username": ..., "password": ...})."""
    op_write(OP_LOGIN_ITEM, ("username", "password"), login)


# --- the steps ---------------------------------------------------------------

def require_login(app, key, user, password):
    if app == "bazarr":
        must("bazarr settings", call(base(app) + "/api/system/settings", key, "POST", form={
            "settings-auth-type": "form", "settings-auth-username": user, "settings-auth-password": password}))
        return
    cfg = must(f"{app} settings", call(api(app) + "/config/host", key))
    cfg.update(authenticationMethod="forms", authenticationRequired="enabled", username=user,
               password=password, passwordConfirmation=password)
    must(f"{app} settings", call(f"{api(app)}/config/host/{cfg['id']}", key, "PUT", cfg))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def can_log_in(app, user, password):
    if app == "bazarr":
        return call(base(app) + "/api/system/account", method="POST", form={
            "action": "login", "username": user, "password": password})[0] == 204
    data = urllib.parse.urlencode({"username": user, "password": password}).encode()
    try:
        answer = urllib.request.build_opener(NoRedirect).open(base(app) + "/login", data, timeout=30)
    except urllib.error.HTTPError as e:
        answer = e
    except OSError:
        return False
    # A refused login is redirected back with loginFailed; a good one sets a cookie.
    return answer.status == 302 and "loginFailed" not in answer.headers.get("Location", "") \
        and "Set-Cookie" in answer.headers


def prove_login(app, key, user, password):
    """The apps read the login method at start, so a changed one needs a restart.
    The app restarts its own process: same pod, database never open twice."""
    if can_log_in(app, user, password):
        return
    if app != "bazarr":
        must(f"{app} restart", call(api(app) + "/system/restart", key, "POST"))
        for _ in range(45):
            time.sleep(2)
            if can_log_in(app, user, password) and works(app, key):
                return
    die(f"{app} does not accept the new login. Its key was not changed. Run this again to retry.")


def replace_key(app, old):
    if app == "bazarr":
        new = secrets.token_hex(16)
        must("bazarr settings", call(base(app) + "/api/system/settings", old, "POST",
                                     form={"settings-auth-apikey": new}))
    else:
        must(f"{app} key reset", call(api(app) + "/command", old, "POST", {"name": "ResetApiKey"}))
    for _ in range(30):
        new = current_key(app)
        if new != old and works(app, new):
            return new
        time.sleep(2)
    die(f"{app} did not switch to a new key")


def works(app, key):
    path = "/api/system/status" if app == "bazarr" else f"/api/{ARRS[app][1]}/system/status"
    return call(base(app) + path, key)[0] == 200


def set_field(resource, name, value):
    hits = [f for f in resource["fields"] if f["name"] == name]
    if len(hits) != 1:
        die(f"{resource.get('name')}: expected one field {name}")
    hits[0]["value"] = value


def hand_out(keys):
    must("bazarr settings", call(base("bazarr") + "/api/system/settings", keys["bazarr"], "POST", form={
        "settings-sonarr-apikey": keys["sonarr"], "settings-radarr-apikey": keys["radarr"]}))
    print("  bazarr knows sonarr and radarr")

    for entry in must("prowlarr apps", call(api("prowlarr") + "/applications", keys["prowlarr"])):
        app = entry["implementation"].lower()
        if app in ("sonarr", "radarr"):
            set_field(entry, "apiKey", keys[app])
            must(f"prowlarr -> {app}", call(f"{api('prowlarr')}/applications/{entry['id']}", keys["prowlarr"],
                                            "PUT", entry))
            print(f"  prowlarr knows {entry['name']}")

    # The indexers Prowlarr created in Sonarr and Radarr carry Prowlarr's key.
    # forceSave: an indexer that is down right now must not stop the run.
    for app in ("sonarr", "radarr"):
        done = 0
        for ix in must(f"{app} indexers", call(api(app) + "/indexer", keys[app])):
            url = next((str(f.get("value")) for f in ix["fields"] if f["name"] == "baseUrl"), "")
            if "prowlarr" in url or ":9696" in url:
                set_field(ix, "apiKey", keys["prowlarr"])
                must(f"{app} indexer", call(f"{api(app)}/indexer/{ix['id']}?forceSave=true", keys[app], "PUT", ix))
                done += 1
        print(f"  {app}: {done} indexers know prowlarr")

    seerr = seerr_key()
    for app in ("sonarr", "radarr"):
        for server in must("jellyseerr", call(f"{base('seerr')}/api/v1/settings/{app}", seerr)):
            sid = server.pop("id")
            server["apiKey"] = keys[app]
            must(f"jellyseerr -> {app}", call(f"{base('seerr')}/api/v1/settings/{app}/{sid}", seerr, "PUT", server))
            print(f"  jellyseerr knows {server['name']}")


def bazarr_started(key):
    status, answer = call(base("bazarr") + "/api/system/status", key)
    return answer["data"].get("start_time") if status == 200 and isinstance(answer, dict) else None


def restart_bazarr(key):
    """Bazarr 1.5.6 can leave a connection to Sonarr open that retries with the old
    key every second, while its page says LIVE. Only a restart ends it. Bazarr
    closes its database and restarts its own process: same pod, so the database is
    never open twice, and Argo CD is not involved."""
    before = bazarr_started(key)
    if before is None:
        die("bazarr does not answer with its new key. Run this with --sync.")
    # It may close the connection before it answers (0), so the new start time is the proof.
    must("bazarr restart", call(base("bazarr") + "/api/system?action=restart", key, "POST"), ok=(0, 204))
    for _ in range(60):
        time.sleep(2)
        if bazarr_started(key) not in (None, before):
            print("  bazarr restarted, its old connections are gone")
            return
    die("bazarr did not come back after its restart. Run this with --sync.")


def refresh_kubernetes(keys):
    names = [("media", "media-exporters", {a: a for a in APPS}),
             ("dashboard", "homepage-api-keys", {a: f"HOMEPAGE_VAR_{a.upper()}_KEY" for a in APPS})]
    for ns, name, _ in names:
        out = run(["kubectl", "-n", ns, "annotate", "externalsecret", name, f"force-sync={int(time.time())}",
                   "--overwrite"], stdin=subprocess.DEVNULL)
        if out.returncode:
            die(f"could not refresh {name}: {out.stderr.strip()[:200]}")
    for ns, name, fields in names:
        for _ in range(45):
            data = json.loads(run(["kubectl", "-n", ns, "get", "secret", name, "-o", "json"],
                                  stdin=subprocess.DEVNULL).stdout)["data"]
            if all(base64.b64decode(data[fields[a]]).decode() == keys[a] for a in APPS):
                print(f"  {name} has the new keys (its pods restart by themselves)")
                break
            time.sleep(4)
        else:
            die(f"{name} did not pick up the new keys within 3 minutes")


def verify(keys, old):
    bad = []
    for app in APPS:
        if leaks(app):
            bad.append(f"{app} still shows its key without a login")
        if not works(app, keys[app]):
            bad.append(f"{app} refuses its new key")
        if app in old and works(app, old[app]):
            bad.append(f"{app} still accepts the old key")
    print("\n".join(f"  PROBLEM: {b}" for b in bad) or "  every app needs a login, accepts the new key, refuses the old one")
    return not bad


def save_login():
    """Save the login the apps already have. Only one that all four accept is saved."""
    user = input("Username: ").strip()
    password = getpass.getpass("Password the apps have now (not shown): ")
    if not user or not password:
        die("a username and a password are needed. Nothing was saved.")
    refused = [app for app in APPS if not can_log_in(app, user, password)]
    if refused:
        die(f"{', '.join(refused)} did not accept that login. Nothing was saved.")
    op_store_login({"username": user, "password": password})
    print("All four apps accept this login, and it is saved in 1Password.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--sync", action="store_true")
    mode.add_argument("--save-login", action="store_true")
    args = ap.parse_args()

    if args.save_login:
        save_login()
        return

    print("Now:")
    old = {}
    for app in APPS:
        old[app] = current_key(app)
        if not works(app, old[app]):
            die(f"{app} does not answer with its own key")
        print(f"  {app:9} key {fp(old[app])}  shown without a login: {'YES' if leaks(app) else 'no'}")
    if args.check:
        apps = must("prowlarr apps", call(api("prowlarr") + "/applications", old["prowlarr"]))
        print("Would update: bazarr, prowlarr", [a["name"] for a in apps])
        for app in ("sonarr", "radarr"):
            ix = must(f"{app} indexers", call(api(app) + "/indexer", old[app]))
            print(f"  {app}: {sum('prowlarr' in json.dumps(i['fields']) or ':9696' in json.dumps(i['fields']) for i in ix)}"
                  f" of {len(ix)} indexers come from prowlarr")
            servers = must("jellyseerr", call(f"{base('seerr')}/api/v1/settings/{app}", seerr_key()))
            print(f"  jellyseerr: {[s['name'] for s in servers]}")
        print("Nothing was changed. 1Password was not contacted.")
        return

    if not args.sync:
        print("\nThis sets ONE login for Sonarr, Radarr, Prowlarr and Bazarr (replacing the logins they have),\n"
              "gives all four a new API key, and updates Jellyseerr, 1Password, Homepage and the exporters.\n"
              "Phone apps that use the old keys stop working until you give them the new ones.\n"
              "Use a password you use nowhere else: Bazarr stores it weakly (MD5).\n")
        user = input("Username: ").strip()
        password = getpass.getpass("Password (12 or more characters, not shown): ")
        if not user or len(password) < 12:
            die("a username and a password of at least 12 characters are needed. Nothing was changed.")
        if password != getpass.getpass("Same password again: "):
            die("the passwords differ. Nothing was changed.")
        if input("Type yes to go ahead: ").strip().lower() != "yes":
            die("nothing was changed.")

    print("\n1Password: checking that it can be written")
    op_store({})
    keys = dict(old)
    if not args.sync:
        op_store_login({})
        print("Rehearsal: saving the CURRENT keys everywhere, to find a refusal before anything changes")
        hand_out(old)
        print("Login")
        for app in APPS:
            require_login(app, old[app], user, password)
            prove_login(app, old[app], user, password)
            print(f"  {app} asks for a login, and the new one works")
        op_store_login({"username": user, "password": password})
        print("  the login is saved in 1Password")
        print("New keys")
        for app in APPS:
            keys[app] = replace_key(app, old[app])
            print(f"  {app:9} {fp(old[app])} -> {fp(keys[app])}")
    print("1Password: storing the keys")
    op_store(keys)
    print("Apps that use each other's keys")
    hand_out(keys)
    restart_bazarr(keys["bazarr"])
    print("Kubernetes")
    refresh_kubernetes(keys)
    print("Final check")
    ok = verify(keys, {} if args.sync else old)
    print("\nDONE" if ok else "\nNOT FINISHED, see above")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
