"""Offline tests: python test_spoolease_sync.py [store-dump] [slots.json] [sliced.gcode]"""
import copy, json, os, socket, sys, tempfile, threading, types, unittest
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


class KWatch(unittest.TestCase):
    setUp, tearDown = Background.setUp, Background.tearDown
    def texts(self): return [p["k"]["text"] for p in self.posts if "k" in p]
    def sliced(self, step):
        if step: self.w.last_need = None; self.w.do_check([{"id": "GFSNL04", "color": "#000000", "type": "PLA", "name": "X", "grams": 5.0, "nozzles": [[0, "HS00-0.4"]]}])
        self.w.do_sliced(None); self.w.next_poll = self.w.next_sync = 1e12; self.w.step_due = 0; self.w.do_tick(None)
    def test_says_when_the_check_step_did_not_run(self):
        self.sliced(False); self.w.do_show(None); self.assertEqual(self.texts(), [])
        self.cfg["k_preview"] = True; old, m.read_printer = m.read_printer, lambda *a: {"held": {("0", "0"): 9}, "busy": False, "profiles": [{"index": 9, "nozzle": [0, "HS00-0.4"], "filament_id": "X", "name": "Other", "k": .03}]}
        try:
            self.w.do_show(None); self.assertIn("Waiting for a slice", self.texts()[-1]); self.assertIn("Slicing Pipeline Plugin", self.texts()[-1])
            self.sliced(False); self.assertIn("did not run", self.texts()[-1])
            self.sliced(True); self.assertIn("1 of 1", self.texts()[-1])
            r = self.w.k["k"]["rows"][0]; self.assertEqual((r["slot"], r["want"], r["change"]), ("A1", -1, True))
            ok = self.con.slots
            def down(): raise m.SyncError("console down")
            self.con.slots = down; self.sliced(True); self.assertIn("console down", self.texts()[-1]); self.con.slots = ok
            self.posts.clear(); self.w.do_show(None); self.assertEqual(len(self.texts()), 1)
        finally: m.read_printer = old


class KPreview(unittest.TestCase):
    """Two nozzles, as with a filament track switch. All names and numbers are made up."""
    L, R = [1, "HS00-0.4"], [0, "HS00-0.4"]
    def prof(self, i, name, k, fid="GFSNL04", nozzle=None): return {"index": i, "nozzle": nozzle or self.L, "filament_id": fid, "name": name, "k": k}
    def setUp(self):
        self.profiles = [self.prof(7, "SUNLU Black", .015), self.prof(20, "SUNLU Red", .018), self.prof(9, "PCTG Grey", .025, "X1"), self.prof(30, "SUNLU Black", .03, nozzle=self.R)]
        self.spool = {"brand": "SUNLU", "type": "PLA", "subtype": "", "color_name": "Black", "filament_id": "GFSNL04", "k": {("P", 1, "HS00-0.4"): {"name": "SUNLU Black", "k": .015}, ("P", 0, "HS00-0.4"): {"name": "SUNLU Black", "k": .03}}}
    def plan(self, held, nozzles=None):
        slot = {"printer": "P", "unit": "0", "slot": "2", "label": "A3", "spool_id": "3"}
        return m.plan_k([{"fits": [slot], "nozzles": nozzles or [self.L]}], {"3": self.spool}, "P", {"held": {("0", "2"): held}, "profiles": self.profiles})[0]
    def got(self, *a): r = self.plan(*a); return r["want"], r["change"]
    def test_nozzle_decides(self):
        self.assertEqual([self.got(20), self.got(7), self.got(7, [self.R])], [(7, True), (7, False), (30, True)])
        self.assertEqual([self.got(20, [self.L, self.R]), self.got(20, [None]), self.got(None)], [(None, False)] * 3)
    def test_no_saved_k(self):
        self.spool["k"] = {}
        self.assertEqual([self.got(20), self.got(9), self.got(30), self.got(-1)], [(20, False), (-1, True), (-1, True), (-1, False)])
    def test_reused_number_and_renamed_profile(self):
        self.profiles[0] = self.prof(7, "PCTG Black", .015, "X1"); self.assertEqual(self.got(7), (-1, True))
        self.profiles[0] = self.prof(12, "sunlu-black", .02); self.assertEqual(self.got(7), (12, True))
        self.profiles[0] = self.prof(13, "Other", .015); self.assertEqual(self.got(7), (13, True))
    def test_reads_nozzle_from_gcode(self):
        cfg = "; filament_ids = A;B;A\n; filament_colour = #000000;#FFFFFF;#000000\n; filament_type = PLA;PLA;PLA\n; filament used [g] = 5.0,2.0,1.0\n"
        two = "; filament_map = 1,2,2\n; physical_extruder_map = 1,0\n; nozzle_diameter = 0.4,0.6\n; nozzle_volume_type = Standard,High Flow\n"
        with tempfile.TemporaryDirectory() as d:
            def need(text):
                with open(os.path.join(d, "g"), "w") as fh: fh.write(cfg + text)
                return [(f["grams"], f["nozzles"]) for f in m.parse_gcode(os.path.join(d, "g"))]
            self.assertEqual(need(two), [(6.0, [[1, "HS00-0.4"], [0, "HH00-0.6"]]), (2.0, [[0, "HH00-0.6"]])])
            self.assertEqual(need("; nozzle_diameter = 0.4\n")[1], (2.0, [[0, "HS00-0.4"]]))
            self.assertEqual(need("; nozzle_diameter = 0.4,0.4\n")[1], (2.0, [None]))
    def test_reads_newest_from_log(self):
        def ln(msg, dev="P"): return b"[info] x:parse_json: dev_id=%s, origin playload=%s\n" % (dev.encode(), json.dumps({"print": msg}).encode())
        def ams(i): return {"command": "push_status", "gcode_state": "IDLE", "ams": {"ams": [{"id": "0", "tray": [{"id": "2", "cali_idx": i}]}]}}
        def get(size, i, k): return {"command": "extrusion_cali_get", "nozzle_diameter": size, "filaments": [{"cali_idx": i, "extruder_id": 1, "nozzle_id": "HS00-" + (size or "0.4"), "nozzle_diameter": size or "0.4", "filament_id": "OFHmPYRy", "k_value": k, "name": "n"}]}
        old, m.LOG_CHUNK = m.LOG_CHUNK, 50
        try:
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(m.SyncError): m.read_printer(d, "P", [])
                with open(os.path.join(d, "debug_a.log.0"), "wb") as fh:
                    fh.write(ln(get("0.4", 5, "0.9")) + ln(ams(1)) + ln(get("0.4", 5, "0.015")) + ln(ams(7)) + ln(ams(3), "OTHER") + b"cut off cali_idx {")
                got = m.read_printer(d, "P", [("0", "2")])
        finally: m.LOG_CHUNK = old
        self.assertEqual((got["held"], got["busy"]), ({("0", "2"): 7}, False))
        self.assertEqual([(p["index"], p["k"], p["filament_id"]) for p in got["profiles"]], [(5, .015, "GFSNL04")])
    def test_reads_k_from_store(self):
        k = json.dumps({"k_info": {"printers": {"P": {"extruders": {"1": {"diameters": {"0.4": {"nozzles": {"HS00-0.4": {"name": "n", "k_value": "0.015"}}}}}}}}}}).encode()
        raw = dump(line("3") + "\n" + line("13")) + b'{"path":"/store/SPOOLS.EXT/1/3.JSN","length":%d}\n' % len(k) + k + b"\n"
        s = m.parse_store(raw); self.assertEqual((s["3"]["k"], s["13"]["k"]), ({("P", 1, "HS00-0.4"): {"name": "n", "k": .015}}, {}))


class FakePrinter(threading.Thread):
    """Speaks the printer's side of MQTT over a socket pair."""
    def __init__(self, tray=-1, code="ok", state="FINISH", result="success", sticks=True, fid="OFHmPYRy", name="SUNLU Black"):
        super().__init__(daemon=True); self.mine, self.theirs = socket.socketpair(); self.sent, self.login = [], None
        self.tray, self.code, self.state, self.result, self.sticks, self.fid, self.name = tray, code, state, result, sticks, fid, name; self.start()
    def push(self, msg):
        raw = m.packet(0x30, m.text("device/P/report") + json.dumps({"print": msg}).encode())
        self.mine.sendall(raw[:7]); self.mine.sendall(raw[7:])
    def run(self):
        buf = b""
        while True:
            try: data = self.mine.recv(4096)
            except OSError: data = b""
            if not data: return self.mine.close()
            buf += data
            while m.unpack(buf):
                kind, body, buf = m.unpack(buf)
                if kind == 0x10: self.login = body; self.mine.sendall(m.packet(0x20, bytes([0, 0 if body.endswith(m.text(self.code)) else 5])))
                elif kind == 0x82: self.mine.sendall(m.packet(0x90, body[:2] + b"\0"))
                elif kind == 0x30:
                    n = int.from_bytes(body[:2], "big"); assert body[2:2 + n] == b"device/P/request"
                    group, q = next(iter(json.loads(body[2 + n:]).items())); c = q["command"]
                    self.push({"command": "push_status", "gcode_state": "RUNNING"}); self.push({"command": "extrusion_cali_sel", "sequence_id": "20001", "result": "fail"})
                    if c == "pushall": self.push({"command": "push_status", "gcode_state": self.state, "pad": "x" * 30000, "ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_info_idx": self.fid, "cali_idx": self.tray}]}]}})
                    elif c == "extrusion_cali_get": self.push({"command": c, "nozzle_diameter": q["nozzle_diameter"], "filaments": [{"cali_idx": 7, "extruder_id": 1, "nozzle_id": "HS00-0.4", "filament_id": "GFSNL04", "k_value": "0.015", "name": self.name}]})
                    else:
                        self.sent.append(q)
                        if self.result == "success" and self.sticks: self.tray = q["cali_idx"]
                        if self.result: self.push(dict(q, result=self.result, reason="no" if self.result == "fail" else ""))


class SetK(unittest.TestCase):
    setUp0, tearDown0 = Background.setUp, Background.tearDown
    def setUp(self):
        self.setUp0(); self.old_sleep, m.time.sleep = m.time.sleep, lambda s: None; self.old_printer = m.Printer
        self.cfg.update(k_preview=True, printer_ip="1.2.3.4", printer_code="ok"); self.con.sl[0].update(slot="2", label="A3")
        self.row = {"slot": "A3", "spool": "3", "name": "", "now": 20, "now_text": "Red", "nozzle": "", "want": 7, "want_text": "0.015 SUNLU Black", "change": True, "why": "",
                    "dev": "P", "unit": "0", "tray": "2", "filament_id": "GFSNL04", "nozzle_key": [1, "HS00-0.4"], "size": "0.4", "want_name": "SUNLU Black"}
    def tearDown(self): m.time.sleep, m.Printer = self.old_sleep, self.old_printer; self.tearDown0()
    def press(self, change=None, **kw):
        fake = FakePrinter(**kw); real = self.old_printer
        m.Printer = lambda host, code, dev: real(host, code, dev, sock=fake.theirs)
        self.w.k = {"k": {"rows": [dict(self.row, **(change or {}))], "text": ""}}; self.w.do_k(None)
        return self.posts[-1]["k"], fake
    def test_sets_and_confirms(self):
        k, f = self.press(); r = k["rows"][0]
        self.assertEqual((r["why"], r["change"], r["now"]), ("Set", False, 7)); q = f.sent[0]; self.assertEqual(len(f.sent), 1)
        self.assertEqual({x: q[x] for x in q if x != "sequence_id"}, {"command": "extrusion_cali_sel", "cali_idx": 7, "filament_id": "OFHmPYRy", "nozzle_diameter": "0.4", "ams_id": 0, "slot_id": 2, "tray_id": 2})
        k, f = self.press({"want": -1, "want_name": ""}, tray=9); self.assertEqual((f.sent[0]["cali_idx"], k["rows"][0]["why"]), (-1, "Set"))
    def test_sends_nothing_when_things_changed(self):
        for change, kw, why in (({}, {"state": "RUNNING"}, "A print is running"), ({}, {"tray": 7}, "Already set"), ({}, {"fid": "GFG00"}, "slot has changed"), ({"spool": "50"}, {}, "slot has changed"),
                                ({}, {"name": "PCTG"}, "profiles on the printer have changed"), ({}, {"code": "other"}, "refused the login")):
            k, f = self.press(change, **kw); self.assertEqual(f.sent, []); self.assertIn(why, k["text"])
    def test_does_not_claim_success(self):
        for kw, why in (({"result": "fail"}, "refused the change: no"), ({"sticks": False}, "not confirmed")):
            k, f = self.press(**kw); self.assertIn(why, k["text"]); self.assertTrue(k["rows"][0]["change"])
        self.cfg["printer_code"] = ""; k, f = self.press(); self.assertIn("access code", k["text"]); self.assertFalse(k["ready"]); self.assertIsNone(f.login)
    def test_window(self):
        opened = []; win = types.SimpleNamespace(is_open=lambda: True, post=opened.append); row = dict(self.row); busy = [False]
        old = m.read_printer, m.plan_k, m.open_popup, m._popup; m.read_printer = lambda *a: {"busy": busy[0]}; m.plan_k = lambda *a: [dict(row)]
        m.open_popup = lambda: opened.append("open"); fits = [{"fits": [{"printer": "P"}]}]; go = lambda: (opened.clear(), self.notes.clear(), self.w.preview_k(fits, []), (list(opened), len(self.notes)))[-1]
        try:
            self.assertEqual(go(), (["open"], 0)); self.assertEqual(go(), ([], 1))  # the same change is not offered twice
            row["want"] = 8; busy[0] = True; self.assertEqual(go(), ([], 1)); busy[0] = False; self.assertEqual(go(), (["open"], 0))
            row["change"] = False; self.assertEqual(go(), ([], 0)); row["change"] = True; self.assertEqual(go(), (["open"], 0))
            self.w.offered = None; self.cfg["k_popup"] = False; self.assertEqual(go(), ([], 1)); self.cfg["k_popup"] = True
            self.cfg["printer_code"] = ""; self.assertEqual(go(), ([], 1)); self.cfg["printer_code"] = "ok"
            m.open_popup = lambda: 1 / 0; self.assertEqual(go(), ([], 1))
            m._popup = win; opened.clear(); self.w.do_k_show(None); m.post({"msg": "x"}); self.assertEqual([list(x) for x in opened], [["k"]])
        finally: m.read_printer, m.plan_k, m.open_popup, m._popup = old
    def test_pages_ask_first(self):
        asked, deny = [], []; old, m.sys = m.sys, types.SimpleNamespace(audit=lambda e, c, h, p: asked.append((e, h, p)) or (deny and deny.pop()()))
        def no(): raise PermissionError()
        def go(*a, d=False): asked.clear(); deny.extend([no] * d); m.start(*a); return [x[1:] for x in asked], m._jobs.get_nowait()
        try:
            self.assertEqual(go("k"), ([("1.2.3.4", 8883)], ("k", None))); self.assertEqual(asked[0][0], "http.client.connect")
            self.assertEqual(go("k", d=True)[1], ("denied", ("k", "1.2.3.4")))
            self.assertEqual(go("apply", [["3", "add"]]), ([("x", 443)], ("apply", [["3", "add"]]))); self.assertEqual(go("show", [], d=True)[1], ("denied", ("show", "x")))
            both = [("x", 443), ("1.2.3.4", 8883)]; self.assertEqual(go("show", []), (both, ("show", [])))
            deny.append(no); real = m.allowed; m.allowed = lambda h, p: (h == "x" and (asked.append(("", h, p)) or True)) or real(h, p)
            try: self.assertEqual([go("show", []), go("show", [])], [(both, ("show", [])), (both[:1], ("show", []))])  # a no is not asked again
            finally: m.allowed = real; m._refused.clear()
            asked.clear(); m.popup_message({"do": "k"}); self.assertEqual((asked, m._jobs.get_nowait()), ([], ("k", None)))
            self.cfg.update(console_url="", printer_ip=""); self.assertEqual([go("k")[0], go("show", [])], [[], ([], ("show", []))])
        finally: m.sys = old
        self.w.k = {"k": {"rows": [self.row], "text": ""}}; self.w.do_denied(("k", "1.2.3.4")); self.assertIn("Nothing was sent", self.posts[-1]["k"]["text"])
        self.w.do_denied(("show", "x")); self.assertEqual((self.posts[-1]["bad"], self.posts[-1]["msg"]), (True, ""))
    def test_addresses_survive_an_install(self):
        base = os.path.join(self.dir.name, "orca_plugins"); store = os.path.join(base, "plugin_data", "spoolease_sync"); os.makedirs(store)
        old = m.HERE, m._storage; m.HERE, m._storage = os.path.join(base, "spoolease_sync.py"), store
        try:
            self.assertEqual(m.hosts_at_load(), []); self.w.remember_hosts(); self.assertEqual(m.hosts_at_load(), ["https://x", "https://1.2.3.4"])
            self.cfg["k_preview"] = False; self.w.remember_hosts(); self.assertEqual(m.hosts_at_load(), ["https://x"])
            for bad in ("{", "5", '["", 3]'):
                with open(os.path.join(store, "hosts.json"), "w") as fh: fh.write(bad)
                self.assertEqual(m.hosts_at_load(), [])
        finally: m.HERE, m._storage = old
    def test_ht_slot_number(self):
        sent = []; p = types.SimpleNamespace(ask=lambda g, b, w: sent.append(b) or {"result": "success"}); m.Printer.select(p, "129", "0", -1, "X", "0.4")
        self.assertEqual((sent[0]["ams_id"], sent[0]["slot_id"], sent[0]["tray_id"]), (129, 0, 516))
    def test_long_packets(self):
        for n in (0, 127, 128, 16383, 16384, 2097152):
            raw = m.packet(0x30, b"x" * n); self.assertEqual(m.unpack(raw + b"yz"), (0x30, b"x" * n, b"yz")); self.assertIsNone(m.unpack(raw[:-1]))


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
        def request(network, threading):  # OrcaSlicer 2.5.5 only takes URLs with a host
            if not all(u.startswith(("http://", "https://")) and m.urllib.parse.urlsplit(u).hostname for u in network): raise ValueError("requires an http:// or https:// URL")
            perms.update(network=network, threading=threading)
        fake.request_permissions = request
        fake.LifecycleEvent = ns(GCodeExportFinished=1, SliceStarted=2)
        fake.register_capability, fake.ExecutionResult = reg.append, ns(success=lambda *a: "ok")
        sys.modules["orca"] = fake
        try:
            import importlib.util
            sp = importlib.util.spec_from_file_location("as_plugin", m.__file__); p = importlib.util.module_from_spec(sp); sp.loader.exec_module(p)
            cloud = "https://api.bambulab.com"
            for found, asked in ((["bare"], [cloud]), (["https://x"], [cloud, "https://x"])):
                reg.clear(); p.hosts_at_load = lambda: found; p.SpoolEasePlugin().register_capabilities(); self.assertEqual(perms["network"], asked)
            self.assertEqual([c().get_name() for c in reg], ["SpoolEase", "SpoolEase sync", "SpoolEase check"])
            self.assertEqual(p.SpoolEaseCheck().execute(ns(gcode_path="nope")), "ok")
            p.SpoolEasePage().on_message({"do": "apply", "picks": [["3", "update"]]}); p.SpoolEasePage().on_message({"do": "stop"})
            self.assertEqual((p._jobs.get_nowait(), p._jobs.empty()), (("apply", [["3", "update"]]), True))
            for e in (2, 1): p.SpoolEaseSync().on_lifecycle_event(e, None)
            self.assertEqual((p._jobs.get_nowait(), p._jobs.empty()), (("sliced", None), True))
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
