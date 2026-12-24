"""Publish the public classroom files from a single GitHub main commit."""

from concurrent.futures import ThreadPoolExecutor
from errno import EACCES, EMLINK, EPERM, EXDEV
from hashlib import sha1
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from urllib.parse import quote


STATE = Path("/var/lib/caiwei-site")
PENDING_PUSH = STATE / "pending-push.json"
REPO = "RuiqiChu/caiwei-alevel"
REQUIRED = {"index.html", "app.js", "questions.js", "style.css"}
OPTIONAL_ROOT = {"home.js"}
PUBLIC_DIRS = {"data", "pages"}
GIT_HASH = re.compile(r"[0-9a-f]{40}")
API = f"https://api.github.com/repos/{REPO}"
PAGES = "https://ruiqichu.github.io/caiwei-alevel"


def download(url, timeout, *options):
    return subprocess.check_output(
        ["curl", "--fail", "--silent", "--show-error", "--location",
         "--proto", "=https", "--compressed", "--connect-timeout", "12", "--max-time", str(timeout),
         *options, url],
    )


def public_files(tree):
    if tree.get("truncated"):
        raise ValueError("GitHub returned an incomplete file list")
    for item in tree["tree"]:
        name = item["path"]
        parts = PurePosixPath(name).parts
        if not parts or (name not in REQUIRED | OPTIONAL_ROOT and parts[0] not in PUBLIC_DIRS):
            continue
        if item["type"] == "tree":
            continue
        if (item["type"] != "blob" or item["mode"] not in {"100644", "100755"}
                or ".." in parts or not GIT_HASH.fullmatch(item["sha"])):
            raise ValueError(f"Invalid public asset {name!r}")
        yield name, item["sha"], item["size"]


def matches_blob(path, expected_hash, size):
    if not path.is_file() or path.stat().st_size != size:
        return False
    digest = sha1(f"blob {size}\0".encode("ascii"))
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected_hash


def populate_file(file, revision, site, previous):
    name, expected_hash, size = file
    target = site / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if matches_blob(target, expected_hash, size):
        return 0
    target.unlink(missing_ok=True)
    if matches_blob(previous / name, expected_hash, size):
        try:
            os.link(previous / name, target)
        except OSError as error:
            if error.errno not in {EACCES, EMLINK, EPERM, EXDEV}:
                raise
            shutil.copyfile(previous / name, target)
            if not matches_blob(target, expected_hash, size):
                raise ValueError(f"Could not copy verified bytes for {name!r}") from error
        return 0
    relative = quote(name)
    sources = (
        (f"{PAGES}/{relative}?v={revision}", ()),
        (f"{API}/git/blobs/{expected_hash}", ("--header", "Accept: application/vnd.github.raw+json")),
        (f"https://raw.githubusercontent.com/{REPO}/{revision}/{relative}", ()),
    )
    for url, options in sources:
        try:
            download(url, 120, *options, "--output", str(target))
        except subprocess.CalledProcessError:
            continue
        if matches_blob(target, expected_hash, size):
            return 1
    raise ValueError(f"Could not download verified bytes for {name!r} at {revision}")


def main():
    commit = json.loads(download(f"{API}/commits/main", 25))
    revision = commit["sha"]
    if not GIT_HASH.fullmatch(revision):
        raise ValueError("GitHub returned an invalid commit SHA")
    current = STATE / "current"
    target = STATE / "releases" / revision
    previous = current.resolve()
    if PENDING_PUSH.is_file():
        pending = json.loads(PENDING_PUSH.read_text(encoding="ascii"))
        if previous.name == pending["local"] and revision == pending["upstream"]:
            print(f"Holding the current release {previous.name} until the GitHub push", flush=True)
            return
        if revision == pending["local"]:
            PENDING_PUSH.unlink(missing_ok=True)
    if previous == target:
        print(f"Already serving {revision}", flush=True)
        return

    if not target.is_dir():
        tree_hash = commit["commit"]["tree"]["sha"]
        if not GIT_HASH.fullmatch(tree_hash):
            raise ValueError("GitHub returned an invalid tree SHA")
        tree = json.loads(download(f"{API}/git/trees/{tree_hash}?recursive=1", 60))
        files = tuple(public_files(tree))
        site = target.with_suffix(".pending")
        site.mkdir(mode=0o755, exist_ok=True)
        with ThreadPoolExecutor(max_workers=12) as pool:
            downloaded = sum(pool.map(lambda file: populate_file(file, revision, site, previous), files))
        print(f"Verified {len(files)} files, downloaded {downloaded}", flush=True)
        validate_site(site)
        (site / "version.txt").write_text(revision + "\n", encoding="ascii")
        site.rename(target)

    validate_site(target)
    temporary_link = STATE / ".next"
    temporary_link.unlink(missing_ok=True)
    temporary_link.symlink_to(Path("releases") / revision, target_is_directory=True)
    os.replace(temporary_link, current)
    print(f"Published {revision}", flush=True)

    for release in (STATE / "releases").iterdir():
        if GIT_HASH.fullmatch(release.name.removesuffix(".pending")) and release not in {target, previous} and release.is_dir():
            shutil.rmtree(release)


def validate_site(site):
    if not all((site / name).is_file() for name in REQUIRED):
        raise ValueError("Incomplete static release")
    if not (site / "pages/lab.html").is_file() or not any((site / "data").rglob("*.json")):
        raise ValueError("Missing chapter data or experiment pages")
    index = (site / "index.html").read_text(encoding="utf-8")
    if "https://beian.miit.gov.cn/" not in index:
        raise ValueError("Missing ICP link on the homepage")
    if 'src="./home.js' in index and not (site / "home.js").is_file():
        raise ValueError("The homepage entry script is missing")


if __name__ == "__main__":
    main()
