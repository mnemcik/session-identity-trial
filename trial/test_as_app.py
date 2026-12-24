"""Tests for as-app.py. No network, no real key: GitHub's answers are stubbed."""
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("as_app", os.path.join(HERE, "as-app.py"))
as_app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(as_app)

APP = {"app_id": "1", "slug": "the-author", "key": "k.pem", "repo": "o/n"}


class Test(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = os.path.realpath(temp.name)
        self.folder = os.path.join(self.top, "private")
        self.clone = os.path.join(self.top, "clone")
        os.mkdir(self.folder, 0o700)
        os.mkdir(self.clone)
        self.minted = 0
        self.config({"author": APP, "push": dict(APP, app_id="2", slug="the-pusher", repo="f/n")})
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.clone)
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"TRIAL_DIR": self.folder}).start()
        mock.patch.object(as_app, "app_jwt", lambda *a: "jwt").start()
        mock.patch.object(as_app, "call", self.call).start()

    def config(self, value):
        with open(os.path.join(self.folder, "config.json"), "w") as file:
            json.dump(value, file)

    def call(self, method, path, bearer, body=None):
        if path.endswith("/access_tokens"):
            self.minted += 1
            return {"token": f"token-{self.minted}"}
        return {"id": 7}

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def run_as(self, role, *command):
        """The environment the command would get."""
        with mock.patch.object(as_app.sys, "argv", ["as-app.py", role, *command]):
            with mock.patch.object(as_app.os, "execvpe") as run:
                as_app.main()
        return run.call_args.args[2]

    def refused(self, text, role="author", command=("git", "push")):
        with self.assertRaises(SystemExit) as stopped:
            self.run_as(role, *command)
        self.assertIn(text, str(stopped.exception))
        self.assertEqual(self.minted, 0)

    def test_no_sign_in_of_the_user_is_left(self):
        mine = {"GITHUB_TOKEN": "x", "SSH_AUTH_SOCK": "x", "NETRC": "x", "GIT_DIR": "x", "XDG_CONFIG_HOME": "x"}
        with mock.patch.dict(os.environ, mine):
            env = self.run_as("author", "gh", "api", "x")
        for name in [*mine, "TRIAL_DIR"]:
            self.assertNotIn(name, env)
        self.assertEqual(env["HOME"], os.path.join(self.folder, "home"))
        self.assertEqual(os.listdir(env["HOME"]), [])
        self.assertEqual(env["GH_TOKEN"], "token-1")

    def test_a_plain_clone_is_accepted(self):
        self.git("init", "-q")
        self.git("remote", "add", "origin", "https://github.com/o/n.git")
        self.git("config", "branch.a/b.c.remote", "origin")
        self.git("config", "remote.origin.gh-resolved", "base")
        self.git("config", "branch.x.pushRemote", "https://github.com/f/n.git")
        self.assertEqual(self.run_as("author", "git", "push")["GIT_COMMITTER_NAME"], "the-author[bot]")

    def test_a_clone_that_could_bring_a_sign_in_is_refused(self):
        for key in (
            "url.https://me:T@github.com/.insteadOf", "http.https://github.com/.extraHeader", "http.extraHeader",
            "credential.helper", "include.path", "core.sshCommand", "remote.origin.pushurl", "user.email",
        ):
            with self.subTest(key):
                self.git("init", "-q")
                self.git("config", key, "x")
                self.refused("git config sets")
                self.git("config", "--unset", key)

    def test_a_remote_with_a_sign_in_or_another_host_is_refused(self):
        self.git("init", "-q")
        for url in ("https://me:T@github.com/o/n.git", "git@github.com:o/n.git", "https://example.com/o/n.git"):
            with self.subTest(url):
                self.git("config", "remote.origin.url", url)
                self.refused("not a plain https://github.com URL")

    def test_a_branch_with_a_sign_in_is_refused(self):
        self.git("init", "-q")
        for key in ("branch.main.remote", "branch.main.pushRemote"):
            with self.subTest(key):
                self.git("config", key, "https://me:T@github.com/o/n.git")
                self.refused("neither a remote's name")
                self.git("config", "--unset", key)

    def test_a_remote_in_an_old_style_file_is_refused(self):
        self.git("init", "-q")
        for old in ("remotes", "branches"):
            with self.subTest(old):
                path = os.path.join(".git", old)
                os.makedirs(path, exist_ok=True)
                with open(os.path.join(path, "origin"), "w") as file:
                    file.write("URL: https://me:T@github.com/o/n.git")
                self.refused(f".git/{old}")
                os.remove(os.path.join(path, "origin"))

    def test_a_sign_in_file_in_the_home_is_refused(self):
        os.makedirs(os.path.join(self.folder, "home"))
        with open(os.path.join(self.folder, "home", ".netrc"), "w"):
            pass
        self.refused("sign-in file")

    def test_text_with_a_link_and_a_mention_is_accepted(self):
        self.run_as("author", "gh", "issue", "comment", "--body", "see https://example.com, thanks @bob")

    def test_arguments_that_get_around_the_check_are_refused(self):
        self.refused("sign-in in it", command=("git", "push", "https://me:T@github.com/o/n.git"))
        self.refused("no config settings", command=("git", "clone", "-c", "http.extraHeader=x", "https://github.com/o/n"))
        self.refused("no config settings", command=("git", "clone", "--config=http.extraHeader=x", "https://github.com/o/n"))
        self.refused("without options before", command=("git", "-C", "..", "push"))

    def test_push_commits_as_the_author_app(self):
        env = self.run_as("push", "git", "commit")
        self.assertEqual(env["GIT_AUTHOR_EMAIL"], "7+the-author[bot]@users.noreply.github.com")

    def test_the_cache_is_used_until_the_app_changes(self):
        self.run_as("author", "true")
        self.assertEqual(self.run_as("author", "true")["GH_TOKEN"], "token-1")
        self.config({"author": dict(APP, app_id="9", slug="other")})
        self.assertEqual(self.run_as("author", "true")["GH_TOKEN"], "token-2")

    def test_two_runs_at_the_same_time(self):
        os.makedirs(os.path.join(self.folder, "tokens"))
        failed = []

        def one():
            try:
                as_app.token_for(self.folder, "author", dict(APP))
            except BaseException as error:
                failed.append(error)

        for _ in range(20):
            threads = [threading.Thread(target=one) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            os.remove(os.path.join(self.folder, "tokens", "author.json"))
        self.assertEqual(failed, [])
        self.assertEqual(os.listdir(os.path.join(self.folder, "tokens")), [])

    def test_the_token_file_is_private(self):
        before = os.umask(0)
        self.addCleanup(os.umask, before)
        self.run_as("author", "true")
        mode = os.stat(os.path.join(self.folder, "tokens", "author.json")).st_mode
        self.assertEqual(mode & 0o077, 0)

    def test_a_private_folder_inside_a_repository_is_refused(self):
        os.mkdir(os.path.join(self.top, ".git"))
        self.refused("inside a repository")

    def test_a_config_with_a_gap_is_refused_before_a_token_is_made(self):
        for field, value in (("repo", "no-slash"), ("slug", ""), ("key", "../k.pem"), ("app_id", None)):
            with self.subTest(field):
                self.config({"author": dict(APP, **{field: value})})
                self.refused(f"no usable {field}")
        self.config([APP])
        self.refused("not an object")
        self.config({"push": APP})
        self.refused("no App for the role author", role="push")


if __name__ == "__main__":
    unittest.main()
