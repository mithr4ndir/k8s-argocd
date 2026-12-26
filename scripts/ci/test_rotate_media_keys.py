"""The key rotation must not change a key it cannot hand on, or show one."""

import contextlib
import importlib.util
import io
import json
import pathlib
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).resolve().parents[1] / "rotate-media-keys.py"
SPEC = importlib.util.spec_from_file_location("rotate_media_keys", PATH)
rotate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rotate)

OLD = {app: f"old{app}" for app in rotate.APPS}
NEW = {app: f"new{app}" for app in rotate.APPS}


def done(stdout="", code=0, stderr=""):
    return mock.Mock(returncode=code, stdout=stdout, stderr=stderr)


def item(**values):
    fields = [{"id": app, "label": rotate.OP_FIELD[app], "value": values.get(app, OLD[app])} for app in rotate.APPS]
    return {"fields": [*fields, {"id": "other", "label": "Other", "value": "keep"}]}


class Quiet(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        for patch in (mock.patch.object(rotate.time, "sleep"), contextlib.redirect_stdout(self.out)):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)


class ReadKeys(Quiet):
    def read(self, app, text):
        with mock.patch.object(rotate, "pod_cat", return_value=text):
            return rotate.current_key(app)

    def test_arr_key(self):
        self.assertEqual(self.read("sonarr", "<Config><ApiKey>abc123</ApiKey></Config>"), "abc123")

    def test_bazarr_reads_its_own_key_not_another_apps(self):
        text = "auth:\n  type: form\n  apikey: aaa111\nsonarr:\n  apikey: bbb222\n"
        self.assertEqual(self.read("bazarr", text), "aaa111")
        with self.assertRaises(SystemExit):
            self.read("bazarr", "auth:\n  type: form\nsonarr:\n  apikey: bbb222\n")


class OnePassword(Quiet):
    def store(self, new, *answers):
        with mock.patch.object(rotate, "op", side_effect=answers) as op:
            try:
                rotate.op_store(new)
            finally:
                self.calls = op.call_args_list

    def test_writes_keys_on_stdin_and_keeps_the_rest(self):
        self.store(NEW, done(json.dumps(item())), done(), done(json.dumps(item(**NEW))))
        edit = self.calls[1]
        self.assertEqual(json.loads(edit.kwargs["stdin"]), item(**NEW))
        for call in self.calls:
            self.assertFalse([k for k in NEW.values() if k in " ".join(call.args[0])])

    def test_missing_field_stops_before_the_write(self):
        broken = item()
        broken["fields"].pop(0)
        with self.assertRaises(SystemExit):
            self.store(NEW, done(json.dumps(broken)))
        self.assertEqual(len(self.calls), 1)

    def test_a_write_that_did_not_stick_is_noticed(self):
        with self.assertRaises(SystemExit):
            self.store(NEW, done(json.dumps(item())), done(), done(json.dumps(item())))


    def test_login_goes_on_stdin_into_its_own_item(self):
        def login(user="", password=""):
            return {"fields": [{"id": "username", "label": "username", "value": user},
                               {"id": "password", "label": "password", "value": password}]}
        answers = done(json.dumps(login())), done(), done(json.dumps(login("me", "a long password")))
        with mock.patch.object(rotate, "op", side_effect=answers) as op:
            rotate.op_store_login({"username": "me", "password": "a long password"})
        self.assertEqual(json.loads(op.call_args_list[1].kwargs["stdin"]), login("me", "a long password"))
        for call in op.call_args_list:
            self.assertIn(rotate.OP_LOGIN_ITEM, call.args[0])
            self.assertNotIn("a long password", " ".join(call.args[0]))


class SaveLogin(Quiet):
    def save(self, refuses=(), password="a long password"):
        with mock.patch.object(rotate, "can_log_in", side_effect=lambda app, u, p: app not in refuses), \
                mock.patch.object(rotate, "op_store_login") as self.stored, \
                mock.patch.object(rotate, "current_key") as self.read, \
                mock.patch("builtins.input", return_value="me"), \
                mock.patch.object(rotate.getpass, "getpass", return_value=password), \
                mock.patch.object(rotate.sys, "argv", ["rotate", "--save-login"]):
            rotate.main()

    def test_a_working_login_is_saved_and_not_shown(self):
        self.save()
        self.stored.assert_called_once_with({"username": "me", "password": "a long password"})
        self.read.assert_not_called()
        self.assertNotIn("a long password", self.out.getvalue())

    def test_a_login_one_app_refuses_is_not_saved(self):
        with self.assertRaises(SystemExit) as stop:
            self.save(refuses=("bazarr",))
        self.assertIn("bazarr", stop.exception.code)
        self.stored.assert_not_called()

    def test_an_empty_password_is_not_saved(self):
        with self.assertRaises(SystemExit):
            self.save(password="")
        self.stored.assert_not_called()


class RestartBazarr(Quiet):
    def restart(self, starts, answer):
        with mock.patch.object(rotate, "bazarr_started", side_effect=starts), \
                mock.patch.object(rotate, "call", return_value=answer) as call:
            try:
                rotate.restart_bazarr("k")
            finally:
                self.call = call

    def test_waits_for_a_new_start_time(self):
        self.restart([1, 1, None, 2], (204, ""))
        self.assertTrue(self.call.call_args.args[0].endswith("/api/system?action=restart"))

    def test_a_dropped_connection_is_not_a_failure(self):
        self.restart([1, 2], (0, "closed"))

    def test_refused_restart_stops(self):
        with self.assertRaises(SystemExit):
            self.restart([1], (401, ""))

    def test_a_bazarr_that_never_restarts_stops(self):
        with self.assertRaises(SystemExit):
            self.restart([1] * 61, (204, ""))


class Verify(Quiet):
    def verify(self, leaking=(), accepted=NEW):
        with mock.patch.object(rotate, "leaks", side_effect=lambda a: a in leaking), \
                mock.patch.object(rotate, "works", side_effect=lambda a, k: k == accepted[a]):
            return rotate.verify(NEW, OLD)

    def test_good(self):
        self.assertTrue(self.verify())

    def test_leak(self):
        self.assertFalse(self.verify(leaking=("bazarr",)))

    def test_old_key_still_accepted(self):
        self.assertFalse(self.verify(accepted=OLD))


class Order(Quiet):
    def go(self, argv=(), password="a long password", confirm="yes", **fail):
        steps = mock.Mock()
        steps.current_key.side_effect = OLD.get
        steps.replace_key.side_effect = lambda app, old: NEW[app]
        steps.works.return_value = True
        steps.leaks.return_value = False
        steps.verify.return_value = True
        for name, error in fail.items():
            getattr(steps, name).side_effect = error
        names = ("current_key", "works", "leaks", "op_store", "op_store_login", "hand_out", "require_login", "prove_login",
                 "replace_key", "restart_bazarr", "refresh_kubernetes", "verify")
        with mock.patch.multiple(rotate, **{n: getattr(steps, n) for n in names}), \
                mock.patch("builtins.input", side_effect=["me", confirm]), \
                mock.patch.object(rotate.getpass, "getpass", return_value=password), \
                mock.patch.object(rotate.sys, "argv", ["rotate", *argv]), \
                self.assertRaises(SystemExit) as stop:
            rotate.main()
        self.code = stop.exception.code
        self.steps = [c for c in steps.mock_calls if c[0] not in ("current_key", "works", "leaks")]
        self.names = list(dict.fromkeys(c[0] for c in self.steps))

    def test_everything_is_rehearsed_before_a_change(self):
        self.go()
        self.assertEqual(self.code, 0)
        self.assertEqual(self.steps[:3], [mock.call.op_store({}), mock.call.op_store_login({}),
                                          mock.call.hand_out(OLD)])
        saved = self.steps.index(mock.call.op_store_login({"username": "me", "password": "a long password"}))
        self.assertEqual({c[0] for c in self.steps[3:saved]}, {"require_login", "prove_login"})
        self.assertEqual({c[0] for c in self.steps[saved + 1:-5]}, {"replace_key"})
        tail = [mock.call.op_store(NEW), mock.call.hand_out(NEW), mock.call.restart_bazarr(NEW["bazarr"]),
                mock.call.refresh_kubernetes(NEW), mock.call.verify(NEW, OLD)]
        self.assertEqual(self.steps[-5:], tail)
        for secret in (*OLD.values(), *NEW.values(), "a long password"):
            self.assertNotIn(secret, self.out.getvalue())

    def test_unwritable_1password_changes_nothing(self):
        self.go(op_store=SystemExit("no"))
        self.assertEqual(self.names, ["op_store"])
        self.go(op_store_login=SystemExit("no"))
        self.assertEqual(self.names, ["op_store", "op_store_login"])

    def test_failed_rehearsal_changes_no_login_or_key(self):
        self.go(hand_out=SystemExit("no"))
        self.assertEqual(self.names, ["op_store", "op_store_login", "hand_out"])

    def test_failed_login_replaces_no_key(self):
        self.go(prove_login=SystemExit("no"))
        self.assertNotIn("replace_key", self.names)
        self.assertEqual([c for c in self.steps if c[0] == "op_store_login"], [mock.call.op_store_login({})])

    def test_short_password_or_no_confirmation_does_nothing(self):
        self.go(password="short")
        self.assertEqual(self.steps, [])
        self.go(confirm="n")
        self.assertEqual(self.steps, [])

    def test_sync_changes_no_login_or_key(self):
        self.go(["--sync"])
        self.assertEqual(self.code, 0)
        self.assertFalse({"require_login", "replace_key", "op_store_login"} & set(self.names))
        self.assertIn(mock.call.hand_out(OLD), self.steps)


if __name__ == "__main__":
    unittest.main()
