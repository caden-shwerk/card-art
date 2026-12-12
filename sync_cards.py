#!/usr/bin/env python3
"""sync-cards: put my finished Cardwright card images on GitHub for TCG Arena.

  - reads the finished card PNGs from SOURCE (Cardwright's export folder)
  - skips every file listed in exclude.txt, and every card Cardwright marked
    as using a "copyrighted / personal only" clipping
  - copies new or changed cards into this folder, one sub-folder per deck,
    with clean web-safe names ("Atarka-World-Render.png", "-2" for a second version)
  - removes cards from GitHub that were added to exclude.txt later
  - commits and pushes, then writes card-links.txt here and on the Desktop

Run:  ./sync-cards            (or double-click "Sync Cards.command" on the Desktop)
      ./sync-cards --dry-run  (show what would happen, change nothing)
Only the Python standard library is used.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parent
HOME = Path.home()
SOURCE = HOME / "Downloads" / "ART" / "Completed Cards"
CARDWRIGHT_CARDS = HOME / "Documents" / "Cardwright Cards"   # deck folders live here
DESKTOP_LINKS = HOME / "Desktop" / "card-links.rtf"     # formatted copy for reading
OLD_DESKTOP_TXT = HOME / "Desktop" / "card-links.txt"
USER = "caden-shwerk"
REPO_NAME = "card-art"
BRANCH = "main"
RAW = f"https://raw.githubusercontent.com/{USER}/{REPO_NAME}/{BRANCH}"
GIT = "/usr/bin/git"
MANIFEST = REPO / "manifest.json"      # source file -> path in the repo (keeps names stable)
EXCLUDE = REPO / "exclude.txt"
LINKS = REPO / "card-links.txt"
CARD_SIZE = (900, 1260)
SKIP_FOLDERS = {"for sheets", "tests"}   # library folders that aren't decks


def say(msg: str = "") -> None:
    print(msg, flush=True)


def png_size(p: Path) -> tuple[int, int] | None:
    try:
        with open(p, "rb") as f:
            head = f.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        return struct.unpack(">II", head[16:24])
    except OSError:
        return None


def is_personal(p: Path) -> bool:
    """Cardwright marks exported cards that use a clipping flagged
    "copyrighted / personal only" (PNG text chunk Cardwright-Personal).
    Those never go to GitHub."""
    try:
        with open(p, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return False
            while True:
                head = f.read(8)
                if len(head) < 8:
                    return False
                n, kind = struct.unpack(">I4s", head)
                if kind in (b"IDAT", b"IEND"):
                    return False
                body = f.read(n)
                f.read(4)
                if kind in (b"tEXt", b"iTXt") and body.split(b"\0", 1)[0] == b"Cardwright-Personal":
                    return True
    except OSError:
        return False


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def web_safe(text: str) -> str:
    """'Gaea's Cradle' -> 'Gaeas-Cradle', 'Atarka, World Render' -> 'Atarka-World-Render'."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    t = t.replace("'", "").replace("’", "")
    t = re.sub(r"[^A-Za-z0-9]+", "-", t)
    return re.sub(r"-{2,}", "-", t).strip("-") or "card"


# ---------------------------------------------------------------- decks
def deck_folders() -> list[str]:
    try:
        return sorted(p.name for p in CARDWRIGHT_CARDS.iterdir()
                      if p.is_dir() and not p.name.startswith(".") and p.name.lower() not in SKIP_FOLDERS)
    except OSError:
        return []


def deck_for_key(key: str, decks: list[str]) -> str | None:
    """'borg' -> 'Borg', 'bello' -> 'Bello Brambles' (a deck folder starting with the word)."""
    k = key.strip().lower()
    if len(k) < 3:
        return None
    for d in decks:
        if d.lower() == k:
            return d
    for d in decks:
        if d.lower().split()[0] == k or d.lower().startswith(k):
            return d
    return None


def split_name(stem: str, decks: list[str]) -> tuple[str, str | None]:
    """'Ancient Tomb.borg' -> ('Ancient Tomb', 'Borg'); 'Anointed Procession - BORG' -> (.., 'Borg');
    'wordly tutor bello' -> ('wordly tutor', 'Bello Brambles'). Unknown suffixes stay in the name."""
    for pat in (r"^(.*\S)\.([A-Za-z][\w ]*)$", r"^(.*\S)\s+-\s+([A-Za-z][\w ]*)$", r"^(.*\S)\s+(\S+)$"):
        m = re.match(pat, stem)
        if m:
            d = deck_for_key(m.group(2), decks)
            if d:
                return m.group(1).strip(), d
    return stem.strip(), None


def strip_tags(name: str) -> str:
    """'Ancient Tomb.F.Marinus' -> 'Ancient Tomb'; style tags after dots are dropped."""
    while True:
        m = re.match(r"^(.*\S)\.([A-Za-z]\w*)$", name)
        if not m:
            return name.strip()
        name = m.group(1)


def library_index(decks: list[str]) -> dict[str, str]:
    """Card name -> deck folder, from the saved .cardwright files in each deck folder."""
    out: dict[str, str] = {}
    for d in decks:
        for c in sorted((CARDWRIGHT_CARDS / d).glob("*.cardwright")):
            name, _ = split_name(c.stem, decks)
            name = re.sub(r"\s+copy$", "", strip_tags(name), flags=re.I)
            out.setdefault(name.lower(), d)
    return out


def deck_from_library(name: str, index: dict[str, str]) -> str | None:
    """Exact name first, then a saved card whose name contains this one as whole words
    ('Sol Ring' -> 'Sol Ring spider and the fly'), then the other way round."""
    k = name.lower().strip()
    if k in index:
        return index[k]
    if len(k) < 5:
        return None
    word = lambda a, b: re.search(r"(^|\W)" + re.escape(a) + r"($|\W)", b) is not None
    for lib in sorted(index):
        if word(k, lib):
            return index[lib]
    for lib in sorted(index, key=len, reverse=True):
        if len(lib) >= 5 and word(lib, k):
            return index[lib]
    return None


def card_name_without_unknown_suffix(name: str, decks: list[str]) -> tuple[str, str | None]:
    """'Ancient Tomb.scorn' (no deck called scorn): name 'Ancient Tomb', tag 'scorn'."""
    m = re.match(r"^(.*\S)\.([A-Za-z]\w*)$", name)
    if m:
        return m.group(1), m.group(2)
    return name, None


# ---------------------------------------------------------------- exclude.txt
def read_excludes() -> set[str]:
    if not EXCLUDE.exists():
        return set()
    out = set()
    for line in EXCLUDE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line.lower())
    return out


def is_excluded(src: Path, ex: set[str]) -> bool:
    return src.name.lower() in ex or src.stem.lower() in ex


# ---------------------------------------------------------------- git
def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([GIT, *args], cwd=REPO, capture_output=True, text=True, check=check)


# ---------------------------------------------------------------- main
def plan() -> dict:
    """Work out where every source card goes. Names already given stay the same."""
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    decks = deck_folders()
    index = library_index(decks)
    ex = read_excludes()
    sources = sorted((p for p in SOURCE.glob("*") if p.is_file()), key=lambda p: (p.stat().st_mtime, p.name))
    skipped, cards = [], []
    def where(src: Path) -> tuple[str, str | None]:
        name, deck = split_name(src.stem, decks)
        name = strip_tags(name)                       # style tags (".rakham", ".giger") aren't part of the name
        if not deck:
            deck = deck_from_library(name, index)
        return name, deck

    # Cards placed in "cards" earlier move to their deck once one can be found for them.
    moved: dict[str, str] = {}                        # source name -> old path to take off GitHub
    for k, v in list(manifest.items()):
        if not v.get("deck") and (SOURCE / k).exists() and where(SOURCE / k)[1]:
            moved[k] = v["path"]
            del manifest[k]
    # Older versions whose file was deleted from the cards folder: a new version of the
    # same card in the same deck takes over that link, so links already in use show the new art.
    replaceable: dict[tuple[str, str], list[str]] = {}
    for k, v in manifest.items():
        if not (SOURCE / k).exists() and v.get("deck"):
            base = re.sub(r" \(\d+\)$", "", v["name"]).lower()
            replaceable.setdefault((v["deck"], base), []).append(k)
    for lst in replaceable.values():
        lst.sort(key=lambda k: int((re.search(r" \((\d+)\)$", manifest[k]["name"]) or [0, 1])[1]))
    taken = {v["path"] for v in manifest.values()}
    retired: list[str] = []                           # old manifest keys whose link was taken over
    for src in sources:
        if src.suffix.lower() != ".png":
            skipped.append((src.name, "not a PNG"))
            continue
        if png_size(src) != CARD_SIZE:
            skipped.append((src.name, "not a 900 × 1260 card"))
            continue
        excluded = is_excluded(src, ex) or is_personal(src)
        if src.name in manifest:
            entry = dict(manifest[src.name])
        else:
            name, deck = where(src)
            old = replaceable.get((deck or "", name.lower())) if deck and not excluded else None
            if old:
                k = old.pop(0)
                entry = dict(manifest[k])
                retired.append(k)
            else:
                folder = web_safe(deck) if deck else "cards"
                base = web_safe(name)
                n, path = 1, f"{folder}/{base}.png"
                while path in taken:
                    n += 1
                    path = f"{folder}/{base}-{n}.png"
                taken.add(path)
                entry = {"path": path, "name": name if n == 1 else f"{name} ({n})", "deck": deck or ""}
        cards.append({"src": src, "excluded": excluded, **entry})
    for k in retired:
        del manifest[k]
    in_use = {c["path"] for c in cards} | {v["path"] for v in manifest.values()}
    stale = sorted({p for p in moved.values() if p not in in_use})
    return {"cards": cards, "skipped": skipped, "manifest": manifest, "stale": stale}


def rtf_text(t: str) -> str:
    out = []
    for ch in t:
        if ch in "\\{}":
            out.append("\\" + ch)
        elif ord(ch) > 126:
            n = ord(ch)
            out.append(f"\\u{n if n < 32768 else n - 65536}?")
        else:
            out.append(ch)
    return "".join(out)


def links_rtf(groups: list[tuple[str, list[dict]]]) -> str:
    """Easy-to-read version: deck headings, underlined card names, blue clickable links, space between."""
    r = [r"{\rtf1\ansi\ansicpg1252\cocoartf2761",
         r"{\fonttbl\f0\fswiss\fcharset0 Helvetica;\f1\fswiss\fcharset0 Helvetica-Bold;}",
         r"{\colortbl;\red0\green0\blue0;\red0\green82\blue204;\red110\green110\blue110;}",
         r"\margl1080\margr1080\margt1080\margb1080\vieww14000\viewh16000",
         r"\pard\sa120\f1\fs40\cf0 My Card Links\par",
         r"\pard\sa360\f0\fs22\cf3 Click a link to see the card, or copy it into TCG Arena. Made by Sync Cards; don't edit this file.\par"]
    for deck, cards in groups:
        r.append(r"\pard\sb240\sa200\f1\fs32\cf0 " + rtf_text(deck) + r"\par")
        for e in cards:
            url = f"{RAW}/{e['path']}"
            r.append(r"\pard\sa40\f1\fs26\cf0\ul " + rtf_text(e["name"]) + r"\ulnone\par")
            r.append(r"\pard\sa280\f0\fs22{\field{\*\fldinst{HYPERLINK \"" + url + r"\"}}{\fldrslt \cf2\ul "
                     + rtf_text(url) + r"\ulnone\cf0}}\par")
    r.append("}")
    return "\n".join(r) + "\n"


def base_name(name: str) -> str:
    return re.sub(r" \(\d+\)$", "", name)


def with_labels(entries: list[dict]) -> list[dict]:
    """A card with more than one version in a deck is listed by its file name
    ("Ancient Tomb.scorn"), so each version can be told apart. Others keep the card name."""
    count: dict[tuple[str, str], int] = {}
    for e in entries:
        k = (e["deck"], base_name(e["name"]).lower())
        count[k] = count.get(k, 0) + 1
    out = []
    for e in entries:
        shared = count[(e["deck"], base_name(e["name"]).lower())] > 1
        label = Path(e["file"]).stem if shared and e.get("file") else e["name"]
        out.append({**e, "name": label})
    return out


def write_links(entries: list[dict]) -> str:
    entries = with_labels(entries)
    by_deck: dict[str, list[dict]] = {}
    for e in entries:
        by_deck.setdefault(e["deck"] or "Other cards", []).append(e)
    groups = [(d, sorted(by_deck[d], key=lambda e: e["name"].lower()))
              for d in sorted(by_deck, key=lambda d: (d == "Other cards", d.lower()))]
    lines = []
    for deck, cards in groups:
        lines += [f"# {deck}", ""]
        for e in cards:
            lines += [f"{e['name']}: {RAW}/{e['path']}", ""]
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    LINKS.write_text(text, encoding="utf-8")
    try:
        DESKTOP_LINKS.write_text(links_rtf(groups), encoding="ascii")
        if OLD_DESKTOP_TXT.exists():          # replaced by the formatted .rtf copy
            OLD_DESKTOP_TXT.unlink()
    except OSError:
        say("(Couldn't write card-links.rtf to the Desktop.)")
    return text


def main() -> int:
    dry = "--dry-run" in sys.argv
    if not SOURCE.is_dir():
        say(f"Can't find the card folder: {SOURCE}")
        return 1
    p = plan()
    manifest = p["manifest"]
    added, updated, removed, unchanged = [], [], [], 0
    keep = []
    for c in p["cards"]:
        dest = REPO / c["path"]
        if c["excluded"]:
            if dest.exists():
                removed.append(c)
                if not dry:
                    git("rm", "-q", "--cached", "--ignore-unmatch", c["path"], check=False)
                    dest.unlink(missing_ok=True)
            continue
        keep.append(c)
        if not dest.exists():
            added.append(c)
        elif sha(dest) != sha(c["src"]):
            updated.append(c)
        else:
            unchanged += 1
            continue
        if not dry:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(c["src"], dest)
    for path in p["stale"]:                           # moved into a deck folder
        if not dry:
            git("rm", "-q", "--cached", "--ignore-unmatch", path, check=False)
            (REPO / path).unlink(missing_ok=True)
    # cards whose source file is gone stay online (their links keep working)
    gone = [{**v, "file": k} for k, v in manifest.items() if not (SOURCE / k).exists() and (REPO / v["path"]).exists()]

    say(f"Cards folder: {SOURCE}")
    for name, why in p["skipped"]:
        say(f"  skipped {name} ({why})")
    for title, lst in (("New", added), ("Changed", updated), ("Taken off GitHub (in exclude.txt)", removed)):
        if lst:
            say(f"{title}:")
            for c in lst:
                say(f"  {c['src'].name}  ->  {c['path']}")
    ex_count = sum(1 for c in p["cards"] if c["excluded"])
    say(f"{len(keep)} cards online, {unchanged} unchanged, {ex_count} excluded.")
    if dry:
        say("Dry run: nothing was changed.")
        return 0

    new_manifest = {c["src"].name: {"path": c["path"], "name": c["name"], "deck": c["deck"]} for c in p["cards"]}
    for k, v in manifest.items():                     # remember cards whose source was deleted
        if k not in new_manifest and (REPO / v["path"]).exists():
            new_manifest[k] = v
    MANIFEST.write_text(json.dumps(new_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    online = [{**c, "file": c["src"].name} for c in keep] + gone
    write_links(online)
    if not EXCLUDE.exists():
        EXCLUDE.write_text("# One file name per line. These cards are never put on GitHub.\n", encoding="utf-8")

    git("add", "-A")
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        say("Everything was already up to date on GitHub.")
    else:
        parts = [f"{len(added)} new" if added else "", f"{len(updated)} changed" if updated else "",
                 f"{len(removed)} removed" if removed else ""]
        msg = "Sync cards: " + (", ".join(x for x in parts if x) or "update links")
        git("commit", "-q", "-m", msg)
        r = git("push", "-q", "origin", BRANCH, check=False)
        if r.returncode != 0:
            say("Couldn't upload to GitHub:\n" + (r.stderr or r.stdout).strip())
            say("Check your internet connection, then run sync-cards again.")
            return 2
        say("Uploaded to GitHub.")
    say(f"Links: {DESKTOP_LINKS}  (plain copy: {LINKS})")
    say("New images can take a minute or two to appear at their links.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
