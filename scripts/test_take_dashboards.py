#!/usr/bin/env python3
"""
Tests of take_dashboards.py: healthy runs, then planted faults.

    python3 scripts/test_take_dashboards.py

Everything happens in new folders below the temporary folder (set TMPDIR to
choose it), with small sources made here and a small package around them. The
folders are left there. One test makes a git repository of its own in there.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import take_dashboards as td  # noqa: E402

BASE = Path(tempfile.mkdtemp(prefix="take-dashboards-"))
QUERY = ("FROM metrics-rigsignal.cpu*\n| STATS `CPU %` = AVG(rigsignal.cpu.load) "
         "BY BUCKET(@timestamp, 5 minute)\n| SORT `BUCKET(@timestamp, 5 minute)` ASC")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def source_objects(name, link="home", query=QUERY):
    """One source file as RigSignal exports it: two tags, a data view, a dashboard."""
    server = {"managed": True, "version": "WzEsMV0=", "created_at": "2026-07-17T08:26:53.574Z",
              "updated_at": "2026-07-17T08:26:53.574Z", "coreMigrationVersion": "8.8.0"}
    view = "rigsignal-pkg-metrics-session"
    title = "metrics-rigsignal.cpu*"
    text = f"## Größe\n**[Other](/s/rigsignal/app/dashboards#/view/rigsignal-pkg-{link})**"
    if name == "home":
        text += td.STOCK_VIEWS
    panels = [
        {"embeddableConfig": {"content": text}, "panelIndex": "aaaaaaaa-1", "type": "markdown",
         "gridData": {"h": 5, "i": "aaaaaaaa-1", "w": 48, "x": 0, "y": 0}},
        {"embeddableConfig": {"attributes": {
            "references": [], "visualizationType": "lnsXY", "state": {
                "adHocDataViews": {"v1": {"id": "v1", "title": title, "name": title}},
                "internalReferences": [{"id": "v1", "name": "layer", "type": "index-pattern"}],
                "query": {"esql": query}}}},
         "gridData": {"h": 9, "i": "bbbbbbbb-2", "w": 24, "x": 0, "y": 5},
         "panelIndex": "bbbbbbbb-2", "title": "CPU load", "type": "vis"},
        {"embeddableConfig": {}, "panelIndex": "cccccccc-3", "title": "In a section", "type": "vis",
         "gridData": {"h": 9, "i": "cccccccc-3", "sectionId": "s1", "w": 24, "x": 0, "y": 7}}]
    controls = {"c1": {"explicitInput": {"fieldName": "rigsignal.game.name"}, "order": 0}}
    return [
        {"type": "tag", "id": "rigsignal-pkg-managed", "attributes": {}, "references": [], **server},
        {"type": "tag", "id": "rigsignal-pkg-bundle", "attributes": {}, "references": [], **server},
        {"type": "index-pattern", "id": view, "references": [], **server,
         "attributes": {"title": "metrics-rigsignal.session*"}},
        {"type": "dashboard", "id": "rigsignal-pkg-" + name, **server,
         "typeMigrationVersion": "10.3.0", "accessControl": {"owner": "u_1"},
         "attributes": {
             "title": "RigSignal: " + name,
             "controlGroupInput": {"panelsJSON": dump(controls)},
             "kibanaSavedObjectMeta": {"searchSourceJSON": dump({"filter": []})},
             "optionsJSON": dump({"useMargins": True}),
             "panelsJSON": dump(panels),
             "sections": [{"title": "One", "gridData": {"i": "s1", "y": 14}}]},
         "references": [
             {"id": view, "name": "controlGroup_c1:optionsListDataView", "type": "index-pattern"},
             {"id": "rigsignal-pkg-managed", "name": "t1", "type": "tag"},
             {"id": "rigsignal-pkg-bundle", "name": "t2", "type": "tag"}]}]


def write_source(tree, name, objects):
    path = tree / td.SOURCE_FILE.format(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("".join(dump(o) + "\n" for o in objects).encode())


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        status = td.main([str(a) for a in args])
    return status, out.getvalue()


class TakeDashboards(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp(dir=BASE))
        self.tree, self.package = folder / "source", folder / "package"
        for name in td.NAMES:
            write_source(self.tree, name, source_objects(name))
        stream = self.package / "data_stream/cpu"
        (stream / "fields").mkdir(parents=True)
        (stream / "manifest.yml").write_text("type: metrics\n")
        (stream / "fields/fields.yml").write_text(
            '- name: "@timestamp"\n- name: rigsignal\n  type: group\n  fields:\n'
            "    - name: cpu.load\n    - name: game.name\n")
        (self.package / "kibana/dashboard").mkdir(parents=True)
        (self.package / "scripts").mkdir()
        self.trial = ("--tree", self.tree, "--provisional", "a trial")

    def do(self, *args):
        return run("--package", self.package, *args)

    def make(self):
        status, out = self.do(*self.trial)
        self.assertEqual(status, 0, out)

    def expect(self, status, reason, *args):
        got, out = self.do(*args)
        self.assertEqual(got, status, out)
        self.assertIn(reason, out)

    def made(self, name):
        return self.package / td.MADE_FILE.format(name)

    def bytes_now(self):
        return {str(p.relative_to(self.package)): p.read_bytes()
                for p in sorted(self.package.rglob("*")) if p.is_file()}

    def change_made(self, name, change):
        """Changes one made file and its sum, so that only its content is wrong."""
        doc = json.loads(self.made(name).read_bytes())
        change(doc)
        data = (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode()
        self.made(name).write_bytes(data)
        path = self.package / td.RECORD_FILE
        record = json.loads(path.read_bytes())
        record["made"][td.MADE_FILE.format(name)] = td.sha256(data)
        path.write_text(json.dumps(record))

    def change_source(self, name, change):
        objects = source_objects(name)
        change(objects)
        write_source(self.tree, name, objects)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.run(
            ["git", "-C", str(self.tree), "-c", "user.name=test", "-c", "user.email=test@invalid",
             *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    # --- healthy ---

    def test_five_healthy_runs_give_the_same_bytes(self):
        self.make()
        first = self.bytes_now()
        for _ in range(4):
            self.make()
            self.assertEqual(self.bytes_now(), first)
            self.expect(0, "PROVISIONAL", "--check")
            self.expect(0, "green", "--check", *self.trial)
        self.assertEqual(self.bytes_now(), first)

    def test_what_a_made_file_holds(self):
        self.make()
        text = self.made("home").read_text(encoding="utf-8")
        doc = json.loads(text)
        self.assertEqual(list(doc), list(td.KEPT_FIELDS))
        self.assertEqual(doc["id"], "rigsignal-home")
        self.assertEqual([r["id"] for r in doc["references"]], ["metrics-*", "rigsignal-home"])
        panels = doc["attributes"]["panelsJSON"]
        self.assertEqual(panels[0]["embeddableConfig"]["content"],
                         "## Größe\n**Other**")
        self.assertEqual(panels[2]["embeddableConfig"]["attributes"]["state"]["query"]["esql"], QUERY)
        self.assertIn("Größe", text)
        self.assertTrue(text.startswith('{\n  "attributes"') and text.endswith("}\n"))

    def test_the_links_stand_in_a_panel_under_the_text(self):
        def two_links(objects):
            panels = json.loads(objects[3]["attributes"]["panelsJSON"])
            panels[0]["embeddableConfig"]["content"] = " or ".join(
                f"[{words}]({td.SOURCE_LINK.format('rigsignal-pkg-' + to)})"
                for words, to in (("System Health", "system-health"), ("Engine & D", "engine")))
            objects[3]["attributes"]["panelsJSON"] = dump(panels)
        self.change_source("software", two_links)
        self.make()
        doc = json.loads(self.made("software").read_bytes())
        text, links, *others = doc["attributes"]["panelsJSON"]
        self.assertEqual(text["embeddableConfig"]["content"], "System Health or Engine & D")
        self.assertEqual((links["type"], links["embeddableConfig"]["layout"]), ("links", "horizontal"))
        self.assertEqual(links["gridData"], {
            "h": 2, "i": links["panelIndex"], "w": 48, "x": 0, "y": 5})
        targets = {r["name"]: r["id"] for r in doc["references"] if r["type"] == "dashboard"}
        self.assertEqual(
            [(x["type"], x["label"], targets[f"{links['panelIndex']}:{x['destinationRefName']}"],
              x["options"]) for x in links["embeddableConfig"]["links"]],
            [("dashboardLink", words, to, {
                "open_in_new_tab": False, "use_filters": False, "use_time_range": True})
             for words, to in (("System Health", "rigsignal-system-health"),
                               ("Engine & D", "rigsignal-engine"))])
        self.assertEqual(len(targets), 2)
        # Fleet replaces the ids of the dashboards wherever they stand: not in a name.
        self.assertNotIn("rigsignal-", dump([links, list(targets)]))
        # Everything below moves down, what stands in a section moves with the section.
        self.assertEqual([p["gridData"]["y"] for p in others], [7, 7])
        self.assertEqual(doc["attributes"]["sections"][0]["gridData"]["y"], 16)

    def test_unknown_field_is_listed_with_panel_and_is_not_red(self):
        write_source(self.tree, "home", source_objects(
            "home", query="FROM metrics-rigsignal.cpu* | KEEP rigsignal.cpu.gone, host.name"))
        for args in (self.trial, ("--check",)):
            status, out = self.do(*args)
            self.assertEqual(status, 0, out)
            listed = [line for line in out.splitlines() if line.startswith("UNKNOWN FIELD")]
            self.assertEqual(len(listed), 2, out)
            self.assertIn("rigsignal-home.json: CPU load: rigsignal.cpu.gone", out)

    def test_names_a_query_makes_itself(self):
        query = ('SET unmapped_fields="nullify";\nFROM metrics-rigsignal.cpu*, logs-rigsignal.*\n'
                 '| EVAL a = COALESCE(x.y, 2.5 * 10), b = "text.not | field"\n'
                 "| STATS c = AVG(a) WHERE a >= ?_tstart BY BUCKET(@timestamp, 1 hour), d.e\n"
                 "| RENAME d.e AS `D e` | SORT `BUCKET(@timestamp, 1 hour)` DESC NULLS LAST, `q`")
        self.assertEqual(td.split_query(query), (
            ["metrics-rigsignal.cpu*", "logs-rigsignal.*"], {"x.y", "@timestamp", "d.e", "q"}))

    def test_a_name_counts_only_after_the_query_made_it(self):
        for query, fields in (
                ("WHERE late > 1 | EVAL late = 2 | KEEP late", {"late"}),
                ("EVAL own = own + 1", {"own"}),
                ("SORT `ABS(x.y)` | EVAL ABS(x.y)", {"ABS(x.y)", "x.y"}),
                ("EVAL a = 1, b = a | STATS c = MAX(b) BY d = a | SORT c, d", set())):
            self.assertEqual(td.split_query("FROM metrics-rigsignal.* | " + query)[1], fields)
        write_source(self.tree, "home", source_objects(
            "home", query="FROM metrics-rigsignal.cpu* | WHERE late > 1 | EVAL late = 2"))
        self.expect(0, "UNKNOWN FIELD kibana/dashboard/rigsignal-home.json: CPU load: late",
                    *self.trial)

    def test_quoted_name_inside_its_own_first_assignment(self):
        for query, fields in (
                ("EVAL `F s` = COALESCE(`F s`, 0) | KEEP `F s`", {"F s"}),
                ("EVAL `F s` = 1 | EVAL `F s` = `F s` + 1", set()),
                ("STATS COUNT(*) | EVAL `COUNT(*)` = `COUNT(*)` + 1", set())):
            self.assertEqual(td.split_query("FROM metrics-rigsignal.* | " + query)[1], fields)

    def test_real_way_reads_the_commit_and_not_the_working_tree(self):
        self.git("init", "--quiet")
        self.git("add", "dashboards")
        self.git("commit", "--quiet", "--message", "source")
        commit = self.git("rev-parse", "HEAD")
        real = ("--repo", self.tree, "--commit", commit)
        self.assertEqual(self.do(*real)[0], 0)
        first = self.bytes_now()
        self.assertEqual(json.loads(first[td.RECORD_FILE])["commit"], commit)
        self.expect(0, "the record names commit " + commit, "--check", *real)

        # Another file in the working tree, and even in git's index.
        self.change_source("home", lambda o: o[3]["attributes"].update(title="Other"))
        self.git("add", "dashboards")
        self.assertEqual(self.do(*real)[0], 0)
        self.assertEqual(self.bytes_now(), first)
        self.expect(1, "rigsignal-home.json: differs from what this source makes",
                    "--check", *self.trial)

        self.expect(2, "has no commit " + "0" * 40, "--repo", self.tree, "--commit", "0" * 40)
        self.expect(2, "needs the full 40 characters", "--repo", self.tree, "--commit", "HEAD")
        self.assertEqual(self.bytes_now(), first)

    # --- planted faults in the call ---

    def test_both_ways_at_once_and_half_a_way(self):
        self.expect(2, "exclude each other", *self.trial, "--repo", self.tree, "--commit", "0" * 40)
        self.expect(2, "needs --provisional", "--tree", self.tree)
        self.expect(2, "no source given")
        self.assertFalse(self.made("home").exists())

    # --- planted faults in the source: a stop, nothing written ---

    def stops(self, reason, change):
        self.change_source("software", change)
        self.expect(2, reason, *self.trial)
        self.assertFalse(self.made("engine").exists())

    def test_source_unknown_link(self):
        write_source(self.tree, "software", source_objects("software", link="other"))
        self.expect(2, "unknown link /s/rigsignal/app/dashboards#/view/rigsignal-pkg-other",
                    *self.trial)
        self.assertFalse(self.made("engine").exists())

    def test_source_links_in_another_place(self):
        link = f"[a]({td.SOURCE_LINK.format('rigsignal-pkg-home')})"

        def panels_to(change):
            def do(objects):
                panels = json.loads(objects[3]["attributes"]["panelsJSON"])
                change(panels)
                objects[3]["attributes"]["panelsJSON"] = dump(panels)
            return do
        self.stops("0 texts with links, not one", panels_to(
            lambda p: p[0]["embeddableConfig"].update(content="no link")))
        self.stops("2 texts with links, not one", panels_to(lambda p: p.append(p[0])))
        for change in ({"x": 1}, {"w": 24}, {"sectionId": "s1"}):
            self.stops("does not stand alone in its row", panels_to(
                lambda p: p[0]["gridData"].update(change)))
        self.stops("unknown link /s/rigsignal/app/dashboards#/view/rigsignal-pkg-home", panels_to(
            lambda p: p[1].update(title=link)))

    def test_source_stock_views_in_another_wording(self):
        for old, new in (("Wi-Fi Health", "Wi-Fi"), ("Stock views", "Views"),
                         (td.STOCK_VIEWS, ""), (td.STOCK_VIEWS, td.STOCK_VIEWS + " · More")):
            objects = source_objects("home")
            attributes = objects[3]["attributes"]
            panels = json.loads(attributes["panelsJSON"])
            config = panels[0]["embeddableConfig"]
            self.assertIn(old, config["content"])
            config["content"] = config["content"].replace(old, new)
            attributes["panelsJSON"] = dump(panels)
            write_source(self.tree, "home", objects)
            self.expect(2, 'the line "Stock views" is not there in the known wording', *self.trial)
            self.assertFalse(self.made("engine").exists())

    def test_source_unknown_data_view(self):
        self.stops("unknown data view rigsignal-pkg-metrics-x",
                   lambda o: o[2].update(id="rigsignal-pkg-metrics-x"))

    def test_source_unknown_object_type(self):
        self.stops("unknown object type visualization",
                   lambda o: o.append({"type": "visualization", "id": "v"}))

    def test_source_unknown_reference(self):
        self.stops("unknown reference to search s1",
                   lambda o: o[3]["references"].append({"type": "search", "id": "s1", "name": "s"}))

    def test_source_unknown_ids(self):
        self.stops("unknown id rigsignal-pkg-x of a dashboard",
                   lambda o: o[3].update(id="rigsignal-pkg-x"))
        self.stops("unknown id mine of a tag", lambda o: o[0].update(id="mine"))
        self.stops("unknown use of the id rigsignal-pkg-software",
                   lambda o: o[3]["attributes"].update(title="see rigsignal-pkg-software"))

    def test_source_unknown_field(self):
        self.stops("unknown field namespaces", lambda o: o[3].update(namespaces=["x"]))

    def test_source_file_missing(self):
        tree = self.tree.parent / "partly"
        write_source(tree, "engine", source_objects("engine"))
        self.expect(2, "there is no file", "--tree", tree, "--provisional", "x")

    def test_source_with_a_fixed_namespace_is_not_written(self):
        write_source(self.tree, "software", source_objects(
            "software", query="FROM metrics-rigsignal.cpu-default | LIMIT 1"))
        self.expect(1, "nothing was written", *self.trial)
        self.assertFalse(self.made("engine").exists())

    # --- planted faults in the made files: red ---

    def test_one_byte_changed_by_hand(self):
        self.make()
        data = self.made("engine").read_bytes()
        self.made("engine").write_bytes(data.replace(b"CPU load", b"CPU Load", 1))
        self.expect(1, "rigsignal-engine.json: not the file that was made", "--check")
        self.expect(1, "rigsignal-engine.json: differs from what this source makes",
                    "--check", *self.trial)

    def test_missing_dashboard_and_one_too_many(self):
        self.make()
        self.made("home").rename(self.package / "kibana/dashboard/rigsignal-more.json")
        self.expect(1, "rigsignal-home.json: missing", "--check")
        self.expect(1, "rigsignal-more.json: not one of the five", "--check")

    def test_record_missing_or_naming_nothing(self):
        self.make()
        path = self.package / td.RECORD_FILE
        record = json.loads(path.read_bytes())
        path.write_text(json.dumps({**record, "provisional": None}))
        self.expect(1, "needs either a commit or a provisional text", "--check")
        for change in ({"repository": None}, {"repository": "https://example.org"},
                       {"sources": {}}, {"sources": {**record["sources"], "more": "0"}},
                       {"made": {**record["made"], "more": "0"}}):
            path.write_text(json.dumps({**record, **change}))
            self.expect(1, f"dashboards-source.json: {list(change)[0]} is not", "--check")
        for key in record:
            path.write_text(json.dumps({k: v for k, v in record.items() if k != key}))
            self.expect(1, "RED scripts/dashboards-source.json", "--check")
        path.write_text("{}")
        self.expect(1, "dashboards-source.json: missing or unreadable", "--check")

    def red_content(self, reason, change):
        self.make()
        self.change_made("home", change)
        status, out = self.do("--check")
        self.assertEqual(status, 1, out)
        red = [line for line in out.splitlines() if line.startswith("RED")]
        self.assertEqual(len(red), 1, out)
        self.assertIn(reason, red[0])

    def not_red(self, looks, change):
        """Green, with so many lines that ask for a look."""
        self.make()
        self.change_made("home", change)
        status, out = self.do("--check")
        self.assertEqual(status, 0, out)
        self.assertEqual(out.count("LOOK "), looks, out)
        return out

    @staticmethod
    def text_to(text):
        def change(doc):
            doc["attributes"]["panelsJSON"][0]["embeddableConfig"]["content"] = text
        return change

    @staticmethod
    def query_to(query):
        def change(doc):
            panel = doc["attributes"]["panelsJSON"][2]["embeddableConfig"]["attributes"]
            panel["state"]["query"]["esql"] = query
        return change

    def test_query_with_a_fixed_namespace(self):
        for source in ("metrics-rigsignal.cpu-default", "metrics-rigsignal.*-gaming*"):
            self.red_content("CPU load: a fixed namespace: " + source,
                             self.query_to(f"FROM {source} | LIMIT 1"))
        self.red_content("CPU load: a fixed namespace: data_stream.namespace", self.query_to(
            'FROM metrics-rigsignal.* | WHERE data_stream.namespace == "default"'))

    def test_query_of_other_data(self):
        self.red_content("a query reads metrics-system.cpu-*",
                         self.query_to("FROM metrics-system.cpu-* | LIMIT 1"))

    def test_links(self):
        self.red_content("names a fixed space", self.text_to("[a](/s/x/app/dashboards)"))
        self.red_content("with /app/ leaves the reader's space",
                         self.text_to("[a](/app/dashboards#/view/rigsignal-home)"))
        self.red_content("leads to none of the five", lambda doc: doc["attributes"].update(
            description="see https://example.org"))

    def test_a_text_holds_only_whole_addresses(self):
        for link in ("[a](#/view/rigsignal-home)", "[a](#/view/other)", "[a](dashboards)",
                     "[a](<#/view/rigsignal-home>)", "[a](ftp://example.org)", "[a](https://)",
                     "<ftp://example.org>", "[a](mailto:)", "[a](https:/example.org)",
                     "[a][b]\n\n[b]: #/view/rigsignal-home"):
            self.red_content("by this package's own rule a text holds only whole", self.text_to(link))
        self.not_red(0, self.text_to(
            "[a](https://example.org/app/x) <http://example.org> [b](mailto:a@example.org)\n\n"
            "[c][d], https://example.org/s/x\n\n[d]: https://example.org"))

    def test_a_links_panel_that_leads_nowhere(self):
        def links_to(change):
            return lambda doc: change(doc["attributes"]["panelsJSON"][1]["embeddableConfig"],
                                      doc["references"])
        no_reference = "the link Other has not exactly one reference to a dashboard"
        for reason, change in (
                (no_reference, lambda config, refs: refs.pop()),
                (no_reference, lambda config, refs: refs.append(refs[-1])),
                (no_reference, lambda config, refs: refs[-1].update(type="visualization")),
                (no_reference, lambda config, refs: config["links"][0].update(type="externalLink")),
                ("the link Other leads to other, none of the five",
                 lambda config, refs: refs[-1].update(id="other")),
                ("a Links panel that holds no links",
                 lambda config, refs: (config.pop("links"), refs.pop())),
                ("reference to dashboard rigsignal-home", lambda config, refs: refs.append(
                    {"id": "rigsignal-home", "name": "x", "type": "dashboard"}))):
            self.make()
            self.change_made("home", links_to(change))
            status, out = self.do("--check")
            self.assertEqual((status, reason in out), (1, True), out)

    def test_stock_views_in_a_made_file(self):
        self.red_content('the line "Stock views" does not belong',
                         self.text_to("a\n\n**Stock views:** Hosts · Alerts"))

    def test_id_of_rigsignals_own_set(self):
        self.red_content("id rigsignal-pkg-home of RigSignal's own set",
                         self.text_to("rigsignal-pkg-home"))

    def test_reference(self):
        self.red_content("reference to tag mine", lambda doc: doc["references"].append(
            {"type": "tag", "id": "mine", "name": "t"}))

    def test_drop_down_list_without_its_data_view(self):
        self.red_content("not exactly one reference controlGroup_c1:optionsListDataView",
                         lambda doc: doc["references"].pop(0))
        self.red_content("not exactly one reference controlGroup_c1:optionsListDataView",
                         lambda doc: doc["references"].append(doc["references"][0]))
        self.red_content("not exactly one reference p1:optionsListDataView",
                         lambda doc: doc["attributes"].update(pinned_panels={"panels": {
                             "p1": {"config": {"dataViewRefName": "p1:optionsListDataView"}}}}))

    def test_index_name_in_a_query_or_filter(self):
        self.red_content("CPU load: _index", self.query_to(
            'FROM metrics-rigsignal.* METADATA _index | WHERE _index LIKE "*-default"'))
        for search in ({"query": {"language": "kuery", "query": "_index: *-default"}},
                       {"filter": [{"query": {"match_phrase": {"_index": "x"}}}]},
                       {"filter": [{"meta": {"key": "_index"}}]}):
            self.red_content("(the dashboard itself): _index", lambda doc: doc["attributes"][
                "kibanaSavedObjectMeta"].update(searchSourceJSON=search))

    def test_dashboard_filter_on_the_namespace(self):
        # Kibana saves the field's name twice: as text in "meta", as a key in "query".
        meta = {"meta": {"key": "data_stream.namespace", "type": "phrase"}}
        query = {"query": {"match_phrase": {"data_stream.namespace": "default"}}}
        for one in ({**meta, **query}, meta, query):
            self.red_content(
                "(the dashboard itself): a fixed namespace: data_stream.namespace",
                lambda doc: doc["attributes"]["kibanaSavedObjectMeta"].update(
                    searchSourceJSON={"filter": [one]}))

    def test_index_name_and_namespace_in_prose(self):
        def change(doc):
            words = "Show the column _index or data_stream.namespace in Discover."
            self.text_to(words)(doc)
            doc["attributes"].update(title=words, description=words)
            doc["attributes"]["panelsJSON"][2]["title"] = words
        self.not_red(0, change)

    def test_query_that_groups_by_the_namespace(self):
        def change(doc):
            self.query_to("FROM metrics-rigsignal.* | STATS n = COUNT(*) WHERE rigsignal.cpu.load > 1 "
                          "BY data_stream.namespace | WHERE n > 5")(doc)
            state = doc["attributes"]["panelsJSON"][2]["embeddableConfig"]["attributes"]["state"]
            state["datasourceStates"] = {"textBased": {"layers": {"l": {"columns": [
                {"columnId": "data_stream.namespace", "fieldName": "data_stream.namespace"}]}}}}
        self.assertIn("LOOK kibana/dashboard/rigsignal-home.json: CPU load: data_stream.namespace",
                      self.not_red(1, change))
        for query in ("STATS n = COUNT(*) WHERE rigsignal.cpu.load > 1, a = VALUES(data_stream.namespace)",
                      'EVAL a = data_stream.namespace | WHERE a == "default"'):
            self.not_red(1, self.query_to("FROM metrics-rigsignal.* | " + query))

    def test_namespace_in_a_condition_of_a_query(self):
        for query in ('STATS n = COUNT(*) WHERE data_stream.namespace == "x" BY host.name',
                      'STATS n = COUNT(*) BY data_stream.namespace | WHERE `data_stream.namespace` == "x"',
                      'WHERE KQL("data_stream.namespace: x")',
                      'WHERE host.name IN ("a", "b") AND data_stream.namespace LIKE "x*"'):
            self.red_content("CPU load: a fixed namespace: data_stream.namespace",
                             self.query_to("FROM metrics-rigsignal.* | " + query))

    def test_index_name_and_namespace_in_a_panel_filter_or_control(self):
        for field, reason in (("_index", "_index in a query or filter"),
                              ("data_stream.namespace", "a fixed namespace: data_stream.namespace")):
            prefix = {"query": {"bool": {"must": [{"prefix": {field: {"value": "lab-"}}}]}}}
            kql = {"language": "kuery", "query": field + ": lab-*"}
            for part in ({"filters": [prefix]},
                         {"datasourceStates": {"formBased": {"layers": {"l": {"columns": {
                             "c": {"operationType": "count", "filter": kql}}}}}}}):
                self.red_content("CPU load: " + reason, lambda doc: doc["attributes"]["panelsJSON"][
                    2]["embeddableConfig"]["attributes"]["state"].update(part))
            lists = {"c1": {"explicitInput": {"fieldName": field}}}
            self.red_content("(the dashboard itself): " + reason, lambda doc: doc["attributes"][
                "controlGroupInput"].update(panelsJSON=dump(lists)))

    def test_version_fields_missing(self):
        for field in td.VERSION_FIELDS:
            self.red_content(field + " is missing", lambda doc: doc.pop(field))

    def test_server_field_and_wrong_id(self):
        self.red_content("field managed does not belong", lambda doc: doc.update(managed=True))
        self.red_content("holds dashboard mine", lambda doc: doc.update(id="mine"))


if __name__ == "__main__":
    unittest.main()
