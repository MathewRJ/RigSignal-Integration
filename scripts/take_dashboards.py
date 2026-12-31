#!/usr/bin/env python3
"""
Make the package's five dashboards from RigSignal's own five, and check them.

The files in kibana/dashboard/ are made by this program; nobody edits them by
hand. scripts/dashboards-source.json says what they were made from.

Make them from a commit of RigSignal (git reads the files out of that commit,
never out of a working tree):
    python3 scripts/take_dashboards.py --repo PATH --commit FULL_SHA
Make them from a folder, for a trial (the record then names no commit):
    python3 scripts/take_dashboards.py --tree DIR --provisional "TEXT"
Check the files against the record, and what is in them:
    python3 scripts/take_dashboards.py --check
Check them against a source as well (made anew in memory, nothing is written):
    python3 scripts/take_dashboards.py --check --repo PATH --commit FULL_SHA

Exit status: 0 green, 1 red, 2 stopped (the source or the call is not as
expected; nothing was written).

Needs Python 3 and git. PyYAML is used for one part only: to read which fields
the package knows. A field it does not know is listed, but is not red.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

NAMES = ("engine", "game-perf", "home", "software", "system-health")
REPOSITORY = "https://github.com/MathewRJ/RigSignal"
SOURCE_FILE = "dashboards/v0.3.1/rigsignal-{}.ndjson"
MADE_FILE = "kibana/dashboard/rigsignal-{}.json"
RECORD_FILE = "scripts/dashboards-source.json"

# How a dashboard links to another one: in a Links panel right under its text, as
# Kibana 9.4 stores one. Its targets are references of the dashboard, so they
# follow when Fleet gives the dashboards other ids in a further Kibana space. A
# link in the text can't do that: "/app/..." always leads to the default space, and
# "#/view/..." is no link there at all, Kibana shows it as plain text.
SOURCE_LINK = "/s/rigsignal/app/dashboards#/view/{}"
LINKS_HEIGHT = 2  # rows of the grid; what Kibana itself gives one row of links
# Same tab, same time. No filters: they are not the same in all five, and a filter
# on the game or the driver would leave Engine & Diagnostics empty.
LINK_OPTIONS = {"open_in_new_tab": False, "use_filters": False, "use_time_range": True}
# The last line of the source's Home: links to pages of Kibana itself, in a fixed
# space. The package leaves out this line, and only in exactly this wording.
STOCK_VIEWS = ("\n\n**Stock views:** [Hosts](/s/rigsignal/app/metrics/hosts)"
               " · [Alerts](/s/rigsignal/app/observability/alerts)"
               " · [SLOs](/s/rigsignal/app/slos) · Wi-Fi Health")

SOURCE_PREFIX = "rigsignal-pkg-"  # must never be in the package
IDS = {SOURCE_PREFIX + n: "rigsignal-" + n for n in NAMES}
SOURCE_TAGS = (SOURCE_PREFIX + "managed", SOURCE_PREFIX + "bundle")
SOURCE_DATA_VIEWS = (SOURCE_PREFIX + "metrics-session", SOURCE_PREFIX + "metrics-ebpf")
DATA_VIEW = "metrics-*"  # Fleet brings it

VERSION_FIELDS = ("coreMigrationVersion", "typeMigrationVersion")
KEPT_FIELDS = ("attributes", "coreMigrationVersion", "id", "references", "type",
               "typeMigrationVersion")
SERVER_FIELDS = ("accessControl", "created_at", "managed", "updated_at", "version")

TEXT_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")  # [words](target)
# The target of a link in a text, also in the forms "[name]: target" and "<scheme:...>"
TARGET = re.compile(r"\]\(\s*<?([^\s)>]*)|^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)"
                    r"|<([A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*)>", re.M)
LINKS = re.compile(r"""(?:https?://|/s/|/app/|\#/)[^\s)"'<>]*|(?<=\]\()[^)\s]*""")
# Data of RigSignal in every namespace: metrics-rigsignal.*, ...cpu*, ...cpu-*
EVERY_NAMESPACE = re.compile(r"(?:metrics|logs)-rigsignal\.(?:\*|\w+\*|(?:\*|\w+)-\*)")
ONE_NAMESPACE = re.compile(r"(?:metrics|logs)-rigsignal\.[\w.*]+-\w[\w.*-]*")
# Two names that can pick out one namespace. They are red below these keys, are
# listed for a look elsewhere, and mean nothing in a text for the reader.
NARROWING = re.compile(r"\b_index\b|data_stream\.namespace")
CONDITIONS = {"query", "filter", "filters", "searchSourceJSON", "controlGroupInput",
              "pinned_panels", "adHocDataViews"}
PROSE = {"title", "description", "content", "label"}


class Stop(Exception):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# --- reading the source -----------------------------------------------------

def from_commit(repo, commit):
    """The five files as they are in that commit."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")

    def git(*args):
        done = subprocess.run(["git", "-C", str(repo), "cat-file", *args],
                              capture_output=True, env=env)
        return done.stdout if done.returncode == 0 else None

    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Stop(f"--commit needs the full 40 characters of a commit, not {commit!r}")
    if (git("-t", commit) or b"").strip() != b"commit":
        raise Stop(f"{repo} has no commit {commit}")
    files = {}
    for name in NAMES:
        path = SOURCE_FILE.format(name)
        files[name] = git("blob", f"{commit}:{path}")
        if files[name] is None:
            raise Stop(f"commit {commit} has no file {path}")
    return files


def from_tree(tree):
    files = {}
    for name in NAMES:
        path = Path(tree) / SOURCE_FILE.format(name)
        if not path.is_file():
            raise Stop(f"there is no file {path}")
        files[name] = path.read_bytes()
    return files


# --- making the package's files ---------------------------------------------

def decode(attributes):
    """Fields that a package file holds as JSON; returns those that were text."""
    meta = attributes.get("kibanaSavedObjectMeta", {})
    were_text = []
    for holder, key in ((attributes, "panelsJSON"), (attributes, "optionsJSON"),
                        (attributes, "controlGroupInput"), (meta, "searchSourceJSON")):
        if isinstance(holder.get(key), str):
            holder[key] = json.loads(holder[key])
            were_text.append(key)
    return were_text


def move_links(name, attributes):
    """Takes the links out of the text, their words stay, and puts a Links panel
    right under it. Returns the references which that panel needs."""
    where = SOURCE_FILE.format(name)
    targets = {SOURCE_LINK.format(old): new for old, new in IDS.items()}
    panels = attributes["panelsJSON"]
    found = [p for p in panels if TEXT_LINK.search(p["embeddableConfig"].get("content", ""))]
    if len(found) != 1:
        raise Stop(f"{where}: {len(found)} texts with links, not one")
    text, grid = found[0], found[0]["gridData"]
    if grid.get("sectionId") or (grid["x"], grid["w"]) != (0, 48):
        raise Stop(f"{where}: the text with the links does not stand alone in its row")

    def ident(*words):  # always the same, and it holds no id of a dashboard
        return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join((REPOSITORY, name, *words))))

    links, references, panel = [], [], ident("links")

    def one_link(match):
        if match[2] not in targets:
            raise Stop(f"{where}: unknown link {match[2]}")
        ref = f"link_{ident('links', targets[match[2]])}_dashboard"
        links.append({"type": "dashboardLink", "label": match[1], "destinationRefName": ref,
                      "options": dict(LINK_OPTIONS)})
        # Kibana finds the references of a panel by the panel's id before the ":".
        references.append({"id": targets[match[2]], "name": f"{panel}:{ref}", "type": "dashboard"})
        return match[1]

    config = text["embeddableConfig"]
    config["content"] = TEXT_LINK.sub(one_link, config["content"])
    below = grid["y"] + grid["h"]
    # What stands in a section is counted from the section's own top.
    for item in panels + attributes.get("sections", []):
        place = item["gridData"]
        if not place.get("sectionId") and place["y"] >= below:
            place["y"] += LINKS_HEIGHT
    panels.insert(panels.index(text) + 1, {
        "embeddableConfig": {"layout": "horizontal", "links": links},
        "gridData": {"h": LINKS_HEIGHT, "i": panel, "w": 48, "x": 0, "y": below},
        "panelIndex": panel, "type": "links"})
    return references


def make(name, source):
    """The bytes of one package file, from the bytes of one source file."""
    where = SOURCE_FILE.format(name)

    try:
        objects = [json.loads(line) for line in source.decode().split("\n") if line.strip()]
    except ValueError as error:
        raise Stop(f"{where}: not NDJSON: {error}")

    dashboards = []
    for item in objects:
        kind, ident = item.get("type"), item.get("id")
        if kind == "dashboard":
            if IDS.get(ident) != "rigsignal-" + name:
                raise Stop(f"{where}: unknown id {ident} of a dashboard")
            dashboards.append(item)
        elif kind == "tag":
            if ident not in SOURCE_TAGS:
                raise Stop(f"{where}: unknown id {ident} of a tag")
        elif kind == "index-pattern":
            title = item.get("attributes", {}).get("title", "")
            if ident not in SOURCE_DATA_VIEWS or not EVERY_NAMESPACE.fullmatch(title):
                raise Stop(f"{where}: unknown data view {ident} ({title})")
        else:
            raise Stop(f"{where}: unknown object type {kind} ({ident})")
    if len(dashboards) != 1:
        raise Stop(f"{where}: {len(dashboards)} dashboards, not one")

    dashboard = dashboards[0]
    for field in dashboard:
        if field not in KEPT_FIELDS + SERVER_FIELDS:
            raise Stop(f"{where}: unknown field {field} of the dashboard")

    references = []
    for ref in dashboard["references"]:
        if ref["type"] == "index-pattern" and ref["id"] in SOURCE_DATA_VIEWS:
            references.append({**ref, "id": DATA_VIEW})
        elif not (ref["type"] == "tag" and ref["id"] in SOURCE_TAGS):
            raise Stop(f"{where}: unknown reference to {ref['type']} {ref['id']}")

    decode(dashboard["attributes"])
    if name == "home":
        texts = [p["embeddableConfig"] for p in dashboard["attributes"]["panelsJSON"]
                 if p["embeddableConfig"].get("content", "").endswith(STOCK_VIEWS)]
        if len(texts) != 1:
            raise Stop(f'{where}: the line "Stock views" is not there in the known wording')
        texts[0]["content"] = texts[0]["content"][:-len(STOCK_VIEWS)]
    references += move_links(name, dashboard["attributes"])
    for _, text in strings(dashboard["attributes"]):
        if LINKS.search(text):
            raise Stop(f"{where}: unknown link {LINKS.search(text)[0]}")
    made = {k: dashboard[k] for k in KEPT_FIELDS if k in dashboard}
    made["id"] = IDS[dashboard["id"]]
    made["references"] = references
    text = json.dumps(made, indent=2, ensure_ascii=False) + "\n"
    left = re.search(re.escape(SOURCE_PREFIX) + r"[\w-]*", text)
    if left:
        raise Stop(f"{where}: unknown use of the id {left[0]}")
    return text.encode()


# --- the package's own check: what is in the files ----------------------------

def strings(value, keys=()):
    """(the keys above it, text) of every text in a JSON value; a key comes as a
    text too, below "key"."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield (*keys, "key"), k
            yield from strings(v, (*keys, k))
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, keys)
    elif isinstance(value, str):
        yield keys, value


def dicts(value):
    if isinstance(value, dict):
        yield value
    for v in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from dicts(v)


def known_fields(package):
    """{data stream: its fields}, or None without PyYAML."""
    try:
        import yaml
    except ImportError:
        return None

    def flat(fields, prefix=""):
        for field in fields or ():
            if "fields" in field:
                yield from flat(field["fields"], prefix + field["name"] + ".")
            else:
                yield prefix + field["name"]

    known = {}
    for folder in sorted((package / "data_stream").iterdir()):
        kind = yaml.safe_load((folder / "manifest.yml").read_bytes())["type"]
        known[f"{kind}-rigsignal.{folder.name}"] = {
            name for file in sorted((folder / "fields").glob("*.yml"))
            for name in flat(yaml.safe_load(file.read_bytes()))}
    return known


TOKEN = re.compile(r'''"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|`[^`]*`|\?\w+'''
                   r'''|\d[\w.]*|[@A-Za-z_][\w@.]*|[=!<>]=|\S''', re.S)
WORDS = set("WHERE STATS BY EVAL SORT LIMIT KEEP DROP RENAME AS AND OR NOT IN IS NULL "
            "LIKE RLIKE ASC DESC NULLS FIRST LAST TRUE FALSE".split())


def split_query(query):
    """An ES|QL query as (what it reads, the names that it does not make itself)."""
    query = re.sub(r"(?i)^(\s*SET\s[^;]*;)+", "", query)
    start = re.match(r"(?i)\s*(?:FROM|TS)\s+([^|]*)", query)
    if not start:
        return [], set()
    sources = re.split(r"(?i)\sMETADATA\s", start[1])[0].split(",")
    rest = query[start.end():]
    found = [m for m in TOKEN.finditer(rest) if not m[0].startswith(('"', "//", "/*", "?"))]
    tokens = [m[0] for m in found]
    made, making, used = set(), "", set()  # a name is made when its expression ends
    for match, before, token, after in zip(found, ["", *tokens], tokens, [*tokens[1:], ""]):
        name = token.strip("`")
        if token == "|":
            made.add(making)
        elif not re.match(r"[`@A-Za-z_]", token):
            continue
        elif after == "=" or before.upper() == "AS":
            made.add(making)
            making = name
        elif token.startswith("`") and re.search(r"[^\w.@]", name):
            # A name like `BUCKET(@timestamp, 1 hour)`: the query makes it by
            # having that expression without a name, further up.
            if name not in made and name not in re.sub(
                    r"`[^`]*`", "", rest[:match.start()]):
                used.add(name)
        elif after != "(" and token.upper() not in WORDS and not before[:1].isdigit():
            used.update({name} - made)
    return [s.strip() for s in sources], used


def in_where(query, name):
    """Is the name in a WHERE of an ES|QL query? That ends at the next |, BY or comma."""
    inside, depth, start = False, 0, 0  # a comma in brackets doesn't end it
    for token in TOKEN.findall(query):
        depth += (token == "(") - (token == ")")
        if token.upper() in ("WHERE", "BY", "|") or token == "," and depth == start:
            inside, start = token.upper() == "WHERE", depth
        elif inside and name in token and not token.startswith(("//", "/*")):
            return True
    return False


def allowed_in_a_text(target):
    """The package's own rule, narrower than Kibana's: a text may hold a whole http or
    https address with a host, or a mailto, and no other link. A way to another
    dashboard belongs into the Links panel."""
    try:
        parts = urlsplit(target)
        return bool(parts.hostname if parts.scheme in ("http", "https") else
                    parts.scheme == "mailto" and parts.path)
    except ValueError:
        return False


def check_links_panel(panel, references):
    """The faults of one Links panel."""
    links = panel["embeddableConfig"].get("links")
    if not links:
        return ["a Links panel that holds no links"]
    red = []
    for link in links:
        ref = f"{panel.get('panelIndex')}:{link.get('destinationRefName')}"
        ids = [r.get("id") for r in references
               if (r.get("type"), r.get("name")) == ("dashboard", ref)]
        if link.get("type") != "dashboardLink" or len(ids) != 1:
            red.append(f"the link {link.get('label')} has not exactly one reference to a dashboard")
        elif ids[0] not in IDS.values():
            red.append(f"the link {link.get('label')} leads to {ids[0]}, none of the five")
    return red


def panel_title(panel):
    config = panel.get("embeddableConfig", {})
    title = (panel.get("title") or config.get("title")
             or config.get("attributes", {}).get("title"))
    kind = config.get("attributes", {}).get("visualizationType") or panel.get("type")
    return title or f"(no title, {kind} {str(panel.get('panelIndex'))[:8]})"


def check_content(file, name, data, known):
    """(red lines, lines to look at, number of inner names with a namespace)"""
    red, look, labels = [], [], 0
    try:
        doc = json.loads(data)
        attributes = doc["attributes"]
        for key in decode(attributes):
            red.append(f"{file}: {key} is text, not JSON")
        parts = [(panel_title(p), p) for p in attributes["panelsJSON"]]
        group = attributes.get("controlGroupInput", {})
        group["panelsJSON"] = lists = json.loads(group.get("panelsJSON", "{}"))
        pinned = attributes.get("pinned_panels", {}).get("panels", {})
        pinned_refs = {str(p["config"].get("dataViewRefName")) for p in pinned.values()}
        panels = [p for p in attributes["panelsJSON"] if p.get("type") == "links"]
        for p in panels:
            red += [f"{file}: {panel_title(p)}: {fault}"
                    for fault in check_links_panel(p, doc.get("references") or ())]
        link_refs = {("dashboard", f"{p.get('panelIndex')}:{link.get('destinationRefName')}")
                     for p in panels for link in p["embeddableConfig"].get("links") or ()}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return [f"{file}: not a dashboard of a package: {error!r}"], [], 0
    parts.append(("(the dashboard itself)", {
        **doc, "attributes": {k: v for k, v in attributes.items() if k != "panelsJSON"}}))

    if (doc.get("type"), doc.get("id")) != ("dashboard", "rigsignal-" + name):
        red.append(f"{file}: holds {doc.get('type')} {doc.get('id')}, "
                   f"not dashboard rigsignal-{name}")
    for key in doc:
        if key not in KEPT_FIELDS:
            red.append(f"{file}: field {key} does not belong into a package")
    for key in VERSION_FIELDS:
        if not doc.get(key):
            red.append(f"{file}: {key} is missing")

    # Each drop-down list finds its data view by the name of a reference.
    names = [ref.get("name") for ref in doc.get("references") or ()
             if (ref.get("type"), ref.get("id")) == ("index-pattern", DATA_VIEW)]
    for ref in sorted({f"controlGroup_{i}:optionsListDataView" for i in lists}
                      | {f"{i}:optionsListDataView" for i in pinned} | pinned_refs):
        if names.count(ref) != 1:
            red.append(f"{file}: a drop-down list has not exactly one reference {ref} "
                       f"to {DATA_VIEW}")

    for title, part in parts:
        say = f"{file}: {title}: "
        namespaces, fields = set(), set()
        for keys, text in strings(part):
            key = keys[-1]
            for ident in re.findall(re.escape(SOURCE_PREFIX) + r"[\w-]*", text):
                red.append(say + f"id {ident} of RigSignal's own set")
            if "Stock views" in text:
                red.append(say + 'the line "Stock views" does not belong into the package')
            for word in NARROWING.findall(text):
                if key == "esql":
                    narrows = word == "_index" or in_where(text, word)
                else:
                    narrows = not CONDITIONS.isdisjoint(keys)
                if narrows and word == "_index":
                    red.append(say + "_index in a query or filter can pick out one namespace")
                elif narrows:
                    namespaces.add(word)
                elif key not in PROSE:
                    look.append(f"LOOK {say}{word} outside a condition: does it pick out "
                                "one namespace?")
            targets = {a or b or c for a, b, c in TARGET.findall(text)} if key == "content" else ()
            for link in sorted({x.strip("<>") for x in LINKS.findall(text)}.union(targets)):
                if key == "content" and allowed_in_a_text(link):
                    continue
                if re.search(r"/s/\w", link):
                    red.append(say + f"link {link} names a fixed space")
                elif "/app/" in link:
                    red.append(say + f"link {link} with /app/ leaves the reader's space")
                elif link in targets:
                    red.append(say + f"link {link}: by this package's own rule a text holds only "
                               "whole http, https and mailto addresses")
                else:
                    red.append(say + f"link {link} leads to none of the five")
            if key in ("key", "id", "index"):
                # Names of data views inside a panel; what a view reads is its title.
                labels += key == "key" and "-default" in text
            else:
                namespaces.update(ONE_NAMESPACE.findall(text))
            if key == "esql":
                sources, names = split_query(text)
                if not sources:
                    red.append(say + "a query without a FROM that this check can read")
                for source in sources:
                    if not EVERY_NAMESPACE.fullmatch(source) and not ONE_NAMESPACE.search(source):
                        red.append(say + f"a query reads {source}, not RigSignal's data")
                fields.update((field, tuple(sources)) for field in names)
        for item in dicts(part):
            for ref in item.get("references") or ():
                if ((ref.get("type"), ref.get("id")) != ("index-pattern", DATA_VIEW)
                        and (ref.get("type"), ref.get("name")) not in link_refs):
                    red.append(say + f"reference to {ref.get('type')} {ref.get('id')}")
            views = item.get("adHocDataViews") or {}
            for ref in item.get("internalReferences") or ():
                if ref.get("id") not in views:
                    red.append(say + f"inner reference to unknown data view {ref.get('id')}")
            for view in views.values():
                for source in str(view.get("title")).split(","):
                    if not EVERY_NAMESPACE.fullmatch(source) and not ONE_NAMESPACE.search(source):
                        red.append(say + f"a data view reads {source}, not RigSignal's data")
            # The drop-down lists; "columnId" marks a column of a panel instead.
            field = item.get("fieldName") or item.get("field_name")
            if field and "columnId" not in item:
                fields.add((field, (DATA_VIEW,)))
        if namespaces:
            red.append(say + "a fixed namespace: " + ", ".join(sorted(namespaces)))
        for field, sources in sorted(fields):
            homes = [s for s, names in (known or {}).items() if field in names]
            if known is not None and not any(
                    fnmatch.fnmatchcase(h + "-default", s) for h in homes for s in sources):
                look.append("UNKNOWN FIELD " + say + field + (
                    f" (only in {', '.join(homes)})" if homes else " (nowhere in the package)"))
    return list(dict.fromkeys(red)), list(dict.fromkeys(look)), labels


def check_all(package, files):
    """Prints what stands in the files; returns the red lines."""
    red, known, labels = [], known_fields(package), 0
    if known is None:
        red.append("the fields were not checked: PyYAML is missing")
    for name, data in files.items():
        lines, look, inner = check_content(MADE_FILE.format(name), name, data, known)
        red += lines
        labels += inner
        for line in look:
            print(line)
    if labels:
        print(f'note: {labels} data views inside panels still have "-default" in their inner '
              "name; it is a name only, a view reads what its title says")
    return red


# --- the files on disk and the record ------------------------------------------

def record_of(sources, made, commit, provisional):
    return {
        "repository": REPOSITORY,
        "commit": commit,
        "provisional": provisional,
        "sources": {SOURCE_FILE.format(n): sha256(d) for n, d in sources.items()},
        "made": {MADE_FILE.format(n): sha256(d) for n, d in made.items()},
    }


def check_disk(package, fresh, fresh_record):
    """Holds the files against the record and, if given, against a source."""
    red, files = [], {}
    try:
        record = json.loads((package / RECORD_FILE).read_bytes())
        made = {MADE_FILE.format(n): record["made"][MADE_FILE.format(n)] for n in NAMES}
        if record["repository"] != REPOSITORY:
            red.append(f"{RECORD_FILE}: repository is not {REPOSITORY}")
        for key, file in (("sources", SOURCE_FILE), ("made", MADE_FILE)):
            if set(record[key]) != {file.format(n) for n in NAMES}:
                red.append(f"{RECORD_FILE}: {key} is not a list of the five files")
        if bool(record["provisional"]) == bool(re.fullmatch("[0-9a-f]{40}", record["commit"] or "")):
            red.append(f"{RECORD_FILE}: needs either a commit or a provisional text")
        elif record["provisional"]:
            print("PROVISIONAL: the record names no commit of RigSignal, only: "
                  + record["provisional"])
        else:
            print("the record names commit", record["commit"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        record, made = {}, {}
        red.append(f"{RECORD_FILE}: missing or unreadable: {error!r}")

    for name in NAMES:
        file = MADE_FILE.format(name)
        if not (package / file).is_file():
            red.append(f"{file}: missing")
            continue
        files[name] = data = (package / file).read_bytes()
        if made and sha256(data) != made[file]:
            red.append(f"{file}: not the file that was made: its sum differs from the record")
        if fresh and data != fresh[name]:
            red.append(f"{file}: differs from what this source makes")
    for path in sorted((package / "kibana/dashboard").glob("*")):
        if path.name not in {Path(MADE_FILE.format(n)).name for n in NAMES}:
            red.append(f"kibana/dashboard/{path.name}: not one of the five")
    if fresh and record:
        for key in ("repository", "commit", "sources", "made"):
            if record.get(key) != fresh_record[key]:
                red.append(f"{RECORD_FILE}: {key} differs from this source")
    return red + check_all(package, files)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", help="a git repository of RigSignal")
    parser.add_argument("--commit", help="the commit to read, all 40 characters")
    parser.add_argument("--tree", help="a folder with RigSignal's files, for a trial")
    parser.add_argument("--provisional", metavar="TEXT", help="what the folder holds")
    parser.add_argument("--check", action="store_true", help="write nothing, compare")
    parser.add_argument("--package", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="the package's folder (default: the one this program is in)")
    args = parser.parse_args(argv)
    real, trial = (args.repo, args.commit), (args.tree, args.provisional)

    try:
        if any(real) and any(trial):
            raise Stop("--repo/--commit and --tree/--provisional exclude each other")
        if any(real) and not all(real) or any(trial) and not all(trial):
            raise Stop("--repo needs --commit, --tree needs --provisional, and the reverse")
        if not any(real + trial) and not args.check:
            raise Stop("no source given; --check alone checks the files that are there")
        fresh = record = None
        if any(real + trial):
            sources = from_commit(*real) if any(real) else from_tree(args.tree)
            try:
                fresh = {n: make(n, sources[n]) for n in NAMES}
            except (KeyError, TypeError, AttributeError, ValueError) as error:
                raise Stop(f"a source file has another shape than expected: {error!r}")
            record = record_of(sources, fresh, args.commit, args.provisional)
    except Stop as stop:
        print("STOP", stop, file=sys.stderr)
        return 2

    if args.check:
        red = check_disk(args.package, fresh, record)
    else:
        red = check_all(args.package, fresh)
    for line in red:
        print("RED", line)
    if red:
        print(f"red: {len(red)}" + ("" if args.check else "; nothing was written"))
        return 1
    if not args.check:
        for name in NAMES:
            (args.package / MADE_FILE.format(name)).write_bytes(fresh[name])
        (args.package / RECORD_FILE).write_bytes(
            (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode())
        print("written: the five dashboards and", RECORD_FILE,
              "(PROVISIONAL)" if args.provisional else "")
    print("green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
