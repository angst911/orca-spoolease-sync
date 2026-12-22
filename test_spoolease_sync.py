"""Offline tests: python test_spoolease_sync.py [store-dump] [slots.json] [sliced.gcode]"""
import copy, json, os, sys, tempfile, types, unittest
import spoolease_sync as m

ARGS = [a for a in sys.argv[1:] if os.path.isfile(a)]
sys.argv = sys.argv[:1]


def line(id, tag="", typ="PLA", sub="Plus 2.0", name="Black", color="000000FF", brand="Sunlu", core="179", gross="469", fid="GFSNL04"):
    return ",".join([id, tag, typ, sub, name, color, "", brand, "1000", core, "", gross, fid, "1", "", "n", "", "", "n", "", "", "", "", "1", ""])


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


class Sync(unittest.TestCase):
    def test_create_then_update_never_duplicates(self):
        for keep in (True, False):
            cloud, store = FakeCloud(keep_note=keep), {}
            s = session(dump(line("3")), cloud, store); s.refresh(); s.apply({"3"})
            s = session(dump(line("3", gross="400")), cloud, store); rows = s.refresh()
            self.assertEqual(rows[0]["action"], "update"); s.apply({"3"})
            self.assertEqual(len(cloud.s), 1); self.assertEqual(cloud.s[0]["netWeight"], 221)
    def test_lost_links_recovered_from_note(self):
        cloud, store = FakeCloud(), {}
        s = session(dump(line("3")), cloud, store); s.refresh(); s.apply({"3"}); store.clear()
        self.assertEqual(session(dump(line("3")), cloud, store).refresh()[0]["why"], "Up to date")
    def test_links_existing_with_orca_id(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "OFHmPYRy", "color": "#000000", "netWeight": 1000, "totalNetWeight": 1000}])
        s = session(dump(line("3")), cloud, {}); r = s.refresh()[0]
        self.assertEqual((r["action"], r["tick"]), ("link", True)); s.apply({"3"})
        self.assertEqual(cloud.calls, [("weight", 7, 290)])
    def test_ambiguous_is_not_ticked(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#000000", "netWeight": 1000, "totalNetWeight": 1000}])
        rows = session(dump(line("3") + "\n" + line("4")), cloud, {}).refresh()
        self.assertFalse(any(r["tick"] for r in rows))
    def test_bambu_and_sealed_defaults(self):
        rows = session(dump(line("3", brand="Bambu", fid="GFA00") + "\n" + line("5", gross="")), FakeCloud(), {}).refresh()
        self.assertEqual([(r["spool"], r["tick"]) for r in rows], [("3", False)])
    def test_fills_missing_full_weight(self):
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#000000"}])
        s = session(dump(line("3")), cloud, {"3": "7"}); self.assertEqual(s.refresh()[0]["action"], "update"); s.apply({"3"})
        self.assertEqual(cloud.calls, [("weight", 7, 290, 1000)]); self.assertEqual(s.refresh()[0]["why"], "Up to date")
    def test_look_alikes(self):
        red = line("4", name="Cherry Red", color="FF0000FF")
        for old in ({"filamentId": "GFSNL04", "color": "#D2042D", "displayName": "SUNLU Cherry Red"},
                    {"filamentId": "", "color": "#F01010", "filamentVendor": "SUNLU", "filamentType": "PLA"}):
            cloud, store = FakeCloud([dict(old, id=7)]), {}
            s = session(dump(red), cloud, store); r = s.refresh()[0]
            self.assertEqual((r["action"], r["tick"]), ("create", False)); self.assertIn("no weight", r["why"])
            s.apply({"4"}); self.assertIn("Possible duplicate", s.refresh()[0]["why"])
        cloud = FakeCloud([{"id": 7, "filamentId": "GFSNL04", "color": "#0000FF", "displayName": "SUNLU Blue"}])
        self.assertTrue(session(dump(red), cloud, {}).refresh()[0]["tick"])
    def test_partial_failure_keeps_links(self):
        raw, store = dump(line("3") + "\n" + line("4", color="FF0000FF")), {}
        cloud = FakeCloud(fail_at=1); s = session(raw, cloud, store); s.refresh()
        with self.assertRaises(m.SyncError): s.apply({"3", "4"})
        self.assertEqual(list(store), ["3"]); cloud.fail_at = None
        s = session(raw, cloud, store); s.refresh(); s.apply({"3", "4"}); self.assertEqual(len(cloud.s), 2)
    def test_background_only_touches_linked(self):
        cloud = FakeCloud([{"id": 7, "netWeight": 290, "totalNetWeight": 1000}, {"id": 8, "netWeight": 1}])
        old = m.Console, m.Cloud, m._storage
        with tempfile.TemporaryDirectory() as d:
            m._storage = d; m.save_links({"3": "7"})
            m.Cloud = lambda: cloud
            try:
                m.Console = lambda c: FakeConsole(dump(line("3", gross="466") + "\n" + line("4"))); m.update_linked_weights({})
                self.assertEqual(cloud.calls, [])
                m.Console = lambda c: FakeConsole(dump(line("3", gross="400") + "\n" + line("4"))); m.update_linked_weights({})
                self.assertEqual(cloud.calls, [("weight", 7, 221)])
            finally: m.Console, m.Cloud, m._storage = old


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


class Glue(unittest.TestCase):
    def test_loads_like_orca(self):
        reg, perms = [], {}
        class B: 
            def get_config(self): return "{}"
        ns = types.SimpleNamespace
        fake = types.ModuleType("orca")
        fake.script, fake.slicing = ns(ScriptPluginCapabilityBase=B), ns(SlicingPipelineCapabilityBase=B)
        fake.base, fake.plugin = object, lambda c: c
        fake.request_permissions = lambda **k: perms.update(k)
        fake.register_capability, fake.ExecutionResult = reg.append, ns(success=lambda *a: "ok")
        sys.modules["orca"] = fake
        try:
            import importlib.util
            sp = importlib.util.spec_from_file_location("as_plugin", m.__file__); p = importlib.util.module_from_spec(sp); sp.loader.exec_module(p)
            p.SpoolEasePlugin().register_capabilities()
            self.assertEqual([c().get_name() for c in reg], ["SpoolEase sync", "SpoolEase check"])
            self.assertEqual(p.SpoolEaseCheck().execute(ns(gcode_path="nope")), "ok")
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
