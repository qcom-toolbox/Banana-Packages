#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""packages.py - what the workflow (.github/workflows/publish.yml) does.

  packages.py plan [NAME...]     what is new: OUT/NEW.json, and the packages in OUT/pool.
                                 NAME: these ones, new or not (a trial: --keep-version)
  packages.py stage URL          OUT/repo: a repository of them, signed by a key made for it
                                 (OUT/repo.key), to test
  packages.py state              a word that changes when there may be something new
  packages.py publish            a release for each package in OUT/NEW.json, and its record,
                                 published/NAME_VERSION.txt
  packages.py site DIR           the repository that Banana OS reads: every record, signed
                                 ($SIGNING_KEY), and a page for people

A package is described in packages/NAME.toml:

  asset  = "go-x86_64.bpk"       a file of a release of...
  from   = "repository"          ... this repository's (default: Banana-OS): one of the same
                                 owner's, or "owner/repository"
  image  = "python"              or: the app as the newest Banana OS image has it.
                                 Published when it is newer than the one that is there,
                                 and than the one the system in `system` came with
  system = 612                   the oldest build of Banana OS it is for. It is tested on
                                 that one and on the newest
  revision = 2                   the same version once more, made again: 1.27.5-2
  [manifest]                     lines of its manifest to change
  [[test]]                       in Banana OS, after `apt install NAME`: a command, and
  run = "go version"             what it prints (a regular expression; default: it ends
  prints = "go1\\\\.\\\\d+"          well). Or:
  window = "Go"                  the app is started, and opens a window of that title

Needs Python 3.11, gh, xorriso, and Banana OS's tools ($BANANA_OS: its repository)."""
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import tomllib
import zipfile
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("OUT", ROOT / "out")).resolve()
# (the owner's name on GitHub may change: it is written nowhere else here)
HERE = os.environ.get("GITHUB_REPOSITORY", "qcom-toolbox/Banana-Packages")
OWNER = HERE.split("/")[0]
OS_REPO = OWNER + "/Banana-OS"
ENT = struct.Struct("<56sII")
MADE_BY_INSTALLER = (".files", ".builtin", ".origin", ".auto")

sys.dont_write_bytecode = True
_l = importlib.machinery.SourceFileLoader("banana_repo", str(Path(os.environ.get("BANANA_OS", ROOT / "os")) / "tools/repo/banana-repo"))
br = importlib.util.module_from_spec(importlib.util.spec_from_loader("banana_repo", _l))
_l.exec_module(br)


def die(what):
    raise SystemExit("packages: " + what)


def run(*args, **more):
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True, **more)
    if r.returncode:
        die(" ".join(map(str, args)) + "\n" + r.stdout + r.stderr)
    return r.stdout


def source_repo(r):
    repo = r.get("from", "Banana-OS")
    return repo if "/" in repo else f"{OWNER}/{repo}"


def gh_json(path):
    return json.loads(run("gh", "api", path))


def recipes():
    out = {}
    for f in sorted((ROOT / "packages").glob("*.toml")):
        r = tomllib.loads(f.read_text())
        if not re.fullmatch(r"[a-z0-9_-]{1,24}", f.stem) or ("asset" in r) == ("image" in r) or not isinstance(r.get("system"), int):
            die(f"{f.name}: needs asset= or image=, and system=")
        if not r.get("test"):
            die(f"{f.name}: has no [[test]]")
        out[f.stem] = r
    return out


# ── the packages ──────────────────────────────────────────────────────

def pack(files):
    """a .bpk of [(name, bytes)] (Banana OS sdk/tools/bpkg)"""
    at, table, body = 8 + ENT.size * len(files), b"", []
    for n, d in files:
        if len(n.encode()) > 55:
            die(f"{n}: the name is too long")
        table += ENT.pack(n.encode(), at, len(d))
        at += len(d)
        body.append(d)
    return b"BPK1" + struct.pack("<I", len(files)) + table + b"".join(body)


def manifest_set(text, changes):
    """lines of a manifest changed (or added)"""
    lines = [l for l in text.splitlines() if l.strip()]
    for k, v in changes.items():
        if "\n" in str(v):
            die(f"{k}= has more than a line")
        lines = [l for l in lines if l.split("=", 1)[0].strip() != k] + [f"{k}={v}"]
    return "\n".join(lines) + "\n"


def from_image(name, iso):
    """the package that an app of the image was made from (Banana OS
    tools/mk_sysapps.py): its files, and what it unpacks as its ZIP again"""
    d = OUT / "image" / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    run("xorriso", "-osirrox", "on", "-indev", iso, "-extract", f"/system/apps/{name}", d / "app")
    run("chmod", "-R", "u+rwX", d)
    files = [(str(p.relative_to(d / "app")), p.read_bytes()) for p in sorted((d / "app").rglob("*")) if p.is_file() and p.name not in MADE_BY_INSTALLER]
    mf = dict(files)["manifest"].decode()
    unpack = re.search(r"^unpack=([^:\n]+):", mf, re.M)
    if unpack:
        run("xorriso", "-osirrox", "on", "-indev", iso, "-extract", f"/system/unpack/{name}", d / "tree")
        run("chmod", "-R", "u+rwX", d)
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
            for p in sorted((d / "tree").rglob("*")):
                if p.is_file():
                    f.write(p, p.relative_to(d / "tree"))
        files.append((unpack[1], z.getvalue()))
    shutil.rmtree(d)
    return pack(sorted(files, key=lambda x: x[0] != "manifest"))


def newest_system():
    """the newest release of Banana OS that has its image"""
    for r in gh_json(f"repos/{OS_REPO}/releases?per_page=20"):
        if re.fullmatch(r"build-\d+", r["tag_name"]) and not r["draft"] and any(a["name"] == "Banana_OS.iso" and a["state"] == "uploaded" for a in r["assets"]):
            return int(r["tag_name"][6:])
    die("no release of Banana OS has an image")


def image_of(build):
    """the image of a release, downloaded and checked"""
    iso = OUT / f"build-{build}.iso"
    a = next(a for a in gh_json(f"repos/{OS_REPO}/releases/tags/build-{build}")["assets"] if a["name"] == "Banana_OS.iso")
    if not iso.exists():
        fetch(OS_REPO, a, iso)
    return iso


def fetch(repo, asset, to):
    """a release's file, with the SHA-256 GitHub has for it"""
    to.parent.mkdir(parents=True, exist_ok=True)
    part = to.with_name(to.name + ".part")
    run("curl", "-fLsS", "--retry", "5", "--retry-all-errors", "-o", part, asset["browser_download_url"])
    h = hashlib.sha256()
    with part.open("rb") as f:
        while d := f.read(1 << 20):
            h.update(d)
    if asset.get("digest") and asset["digest"] != "sha256:" + h.hexdigest():
        die(f"{repo} {asset['name']}: not what GitHub says it is")
    part.rename(to)


def image_versions(iso):
    d = OUT / "trees"
    d.unlink(missing_ok=True)
    run("xorriso", "-osirrox", "on", "-indev", iso, "-extract", "/system/trees", d)
    return {l.split(" ")[0]: l.split(" ")[2] for l in d.read_text().splitlines()}


def records():
    """published/*.txt: [{key: value}], the oldest versions first"""
    out = [dict(l.split(": ", 1) for l in f.read_text().splitlines() if ": " in l) for f in (ROOT / "published").glob("*.txt")]
    return sorted(out, key=lambda r: (r["Package"], [int(x) for x in re.findall(r"\d+", r["Published"])]))


def newest(name):
    """the newest version of it that is published, or None"""
    best = None
    for r in records():
        if r["Package"] == name and (not best or br.vercmp(r["Version"], best["Version"]) > 0):
            best = r
    return best


def check(name, data):
    """what Banana OS and the App Store want of a package"""
    p = OUT / "check.bpk"
    p.write_bytes(data)
    _, files = br.read_bpk(p)
    p.unlink()
    mf = br.manifest_of(files)
    if mf["name"] != name:
        die(f"{name}: the package is called {mf['name']}")
    if "x86_64" not in br.arches(files, mf.get("type", "console")):
        die(f"{name}: has no x86_64 program")
    if mf.get("type") == "driver":
        die(f"{name}: drivers are not taken")
    if not mf.get("title") or not mf.get("description") or not mf.get("author"):
        die(f"{name}: needs a title, a description and an author")
    return mf, files


def plan(names, keep_version):
    OUT.mkdir(parents=True, exist_ok=True)
    pool = OUT / "pool"
    shutil.rmtree(pool, ignore_errors=True)
    pool.mkdir()
    new, now, releases, had = [], newest_system(), {}, {}
    for name, r in recipes().items():
        if names and name not in names:
            continue
        there = newest(name)
        if r["system"] > now and not names:
            print(f"{name}: waits for build {r['system']} of Banana OS")
            continue
        if "asset" in r:
            repo = source_repo(r)
            if repo not in releases:
                releases[repo] = [x for x in gh_json(f"repos/{repo}/releases?per_page=20") if not x["draft"]]
            rel, asset = next(((x, a) for x in releases[repo] for a in x["assets"] if a["name"] == r["asset"] and a["state"] == "uploaded"), (None, None))
            if not asset:
                die(f"{name}: no release of {repo} has {r['asset']}")
            source, digest = f"https://github.com/{repo}/releases/tag/{rel['tag_name']}", asset.get("digest", "")
            if there and there.get("From-Digest") == digest and there.get("Revision", "1") == str(r.get("revision", 1)) and not names:
                print(f"{name}: {there['Version']} is the newest")
                continue
            f = OUT / "assets" / name
            f.unlink(missing_ok=True)
            fetch(repo, asset, f)
            data = f.read_bytes()
        else:
            iso = image_of(now)
            if now not in had:
                had[now] = image_versions(iso)
            if r["system"] not in had and not names:
                had[r["system"]] = image_versions(image_of(r["system"]))
            v = had[now].get(r["image"])
            if not v:
                die(f"{name}: build {now} has no {r['image']}")
            old = [x for x in (there and there["Version"], had.get(r["system"], {}).get(r["image"])) if x]
            if r.get("revision", 1) == 1 and not names and any(br.vercmp(v, x) <= 0 for x in old):
                print(f"{name}: {v} is the newest")
                continue
            data = from_image(r["image"], iso)
            source, digest = f"https://github.com/{OS_REPO}/releases/tag/build-{now}", "sha256:" + hashlib.sha256(data).hexdigest()
        mf, files = check(name, data)
        version = mf["version"] + (f"-{r['revision']}" if r.get("revision", 1) != 1 else "")
        changes = {**r.get("manifest", {}), **({"version": version} if version != mf["version"] else {})}
        if changes:
            files = {n: manifest_set(d.decode(), changes).encode() if n == "manifest" else d for n, d in files.items()}
            data = pack(list(files.items()))
            mf, files = check(name, data)
        if len(version) > 15:
            die(f"{name}: the version {version} is too long")
        if there and br.vercmp(version, there["Version"]) <= 0 and not keep_version:
            # (made again, with nothing new in it as far as its version says)
            print(f"{name}: {there['Version']} is published, and {version} is not newer (revision = N in packages/{name}.toml publishes it once more)")
            continue
        (pool / f"{name}_{version}.bpk").write_bytes(data)
        new.append({"name": name, "version": version, "system": r["system"], "source": source, "digest": digest, "revision": r.get("revision", 1), "test": r["test"],
                    "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
        print(f"{name}: {version} is new (from {source})")
    builds = sorted({n["system"] for n in new if n["system"] <= now} | ({now} if new else set()))
    (OUT / "NEW.json").write_text(json.dumps({"systems": builds, "packages": new}, indent=1) + "\n")
    for b in builds:
        image_of(b)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"new={len(new)}\nsystems={json.dumps(builds)}\n")




def state():
    """changes when there may be something new: the releases, the recipes, these programs"""
    h = hashlib.sha256()
    for repo in sorted({OS_REPO} | {source_repo(r) for r in recipes().values() if "asset" in r}):
        for r in gh_json(f"repos/{repo}/releases?per_page=5"):
            h.update(f"{repo} {r['tag_name']} {r['draft']} {sorted((a['name'], a['state'], a.get('digest')) for a in r['assets'])}\n".encode())
    for f in sorted([*(ROOT / "packages").glob("*.toml"), *(ROOT / "tools").glob("*.py"), *(ROOT / "published").glob("*.txt")]):
        h.update(f.name.encode() + b"\n" + f.read_bytes())
    print(h.hexdigest()[:32])


# ── the index ─────────────────────────────────────────────────────────

def stanza(data, system, filename, icon):
    p = OUT / "stanza.bpk"
    p.write_bytes(data)
    _, files = br.read_bpk(p)
    p.unlink()
    mf = br.manifest_of(files)
    kind = mf.get("type", "console")
    depends = ", ".join([x for x in (br.one_line(mf.get("depends", "")), f"banana-os (>= {system})") if x])
    if len(filename) >= 160 or len(depends) >= 128:
        die(f"{mf['name']}: its URL or its Depends is too long")
    has_icon = files.get("icon.png", b"")[:8] == b"\x89PNG\r\n\x1a\n"
    if has_icon:
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_bytes(files["icon.png"])
    return [("Package", mf["name"]), ("Version", mf["version"]), ("Title", br.one_line(mf["title"])), ("Type", kind), ("Category", br.one_line(mf.get("category", ""))),
            ("Description", br.one_line(mf["description"])), ("Author", br.one_line(mf["author"])), ("Depends", depends), ("Arch", " ".join(br.arches(files, kind))),
            ("Filename", filename), ("Size", str(len(data))), ("SHA256", hashlib.sha256(data).hexdigest()), ("Icon", f"icons/{icon.name}" if has_icon else "")]


def of_index(r):
    """what of a record Banana OS reads (its file where this repository is now)"""
    r = {**r, "Filename": re.sub(r"^https://github\.com/[^/]+/[^/]+/releases/", f"https://github.com/{HERE}/releases/", r["Filename"])}
    return [(k, v) for k, v in r.items() if k not in ("Published", "From", "From-Digest", "Revision")]


def load_new():
    new = json.loads((OUT / "NEW.json").read_text())["packages"]
    for n in new:
        n["file"] = OUT / "pool" / f"{n['name']}_{n['version']}.bpk"
        n["data"] = n["file"].read_bytes()
        if hashlib.sha256(n["data"]).hexdigest() != n["sha256"]:
            die(f"{n['file'].name} changed since it was tested")
    return new


def stage(url):
    d = OUT / "repo"
    shutil.rmtree(d, ignore_errors=True)
    (d / "pool").mkdir(parents=True)
    key, st = os.urandom(32), []
    new = load_new()
    for n in new:
        shutil.copyfile(n["file"], d / "pool" / n["file"].name)
        st.append(stanza(n["data"], n["system"], f"{url}/pool/{n['file'].name}", d / "icons" / f"{n['name']}_{n['version']}.png"))
    st += [of_index(r) for r in records() if (r["Package"], r["Version"]) not in {(n["name"], n["version"]) for n in new}]
    body, sig = br.sign_index(key, "test", st)
    (d / "Packages").write_bytes(body)
    (d / "Packages.sig").write_text(sig)
    (OUT / "repo.key").write_text(br.ed25519_public(key).hex() + "\n")


def publish():
    for n in load_new():
        name, version = n["name"], n["version"]
        tag, file = f"{name}-{version}", n["file"].name
        mf = br.manifest_of(br.read_bpk(n["file"])[1])
        notes = (f"{mf['title']} {version} for Banana OS (build {n['system']} or newer): `apt install {name}`, or the App Store.\n\n"
                 f"Made by {n['source']}" + (" - the sources of everything in it are in that release's `Banana_OS-sources.tar`.\n" if OS_REPO in n["source"] else " - its source code is there.\n") +
                 f"\nSHA-256: `{n['sha256']}`\n")
        if subprocess.run(["gh", "release", "view", tag, "--repo", HERE], capture_output=True).returncode:
            run("gh", "release", "create", tag, "--repo", HERE, "--title", f"{mf['title']} {version}", "--notes", notes, "--latest=false", n["file"])
        else:
            run("gh", "release", "upload", tag, "--repo", HERE, "--clobber", n["file"])      # (a run that ended halfway)
        a = next(a for a in gh_json(f"repos/{HERE}/releases/tags/{tag}")["assets"] if a["name"] == file)
        if a["size"] != n["size"] or a.get("digest", "sha256:" + n["sha256"]) != "sha256:" + n["sha256"]:
            die(f"{tag}: GitHub has something else than what was tested")
        st = stanza(n["data"], n["system"], a["browser_download_url"], ROOT / "icons" / f"{name}_{version}.png")
        st += [("Published", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())), ("From", n["source"]), ("From-Digest", n["digest"]), ("Revision", str(n["revision"]))]
        (ROOT / "published").mkdir(exist_ok=True)
        (ROOT / "published" / f"{name}_{version}.txt").write_text("".join(f"{k}: {v}\n" for k, v in st if v))
        print(f"published {tag}")


PAGE = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Banana OS packages</title>
<style>
:root { color-scheme: light dark; --line: #8884; --dim: #777; }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 46rem; margin: 3rem auto; padding: 0 1rem; }
h1 { font-size: 1.6rem; margin: 0 0 .5rem; }
code { font: .9em ui-monospace, monospace; }
ul { list-style: none; padding: 0; margin: 2rem 0; }
li { border-top: 1px solid var(--line); padding: .8rem 0; }
li b { font-size: 1.05rem; }
.v, footer { color: var(--dim); font-size: .9rem; }
p { margin: .2rem 0; }
footer { border-top: 1px solid var(--line); padding-top: 1rem; }
</style>
<h1>Banana OS packages</h1>
<p>The official package repository of <a href="https://github.com/%s">Banana OS</a>. The App Store shows them, and
<code>apt install NAME</code> installs one.</p>
<ul>
%s</ul>
<footer>%s. <a href="Packages">The signed index</a> &middot; <a href="https://github.com/%s">How these are made</a></footer>
</html>
"""


def site(d):
    d = Path(d)
    key = os.environ.get("SIGNING_KEY", "").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        die("$SIGNING_KEY is not a key")
    key = bytes.fromhex(key)
    pub = br.ed25519_public(key).hex()
    if pub not in (ROOT / "KEYS").read_text():
        die("the signing key is not one of those in KEYS")
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    rs = records()
    body, sig = br.sign_index(key, "Banana-Packages", [of_index(r) for r in rs])
    (d / "Packages").write_bytes(body)
    (d / "Packages.sig").write_text(sig)
    (d / "repo.pub").write_text(pub + "\n")
    if (ROOT / "icons").is_dir():
        shutil.copytree(ROOT / "icons", d / "icons")
    top = {r["Package"]: newest(r["Package"]) for r in rs}
    items = "".join(f'<li><b>{escape(r["Title"])}</b> <span class="v">{escape(r["Version"])} &middot; {int(r["Size"]) / 1e6:.1f} MB</span>'
                    f'<p>{escape(r["Description"])}</p><p><code>apt install {escape(n)}</code></p></li>\n' for n, r in sorted(top.items(), key=lambda x: x[1]["Title"].lower()))
    (d / "index.html").write_text(PAGE % (OS_REPO, items or "<li>None yet.</li>\n", time.strftime("Updated %Y-%m-%d", time.gmtime()), HERE))
    (d / ".nojekyll").write_text("")
    print(f"{len(rs)} packages, signed by {pub[:16]}...")


def main(a):
    if a[:1] == ["plan"]:
        plan([x for x in a[1:] if x != "--keep-version"], "--keep-version" in a)
    elif a[:1] == ["stage"] and len(a) == 2:
        stage(a[1])
    elif a == ["state"]:
        state()
    elif a == ["publish"]:
        publish()
    elif a[:1] == ["site"] and len(a) == 2:
        site(a[1])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
