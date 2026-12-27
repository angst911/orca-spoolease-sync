"""Offline tests: python test_spoolease_sync.py [store-dump] [slots.json] [sliced.gcode]"""
import copy, json, os, sys, tempfile, types, unittest
import spoolease_sync as m

ARGS = [a for a in sys.argv[1:] if os.path.isfile(a)]
sys.argv = sys.argv[:1]


def line(id, tag="", typ="PLA", sub="Plus 2.0", name="Black", color="000000FF", brand="Sunlu", core="179", gross="469", fid="GFSNL04", used="", new=""):
    return ",".join([id, tag, typ, sub, name, color, "", brand, "1000", core, new, gross, fid, "1", "", "n", "", used, "n", "", "", "", "", "1", ""])


def dump(db, old="", ver="1.1.0"):
    out = b'{"spoolease_console_ver":"0.9.0-b.9"}\n'
    for path, body in (("SPOOLS.DBM", '{"version":"%s"}' % ver), ("SPOOLS.DB", db), ("SPOOLS.DB1", old)):
        b = body.encode()
        out += b'{"path":"/store/%s","length":%d}\n' % (path.encode(), len(b)) + b + b"\n"
    return out


class FakeCloud:
    def __init__(self, spools=(), keep_note=True, fail_at=None):
        self.s, self.n, self.keep, self.fail_at, self.calls = [dict(x) for x in spools], 100, keep_note, fail_at, []
    def list(self): return copy.deepcopy(self.s)
    def create(self, b):
        if self.fail_at is not None and len(self.calls) >= self.fail_at: raise m.SyncError("boom")
        self.calls.append(("create", b)); self.n += 1
        self.s.append(dict(b, id=self.n, note=b["note"] if self.keep else ""))
    def set_weight(self, c, net, total=None):
        self.calls.append(("weight", c["id"], net) + ((total,) if total else ()))
        x = next(x for x in self.s if x["id"] == c["id"]); x["netWeight"] = net
        if total: x["totalNetWeight"] = total


class FakeConsole:
    def __init__(self, raw, slots=()): self.raw, self.sl = raw, list(slots)
    def spools(self): return m.parse_store(self.raw)
    def slots(self): return self.sl


def apply(s, *ids): return s.apply([(r["spool"], r["action"]) for r in s.rows if r["spool"] in ids])


def session(raw, cloud, store):
    return m.SyncSession({}, FakeConsole(raw), cloud, lambda: dict(store), lambda l: (store.clear(), store.update(l)))


class Parse(unittest.TestCase):
    def test_ignores_old_copy_and_deleted(self):
        s = m.parse_store(dump(line("3") + "\n------\n", line("3", gross="") + "\n" + line("9")))
        self.assertEqual(list(s), ["3"]); self.assertEqual(s["3"]["net"], 290)
    def test_utf8_length_is_bytes(self):
        self.assertEqual(m.parse_store(dump(line("3", name="Grün")))["3"]["color_name"], "Grün")
    def test_rejects_changes(self):
        for raw in (dump(line("3"), ver="2.0.0"), dump("3,a,b"), dump(line("3"))[:120], b"<html>\nno\n"):
            with self.assertRaises(m.SyncError): m.parse_store(raw)


class Weights(unittest.TestCase):
    def net(self, **k): return m.parse_store(dump(line("3", **k)))["3"]["net"]
    def test_counts_filament_used_since_weighing(self):
        self.assertEqual([self.net(used="8.3"), self.net(used="999"), self.net(core="", new="1179")], [282, 0, 290])
        self.assertIsNone(self.net(core=""))
    def test_loaded_spools_use_live_weight(self):
        s = m.use_live_weights(m.parse_store(dump(line("3"))), [{"spool_id": "3", "net": 275.7}, {"spool_id": "99", "net": 1}])
        self.assertEqual(s["3"]["net"], 276)


class Sync(unittest.TestCase):
    def test_create_then_update_never_duplicates(self):
        for keep in (True, False):
            cloud, store = FakeCloud(keep_note=keep), {}
            s = session(dump(line("3")), cloud, store); s.refresh(); apply(s, "3")
            s = session(dump(line("3", gross="400")), cloud, store); rows = s.refresh()
            self.assertEqual(rows[0]["action"], "update"); apply(s, "3")
            self.assertEqual(len(cloud.s), 1); self.assertEqual(cloud.s[0]["netWeight"], 221)
    def test_lost_links_recovered_from_note(self):
        cloud, store = FakeCloud(), {}
        s = session(dump(line("3")), cloud, store); s.refresh(); apply(s, "3"); store.clear()
        self.assertEqual(session(dump(line("3")), cloud, store).refresh()[0]["why"], "Up to date")
    def test_links_existing_with_orca_id(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "OFHmPYRy", "color": "#000000", "netWeight": 1000, "totalNetWeight": 1000}])
        s = session(dump(line("3")), cloud, {}); r = s.refresh()[0]
        self.assertEqual((r["action"], r["tick"]), ("link", True)); apply(s, "3")
        self.assertEqual(cloud.calls, [("weight", 7, 290)])
    def test_ambiguous_is_not_ticked(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#000000", "netWeight": 1000, "totalNetWeight": 1000}])
        rows = session(dump(line("3") + "\n" + line("4")), cloud, {}).refresh()
        self.assertEqual([(r["action"], r["tick"], len(r["options"])) for r in rows], [("link", False, 2), ("create", False, 2)])
    def test_choosing_between_look_alikes(self):
        gray = dict(fid="GFA00", color="D1D3D5FF", brand="Bambu", core="250")
        raw = dump(line("46", gross="568", **gray) + "\n" + line("47", gross="828", **gray))
        old = {"id": 7, "filamentId": "OFoiVqVM", "color": "#D1D3D5", "netWeight": 350, "totalNetWeight": 1000}
        cloud, store = FakeCloud([old]), {}
        s = session(raw, cloud, store); rows = s.refresh()
        self.assertEqual([(r["spool"], r["action"], r["cloud"]) for r in rows], [("46", "link", "7"), ("47", "create", "")])
        s.apply([["46", "link", "7"], ["47", "create", ""]])
        self.assertEqual((store["46"], [c["netWeight"] for c in cloud.s]), ("7", [318, 578]))
        cloud, store = FakeCloud([old]), {}
        s = session(raw, cloud, store); s.refresh(); s.apply([["47", "link", "7"], ["46", "link", "999"]])
        self.assertEqual((store, cloud.calls), ({"47": "7"}, [("weight", 7, 578)]))
        s = session(raw, FakeCloud([old]), {}); s.refresh()
        with self.assertRaises(m.SyncError): s.apply([["46", "link", "7"], ["47", "link", "7"]])
    def test_bambu_and_sealed_defaults(self):
        rows = session(dump(line("3", brand="Bambu", fid="GFA00") + "\n" + line("5", gross="")), FakeCloud(), {}).refresh()
        self.assertEqual([(r["spool"], r["tick"]) for r in rows], [("3", False)])
    def test_fills_missing_full_weight(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#000000"}])
        s = session(dump(line("3")), cloud, {"3": "7"}); self.assertEqual(s.refresh()[0]["action"], "update"); apply(s, "3")
        self.assertEqual(cloud.calls, [("weight", 7, 290, 1000)]); self.assertEqual(s.refresh()[0]["why"], "Up to date")
    def test_look_alikes(self):
        red = line("4", name="Cherry Red", color="FF0000FF")
        for old in ({"filamentId": "GFSNL04", "color": "#D2042D", "displayName": "SUNLU Cherry Red"},
                    {"filamentId": "", "color": "#F01010", "filamentVendor": "SUNLU", "filamentType": "PLA"}):
            cloud, store = FakeCloud([dict(old, id=7)]), {}
            s = session(dump(red), cloud, store); r = s.refresh()[0]
            self.assertEqual((r["action"], r["tick"]), ("create", False)); self.assertIn("no weight", r["why"])
            apply(s, "4"); self.assertIn("Possible duplicate", s.refresh()[0]["why"])
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#0000FF", "displayName": "SUNLU Blue"}])
        self.assertTrue(session(dump(red), cloud, {}).refresh()[0]["tick"])
    def test_partial_failure_keeps_links(self):
        raw, store = dump(line("3") + "\n" + line("4", color="FF0000FF")), {}
        cloud = FakeCloud(fail_at=1); s = session(raw, cloud, store); s.refresh()
        with self.assertRaises(m.SyncError): apply(s, "3", "4")
        self.assertEqual(list(store), ["3"]); cloud.fail_at = None
        s = session(raw, cloud, store); s.refresh(); apply(s, "3", "4"); self.assertEqual(len(cloud.s), 2)
    def test_stale_pick_is_skipped(self):
        cloud = FakeCloud(); s = session(dump(line("3")), cloud, {}); s.refresh(); s.apply([["3", "update"]])
        self.assertEqual(cloud.calls, [])
    def test_flags_link_to_other_filament(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "GFG00", "color": "#000000", "netWeight": 1, "totalNetWeight": 1000}])
        self.assertIn("different filament ID", session(dump(line("3")), cloud, {"3": "7"}).refresh()[0]["why"])


class Background(unittest.TestCase):
    """The worker, driven by hand against a stand-in console and cloud."""
    def setUp(self):
        self.old = m.Console, m.Cloud, m._storage, m.settings, m.notify, m._page
        self.dir = tempfile.TemporaryDirectory(); m._storage = self.dir.name; m.save_links({"3": "7"})
        self.cloud = FakeCloud([{"id": 7, "netWeight": 290, "totalNetWeight": 1000}, {"id": 8, "netWeight": 1}])
        self.con = FakeConsole(dump(line("3") + "\n" + line("4")), [{"spool_id": "3", "label": "A1", "type": "PLA", "net": 290.0, "printer": "P", "unit": "0", "slot": "0"}])
        self.cfg = {**m.DEFAULTS, "console_url": "https://x", "api_token": "t"}
        self.posts, self.notes = [], []
        m.Console, m.Cloud, m.settings = (lambda c: self.con), (lambda: self.cloud), (lambda: self.cfg)
        m.notify = lambda t, i: self.notes.append(t); m._page = types.SimpleNamespace(post_message=self.posts.append)
        self.w = m.Worker()
    def tearDown(self):
        m.Console, m.Cloud, m._storage, m.settings, m.notify, m._page = self.old; self.dir.cleanup()
    def poll(self, net):
        self.con.sl[0]["net"] = net; self.w.next_poll = 0; self.w.next_sync = 1e12; self.w.do_tick(None)
        return self.cloud.s[0]["netWeight"]
    def test_print_is_followed_and_settles(self):
        self.w.sync(); self.assertEqual(self.cloud.calls, [])
        self.assertEqual([self.poll(n) for n in (287.0, 284.6, 283.0, 283.0, 283.0)], [290, 285, 285, 283, 283])
        self.assertEqual(len(self.cloud.s), 2); self.assertEqual(self.cloud.s[1]["netWeight"], 1)
        with open(os.path.join(m._storage, "slots.json")) as fh: d = json.load(fh)
        self.assertEqual((d["printers"], d["linked"]), ({"P": {"0:0": {"library_id": "7", "net": 283, "filament_id": "GFSNL04"}}}, ["7"]))
    def test_two_windows_share_the_files(self):
        real, left = os.replace, [2]
        def busy(a, b):
            left[0] -= 1
            if left[0] >= 0: raise PermissionError(13, "in use")
            real(a, b)
        m.os.replace = busy
        try: m.save_links({"3": "8"})
        finally: m.os.replace = real
        self.assertEqual((m.load_links(), os.listdir(m._storage)), ({"3": "8"}, ["links.json"]))
    def test_switched_off_only_syncs_when_asked(self):
        self.cfg["auto_update_weights"] = False; self.con.sl[0]["net"] = 200.0
        self.w.next_poll = self.w.next_sync = 0; self.w.do_tick(None); self.w.do_show(None)
        self.assertEqual(self.cloud.calls, []); self.w.do_sync(None); self.assertEqual(self.cloud.s[0]["netWeight"], 200)
    def test_tab_flow_and_failure(self):
        self.w.do_show(None); self.assertEqual(self.posts[-1]["msg"], ""); self.assertIn("1 of 2 opened", self.posts[-1]["status"])
        self.w.do_apply([["4", "create"]]); self.assertIn("Added 1", self.posts[-1]["msg"]); self.assertEqual(len(self.cloud.s), 3)
        def down(): raise m.SyncError("console down")
        self.con.slots = down
        for _ in range(4): self.w.sync()
        self.assertTrue(self.posts[-1]["bad"]); self.assertEqual(len(self.notes), 1)


class Check(unittest.TestCase):
    sp = {"46": {"color": "#D1D3D5", "filament_id": "GFA00"}, "47": {"color": "#D1D3D5", "filament_id": "GFA00"}, "3": {"color": "#000000", "filament_id": "GFSNL04"}}
    sl = [{"label": "A1", "spool_id": "47", "type": "PLA", "net": 578.0}, {"label": "A2", "spool_id": "46", "type": "PLA", "net": 318.0}, {"label": "A4", "spool_id": "3", "type": "PLA", "net": 290.0}]
    def st(self, g, id="GFA00", color="#D1D3D5", typ="PLA"):
        return m.check([{"id": id, "color": color, "type": typ, "name": "X", "grams": g}], self.sl, self.sp)
    def test_statuses(self):
        self.assertEqual([self.st(g)[0] for g in (100, 310, 400, 600)], ["ok", "near", "choose", "low"])
        self.assertIn("use A1 (#47, 578 g). Not enough or unknown in A2", m.check_message(self.st(400)[1]))
        self.assertEqual(self.st(5, "GFG00", "#FF6600", "PETG")[0], "missing")
        self.assertEqual(self.st(300, "GFSNL04", "#161616")[0], "low")


class LongNames(unittest.TestCase):
    def send(self, name, limit, status=400, text="too long"):
        cloud, sent = m.Cloud.__new__(m.Cloud), []
        def call(method, path, body):
            sent.append(body["displayName"])
            if len(sent[-1]) > limit:
                e = m.SyncError(text); e.status = status; raise e
        cloud._call = call
        try: cloud.create({"displayName": name, "note": "n"})
        except m.SyncError: sent.append("FAILED")
        return sent
    def test_retries_with_a_shorter_name(self):
        full, plain = "Bambu PLA Basic Cocoa Brown (10802)", "Bambu PLA Basic Cocoa Brown"
        self.assertEqual(self.send(full, 50), [full])
        self.assertEqual(self.send(full, 32), [full, plain])
        self.assertEqual(self.send(full, 32, 500), [full, plain])
        self.assertEqual(self.send(full, 24), [full, plain, "Bambu PLA Basic Cocoa"])
        self.assertEqual(self.send(full, 0), [full, plain, "Bambu PLA Basic Cocoa", "FAILED"])
        self.assertEqual(self.send("X" * 40, 24), ["X" * 40, "X" * 24])
    def test_other_errors_are_not_retried(self):
        for status, text in ((401, "login"), (500, "oops"), (None, "timed out, too long")):
            self.assertEqual(self.send("Bambu PLA (10802)", 5, status, text), ["Bambu PLA (10802)", "FAILED"])


class Certificates(unittest.TestCase):
    """Which connections skip the certificate check."""
    def contexts(self, call):
        seen = []
        class Conn:
            def __init__(self, host, port, timeout, context): seen.append((context.verify_mode, context.check_hostname))
            def request(self, *a, **k): raise OSError("stop")
            def close(self): pass
        old, m.http.client.HTTPSConnection = m.http.client.HTTPSConnection, Conn
        try:
            with self.assertRaises(m.SyncError): call()
        finally: m.http.client.HTTPSConnection = old
        return seen
    def test_only_the_console_and_only_when_chosen(self):
        cfg, on, off = {**m.DEFAULTS, "console_url": "https://x", "api_token": "t"}, (m.ssl.CERT_REQUIRED, True), (m.ssl.CERT_NONE, False)
        skip = dict(cfg, skip_cert_check=True)
        for c, want in ((cfg, on), (dict(cfg, skip_cert_check="false"), on), (skip, off)):
            self.assertEqual(self.contexts(m.Console(c).slots) + self.contexts(m.Console(c).spools), [want] * 2)
        cloud = m.Cloud.__new__(m.Cloud); cloud.host, cloud.headers = "x", {}
        self.assertEqual(self.contexts(cloud.list), [on])


class Glue(unittest.TestCase):
    def test_loads_like_orca(self):
        reg, perms = [], {}
        class B: 
            def get_config(self): return "{}"
        ns = types.SimpleNamespace
        fake = types.ModuleType("orca")
        fake.script, fake.slicing, fake.pages = ns(ScriptPluginCapabilityBase=B), ns(SlicingPipelineCapabilityBase=B), ns(PagesPluginCapabilityBase=B)
        fake.base, fake.plugin = object, lambda c: c
        fake.request_permissions = lambda **k: perms.update(k)
        fake.register_capability, fake.ExecutionResult = reg.append, ns(success=lambda *a: "ok")
        sys.modules["orca"] = fake
        try:
            import importlib.util
            sp = importlib.util.spec_from_file_location("as_plugin", m.__file__); p = importlib.util.module_from_spec(sp); sp.loader.exec_module(p)
            p.SpoolEasePlugin().register_capabilities()
            self.assertEqual([c().get_name() for c in reg], ["SpoolEase", "SpoolEase sync", "SpoolEase check"])
            self.assertEqual(p.SpoolEaseCheck().execute(ns(gcode_path="nope")), "ok")
            p.SpoolEasePage().on_message({"do": "apply", "picks": [["3", "update"]]}); p.SpoolEasePage().on_message({"do": "stop"})
            self.assertEqual((p._jobs.get_nowait(), p._jobs.empty()), (("apply", [["3", "update"]]), True))
            self.assertNotIn("__DEFAULTS__", p.SpoolEaseSync().get_config_ui())
        finally: del sys.modules["orca"]


if __name__ == "__main__":
    res = unittest.main(exit=False).result
    if len(ARGS) == 3 and res.wasSuccessful():
        spools = m.parse_store(open(ARGS[0], "rb").read()); slots = m.parse_slots(json.load(open(ARGS[1], encoding="utf-8")))
        print(len(spools), "spools,", sum(s["opened"] for s in spools.values()), "opened")
        for s in slots:
            print(" slot", s["label"], "#" + s["spool_id"], "console", s["net"], "ours", spools[s["spool_id"]]["net"])
        for r in m.make_plan(spools, [], {}, slots): print(" [%s] #%s %s %s g %s" % ("x" if r["tick"] else " ", r["spool"], r["name"], r["net"], r["slot"]))
        need = m.parse_gcode(ARGS[2]); print("need", need); print(m.check_message(m.check(need, slots, spools)[1]))
    sys.exit(not res.wasSuccessful())
