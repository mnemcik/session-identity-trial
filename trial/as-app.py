#!/usr/bin/env python3
"""Run one command as one of the trial's GitHub Apps.

Usage: as-app.py ROLE COMMAND [ARG...]      ROLE: author | push | maintainer | gate

The private folder named by $TRIAL_DIR (never inside a repository) holds
config.json, the Apps' keys and the short-lived tokens:

  {"author": {"app_id": "...", "slug": "...", "key": "author.pem",
              "repo": "OWNER/NAME"}, ...}

The command gets a token for that one repository in GH_TOKEN, valid for at most
an hour, and none of the user's own sign-ins: a home without sign-ins and an
empty gh config folder, no global or system git config, no SSH. In a git repository it refuses
to start when the repository's own config could bring one back (anything beyond
what a clone by git or gh writes) or a remote isn't a plain https://github.com
URL. That check sees only the current folder and the arguments: run git directly
inside a fresh clone made through this helper, never through a wrapper such as
`sh -c` or `env`, and don't trust a clone's hooks. Who really pushed is read from
GitHub afterwards.
The token is never printed and never an argument. Commits made this way have the App's bot user as author and committer;
for `push` it is the author App's, because that App makes the commits.

Know that: a command that prints its environment prints the token; a token taken
from the cache may have only 10 minutes left; and which role runs a command is a
convention, because whoever can run this can read every key in $TRIAL_DIR.
"""
import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
# git asks this helper for the sign-in; it reads the token from the environment.
HELPER = '!f() { test "$1" = get && printf "username=x-access-token\\npassword=%s\\n" "$GH_TOKEN"; }; f'
# Dropped from the command's environment, with everything that starts with GIT_ or XDG_.
DROP = (
    "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", "GH_REPO", "GH_DEBUG",
    "SSH_AUTH_SOCK", "SSH_ASKPASS", "NETRC", "TRIAL_DIR",
)
# What a clone by git or gh writes to its config; any other key could change who git signs in as.
PLAIN_KEY = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode)"
    r"|remote\.[\w-]+\.(url|fetch|gh-resolved)|branch\..+\.(remote|pushremote|merge)"
)
PLAIN_NAME = re.compile(r"\.|[\w-]+")  # a remote's name; "." is this repository
PLAIN_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+")


def die(message):
    sys.exit(f"as-app: {message}")


def private_folder():
    path = os.path.realpath(os.environ.get("TRIAL_DIR") or die("set TRIAL_DIR"))
    if not os.path.isdir(path):
        die("TRIAL_DIR is not a folder")
    if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
        die("TRIAL_DIR must be readable by its owner only")
    above = path
    while True:
        if os.path.exists(os.path.join(above, ".git")):
            die("TRIAL_DIR must not be inside a repository")
        if above == os.path.dirname(above):
            break
        above = os.path.dirname(above)
    for name in ("tokens", "gh", "home"):
        os.makedirs(os.path.join(path, name), mode=0o700, exist_ok=True)
    if any(os.path.lexists(os.path.join(path, "home", name)) for name in (".netrc", "_netrc")):
        die("the empty home has a sign-in file")
    return path


def load_config(folder, role):
    try:
        with open(os.path.join(folder, "config.json")) as file:
            config = json.load(file)
    except (OSError, ValueError):
        die("can't read config.json in TRIAL_DIR")
    if not isinstance(config, dict):
        die("config.json is not an object")
    for name in {role, "author"} if role == "push" else {role}:
        app = config.get(name)
        if not isinstance(app, dict):
            die(f"config.json has no App for the role {name}")
        for field, shape in (("app_id", r"\w+"), ("slug", r"[\w-]+"), ("key", r"[\w.-]+"), ("repo", r"[\w.-]+/[\w.-]+")):
            if not re.fullmatch(shape, str(app.get(field) or "")):
                die(f"config.json: {name} has no usable {field}")
    return config


def check_git(command, env):
    """Refuse when git, run here with env, could sign in as someone other than the App."""
    if any(re.search(r"://[^/\s]*@", argument) for argument in command):
        die("an argument is a URL with a sign-in in it")
    if os.path.basename(command[0]) == "git" and len(command) > 1 and command[1].startswith("-"):
        die("run git inside the clone, without options before its subcommand")
    if "clone" in command[1:3] and any(re.match(r"-c|--config", argument) for argument in command):
        die("no config settings on a clone")
    inside = subprocess.run(["git", "rev-parse", "--git-dir"], env=env, capture_output=True)
    if inside.returncode:
        return
    common = subprocess.run(["git", "rev-parse", "--git-common-dir"], env=env, capture_output=True, text=True)
    for old in ("remotes", "branches"):  # git still reads remotes from files here
        folder = os.path.join(common.stdout.strip(), old)
        if common.returncode or (os.path.isdir(folder) and os.listdir(folder)):
            die(f"the clone has remotes in .git/{old}")
    listed = subprocess.run(["git", "config", "--list", "-z"], env=env, capture_output=True, text=True)
    if listed.returncode:
        die("can't read the clone's git config")
    for entry in filter(None, listed.stdout.split("\0")):
        key, _, value = entry.partition("\n")
        if not PLAIN_KEY.fullmatch(key):
            die(f"the clone's git config sets {key}")
        if key.startswith("remote.") and key.endswith(".url") and not PLAIN_URL.fullmatch(value):
            die(f"{key} is not a plain https://github.com URL")
        if key.startswith("branch.") and key.endswith("remote"):
            if not PLAIN_NAME.fullmatch(value) and not PLAIN_URL.fullmatch(value):
                die(f"{key} is neither a remote's name nor a plain https://github.com URL")


def call(method, path, bearer, body=None):
    request = urllib.request.Request(API + path, method=method)
    request.add_header("Authorization", "Bearer " + bearer)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(request, data, timeout=30) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read()).get("message", "")  # names no credential
        except (ValueError, AttributeError):
            message = "(no message)"
        die(f"{method} {path}: HTTP {error.code} {message}")
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        die(f"{method} {path}: no usable answer ({type(error).__name__})")


def app_jwt(app_id, key):
    def part(value):
        return base64.urlsafe_b64encode(value).rstrip(b"=")

    if not os.path.isfile(key):
        die("the key file named in config.json doesn't exist")
    if stat.S_IMODE(os.stat(key).st_mode) & 0o077:
        die("the key file must be readable by its owner only")
    now = int(time.time())
    head = part(b'{"alg":"RS256","typ":"JWT"}')
    claims = part(json.dumps({"iat": now - 60, "exp": now + 300, "iss": str(app_id)}).encode())
    signed = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key], input=head + b"." + claims, capture_output=True
    )
    if signed.returncode:
        die("openssl could not sign with the key")
    return b".".join((head, claims, part(signed.stdout))).decode()


def token_for(folder, role, app):
    """A token for app["repo"] only, kept in a private file until 10 minutes before its end."""
    tokens = os.path.join(folder, "tokens")
    cache = os.path.join(tokens, role + ".json")
    same = {"app_id": str(app["app_id"]), "slug": app["slug"], "repo": app["repo"]}
    try:
        with open(cache) as file:
            kept = json.load(file)
        if kept["until"] > time.time() + 600 and kept["app"] == same:
            return kept
    except (OSError, ValueError, KeyError, TypeError):
        pass
    jwt = app_jwt(app["app_id"], os.path.join(folder, app["key"]))
    installation = call("GET", f"/repos/{app['repo']}/installation", jwt)["id"]
    made = call(
        "POST", f"/app/installations/{installation}/access_tokens", jwt, {"repositories": [app["repo"].split("/")[1]]}
    )
    bot = call("GET", f"/users/{app['slug']}%5Bbot%5D", made["token"])
    kept = {"token": made["token"], "until": time.time() + 3600, "app": same, "bot_id": bot["id"]}
    descriptor, new = tempfile.mkstemp(dir=tokens)  # readable by its owner only
    with os.fdopen(descriptor, "w") as file:
        json.dump(kept, file)
    os.replace(new, cache)
    return kept


def main():
    if len(sys.argv) < 3:
        die("usage: as-app.py ROLE COMMAND [ARG...]")
    role, command = sys.argv[1], sys.argv[2:]
    folder = private_folder()
    config = load_config(folder, role)
    env = {k: v for k, v in os.environ.items() if k not in DROP and not k.startswith(("GIT_", "XDG_"))}
    env.update(
        HOME=os.path.join(folder, "home"), GH_CONFIG_DIR=os.path.join(folder, "gh"), GH_PROMPT_DISABLED="1",
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND="false",
    )
    check_git(command, env)
    kept = token_for(folder, role, config[role])
    committer = "author" if role == "push" else role
    bot_id = kept["bot_id"] if committer == role else token_for(folder, committer, config[committer])["bot_id"]
    name = config[committer]["slug"] + "[bot]"
    address = f"{bot_id}+{name}@users.noreply.github.com"

    env.update(
        GH_TOKEN=kept["token"],
        GIT_CONFIG_COUNT="2",
        GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="",
        GIT_CONFIG_KEY_1="credential.https://github.com.helper", GIT_CONFIG_VALUE_1=HELPER,
        GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=address, GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=address,
    )
    os.execvpe(command[0], command, env)


if __name__ == "__main__":
    main()
