"""Tests for pull_hn.py against a small local server pretending to be HN."""
import http.server, json, pathlib, re, subprocess, sys, threading, time
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
T0 = 1516800000

# Runs the real script, pointed at the fake server and with short waits.
SHIM = "import sys,time,runpy;s=open(sys.argv[1],encoding='utf-8').read().replace('https://hacker-news.firebaseio.com/v0',sys.argv[2]);" \
       "import threading;w=threading.Event.wait;threading.Event.wait=lambda self,t=None:w(self,None if t is None else t/200);sys.argv=['pull_hn.py']+sys.argv[3:];exec(compile(s,'pull_hn.py','exec'),{'__name__':'__main__'})"


@pytest.fixture
def hn():
    class H(http.server.BaseHTTPRequestHandler):
        users, items, flaky, broken, calls = {}, {}, {}, set(), []
        blank, cut, lag = {}, {}, 0
        def log_message(self, *a): pass
        def do_GET(self):
            kind, key = re.search(r"/(user|item)/([^/]+)\.json", self.path).groups()
            H.calls.append(key)
            if key in H.broken or H.flaky.get(key, 0) > 0:
                H.flaky[key] = H.flaky.get(key, 0) - 1
                self.send_response(503); self.end_headers(); return
            if H.lag: time.sleep(H.lag)
            if H.cut.get(key, 0) > 0:
                H.cut[key] -= 1
                self.send_response(200); self.send_header("Content-Length", "20"); self.end_headers(); self.wfile.write(b'{"id":'); return
            if H.blank.get(key, 0) > 0:
                H.blank[key] -= 1
                self.send_response(200); self.send_header("Content-Length", "4"); self.end_headers(); self.wfile.write(b"null"); return
            body = json.dumps((H.users if kind == "user" else H.items).get(key)).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    H.url = f"http://127.0.0.1:{s.server_port}"
    H.items["1"] = dict(id=1, type="story", title="S", url="https://e.com", time=T0)
    H.items["2"] = dict(id=2, type="poll", title="P", time=T0)
    yield H
    s.shutdown()

def add(hn, n, parent=1, start=100):
    for i in range(start, start + n): hn.items[str(i)] = dict(id=i, type="comment", parent=parent, time=T0 + i, text="don&#x27;t ünï")
    hn.users.setdefault("alice", dict(id="alice", created=T0, submitted=[]))["submitted"] += list(range(start, start + n))

def pull(hn, tmp_path, *args):
    return subprocess.run([sys.executable, "-c", SHIM, str(ROOT / "pull_hn.py"), hn.url, *args], cwd=tmp_path, capture_output=True, text=True, timeout=120)

def rows(tmp_path, tag=""): return json.loads((tmp_path / f"hn-comments-alice{tag}.json").read_text("utf-8"))["comments"]

def test_complete(hn, tmp_path):
    add(hn, 120); add(hn, 1, parent=2, start=500); hn.flaky = {"105": 3, "110": 4}
    hn.items["101"]["deleted"] = True; hn.items["102"] = None
    r = pull(hn, tmp_path, "@alice"); assert r.returncode == 0, r.stderr
    got = rows(tmp_path); assert len(got) == 119 and got[0]["story_title"] == "P" and got[1]["story_title"] == "S"
    assert got == sorted(got, key=lambda x: -x["time"]) and not list(tmp_path.glob("*.part"))

def test_incomplete_is_reported(hn, tmp_path):
    add(hn, 60); hn.broken = {"100", "101"}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 2 and "INCOMPLETE: 2 of 60" in r.stderr and len(rows(tmp_path, "-incomplete")) == 58

def test_many_broken_at_the_end_keep_the_rest(hn, tmp_path):
    add(hn, 100); hn.broken = {str(i) for i in range(180, 200)}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 2 and len(rows(tmp_path, "-incomplete")) == 80

def test_outage_stops(hn, tmp_path):
    add(hn, 1500); hn.broken = {str(i) for i in range(100, 1600)}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 1 and "stopped responding" in r.stderr
    assert len(hn.calls) < 700 and not list(tmp_path.iterdir())

def test_bad_names(hn, tmp_path):
    assert "case-sensitive" in pull(hn, tmp_path, "Nobody").stderr
    for bad in ("../../x", "a b", ""): assert pull(hn, tmp_path, bad).returncode == 2
    assert not list(tmp_path.iterdir())

def test_no_titles_and_output(hn, tmp_path):
    add(hn, 3); r = pull(hn, tmp_path, "alice", "--no-titles", "-o", "x.json")
    assert r.returncode == 0 and json.loads((tmp_path / "x.json").read_text("utf-8"))["comments"][0]["story_title"] is None and "1" not in hn.calls

def test_blank_answers(hn, tmp_path):
    add(hn, 20); hn.blank = {"100": 1, "101": 99}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 0 and "returned nothing for 1 of 20" in r.stderr and len(rows(tmp_path)) == 19

def test_cut_off_reply_is_retried(hn, tmp_path):
    add(hn, 20); hn.cut = {"100": 2, "105": 1}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 0 and len(rows(tmp_path)) == 20

def test_outage_partway_keeps_what_loaded_and_the_old_file(hn, tmp_path):
    add(hn, 200); assert pull(hn, tmp_path, "alice").returncode == 0
    hn.broken = {str(i) for i in range(200, 300)}
    r = pull(hn, tmp_path, "alice"); assert r.returncode == 2 and len(rows(tmp_path, "-incomplete")) == 100 and len(rows(tmp_path)) == 200

def test_shared_parent_is_fetched_once(hn, tmp_path):
    add(hn, 60); hn.lag = 0.02
    assert pull(hn, tmp_path, "alice").returncode == 0 and hn.calls.count("1") == 1
    hn.calls.clear(); hn.broken = {"1"}
    assert pull(hn, tmp_path, "alice").returncode == 0 and hn.calls.count("1") == 5
