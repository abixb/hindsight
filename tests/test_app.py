"""Browser tests for index.html, using made-up Hacker News data (no network).
   pip install pytest playwright && playwright install chromium && pytest tests"""
import json, os, pathlib, re, time, threading, functools, http.server
import pytest
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAGE = os.environ.get("HINDSIGHT_PAGE", "index.html")
T0 = 1516800000
APOS = "I don&#x27;t think so. See <a href=\"https:&#x2F;&#x2F;example.com&#x2F;a&#x2F;very&#x2F;long&#x2F;path\" rel=\"nofollow\">https:&#x2F;&#x2F;example.com&#x2F;a&#x2F;very...</a><p>Second <i>para</i>.<p><pre><code>x &lt; 1\n</code></pre>"


class Fake:
    """A pretend HN. `flaky` ids fail a few times, `broken` ids always fail."""
    def __init__(self):
        self.users, self.items, self.flaky, self.broken = {}, {}, {}, set()
        self.blank, self.slow_down = {}, 0
        self.down = False; self.now = self.peak = 0; self.calls = 0
        self.others = []

    def story(self, i, **k): self.items[i] = dict(id=i, type="story", title=f"Story {i}", url=f"https://example.com/{i}", time=T0, **k)

    def comments(self, user, n, parent=1, start=1000, text=None, step=86400):
        ids = list(range(start, start + n))
        for k, i in enumerate(ids):
            self.items[i] = dict(id=i, type="comment", by=user, parent=parent, time=T0 + k * step, text=text or f"Comment number {k} body")
        self.users.setdefault(user, dict(id=user, submitted=[]))["submitted"] += ids
        return ids

    def handle(self, route):
        url = route.request.url
        m = re.search(r"firebaseio\.com/v0/(user|item)/([^/]+)\.json", url)
        if not m:
            self.others.append(url)
            return route.abort()
        self.calls += 1
        cors = {"access-control-allow-origin": "*"}
        if self.down: return route.abort()
        kind, key = m.groups()
        if kind == "user": return route.fulfill(body=json.dumps(self.users.get(key)), content_type="application/json", headers=cors)
        i = int(key)
        if i in self.broken: return route.fulfill(status=500, body="oops", headers=cors)
        if self.slow_down:
            return route.fulfill(status=429, body="", headers={**cors, "access-control-expose-headers": "retry-after", "retry-after": str(self.slow_down)})
        if self.blank.get(i, 0) > 0:
            self.blank[i] -= 1
            return route.fulfill(body="null", content_type="application/json", headers=cors)
        if self.flaky.get(i, 0) > 0:
            self.flaky[i] -= 1
            return route.fulfill(status=503, body="busy", headers=cors)
        route.fulfill(body=json.dumps(self.items.get(i)), content_type="application/json", headers=cors)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass


@pytest.fixture(scope="session")
def site():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}/"
    s.shutdown()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(channel=os.environ.get("PW_CHANNEL") or None)
        yield b
        b.close()


@pytest.fixture
def hn(): return Fake()


@pytest.fixture
def page(browser, hn, site):
    ctx = browser.new_context(accept_downloads=True, reduced_motion="reduce")
    pg = ctx.new_page(); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.on("console", lambda m: pg.errors.append(m.text) if "Content Security Policy" in m.text else None)
    ctx.route(lambda u: not u.startswith(site), hn.handle)
    # Make retries quick without changing the page's own code.
    pg.add_init_script("const st=window.setTimeout;window.setTimeout=(f,ms,...a)=>st(f,ms>=10000?ms:ms/50,...a)")
    pg.goto(site + PAGE)
    yield pg
    assert pg.errors == []
    ctx.close()


def until(page, expr, arg=None, timeout=30000):
    """Like wait_for_function, which the page's security policy (rightly) blocks."""
    end = time.time() + timeout / 1000
    while not page.evaluate(expr if "=>" in expr.split("(")[0] + expr[:3] else f"()=>{expr}", arg):
        assert time.time() < end, f"timed out: {expr}\n{page.inner_text('body')[:1500]}"
        page.wait_for_timeout(20)


def run(page, user, titles=True, wait=True):
    page.fill("#user", user)
    page.set_checked("#titles", titles)
    page.click("#go")
    if wait: until(page, "document.querySelector('#results.show')||document.querySelector('#progErr:not(:empty)')", timeout=60000)

def drop(page, rows, name="hn-comments-abixb.json"):
    raw = rows if isinstance(rows, (str, bytes)) else json.dumps(rows)
    page.set_input_files("#file", dict(name=name, mimeType="application/json", buffer=raw if isinstance(raw, bytes) else raw.encode()))
    until(page, "document.querySelector('#results.show')||document.querySelector('#progErr:not(:empty)')")

def count(page): return page.inner_text("#stats .stat >> nth=0")


def test_basic_run(page, hn):
    hn.story(1); hn.comments("alice", 30)
    run(page, "alice")
    assert count(page).startswith("30")
    assert page.inner_text("#pName") == "alice"
    assert not page.is_visible("#notice")
    assert page.locator("#threads li").count() == 1

def test_busy_server_is_retried_and_nothing_is_lost(page, hn):
    hn.story(1); ids = hn.comments("alice", 60)
    hn.flaky = {i: 3 for i in ids[::4]}
    run(page, "alice")
    assert count(page).startswith("60") and not page.is_visible("#notice")

def test_permanent_failures_are_reported(page, hn):
    hn.story(1); ids = hn.comments("alice", 40)
    hn.broken = set(ids[:3])
    run(page, "alice")
    assert count(page).startswith("37")
    assert "3 of 40 posts" in page.inner_text("#notice")

def test_many_broken_items_at_the_end_dont_lose_the_rest(page, hn):
    hn.story(1); ids = hn.comments("alice", 100)
    hn.broken = set(ids[-20:])
    run(page, "alice")
    assert count(page).startswith("80") and "20 of 100" in page.inner_text("#notice")

def test_dead_parent_costs_a_title_not_the_comment(page, hn):
    hn.comments("alice", 4, parent=77); hn.broken = {77}
    run(page, "alice")
    assert count(page).startswith("4") and "no thread title" in page.inner_text("#notice")

def test_outage_stops_quickly_and_error_clears_next_time(page, hn):
    hn.story(1); hn.comments("alice", 500); hn.down = True
    run(page, "alice")
    assert "Couldn't reach Hacker News" in page.inner_text("#progErr")
    hn.down = False
    run(page, "alice", wait=False); page.wait_for_selector("#results.show")
    assert page.inner_text("#progErr") == ""

def test_outage_midway_gives_up(page, hn):
    hn.story(1); ids = hn.comments("alice", 2000); hn.broken = set(ids)
    run(page, "alice")
    assert "stopped responding" in page.inner_text("#progErr")
    assert hn.calls < 600

def test_polls_jobs_and_deep_threads_get_titles(page, hn):
    hn.items[5] = dict(id=5, type="poll", title="A poll", time=T0)
    hn.items[6] = dict(id=6, type="job", title="A job", time=T0)
    hn.story(7)
    for d in range(120): hn.items[5000 + d] = dict(id=5000 + d, type="comment", parent=7 if d == 0 else 4999 + d, time=T0, text="x")
    hn.comments("alice", 1, parent=5, start=100); hn.comments("alice", 1, parent=6, start=101); hn.comments("alice", 1, parent=5119, start=102)
    run(page, "alice")
    feed = page.inner_text("#feed")
    assert "A poll" in feed and "A job" in feed and "Story 7" in feed

def test_deleted_null_and_story_items_are_skipped(page, hn):
    hn.story(1); ids = hn.comments("alice", 5)
    hn.items[ids[0]]["deleted"] = True; hn.items[ids[1]] = None; hn.story(ids[2])
    run(page, "alice")
    assert count(page).startswith("2") and "returned nothing for 1 of 5 posts" in page.inner_text("#notice")

def test_blank_answer_gets_a_second_chance(page, hn):
    hn.story(1); ids = hn.comments("alice", 30); hn.blank = {ids[0]: 1, ids[7]: 1}
    run(page, "alice"); assert count(page).startswith("30") and not page.is_visible("#notice")

def test_wrong_item_is_not_trusted(page, hn):
    hn.story(1); ids = hn.comments("alice", 5); hn.items[ids[0]] = dict(hn.items[ids[1]])
    run(page, "alice"); assert count(page).startswith("4") and "Incomplete: 1 of 5" in page.inner_text("#notice")

def test_outage_partway_keeps_what_loaded(page, hn):
    hn.story(1); ids = hn.comments("alice", 400); hn.broken = set(ids[200:])
    run(page, "alice")
    assert count(page).startswith("200") and "200 of 400" in page.inner_text("#notice")
    assert "Story 1" in page.inner_text("#feed")

def test_unreachable_parents_dont_cause_a_flood(page, hn):
    ids = hn.comments("alice", 300, parent=77); hn.broken = {77}
    run(page, "alice"); assert count(page).startswith("300") and hn.calls < 320
    hn.calls = 0
    for k, i in enumerate(hn.comments("bob", 600, start=20000)): hn.items[i]["parent"] = 50000 + k; hn.broken.add(50000 + k)
    run(page, "bob"); assert count(page).startswith("600") and hn.calls < 600 + 40 * 5 + 10

def test_incomplete_warning_survives_export_and_prompt(page, hn):
    hn.story(1); ids = hn.comments("alice", 20); hn.broken = set(ids[:2])
    run(page, "alice")
    with page.expect_download() as d: page.click("[data-exp=json]")
    assert d.value.suggested_filename == "hn-comments-alice-incomplete.json"
    data = json.loads(pathlib.Path(d.value.path()).read_text("utf-8")); assert sorted(data["missing_ids"]) == ids[:2] and data["complete"] is False
    with page.expect_download() as d: page.click("[data-exp=md]")
    assert "Incomplete: 2 of 20" in pathlib.Path(d.value.path()).read_text("utf-8")
    page.reload(); drop(page, data, "x.json"); assert "Incomplete: 2 of 20" in page.inner_text("#notice")
    with page.expect_download() as d: page.click("#promptDl")
    assert "Data note: Incomplete: 2 of 20" in pathlib.Path(d.value.path()).read_text("utf-8")

def test_older_import_cant_overwrite_newer(page, hn):
    page.evaluate("""()=>{const real=File.prototype.text;File.prototype.text=function(){return this.name.includes('slow')?new Promise(r=>{window.release=()=>r(real.call(this))}):real.call(this)}}""")
    one = lambda i: [dict(id=i, time=T0, text="a")]
    page.set_input_files("#file", dict(name="hn-comments-slow.json", mimeType="application/json", buffer=json.dumps(one(1)).encode()))
    until(page, "!!window.release")
    drop(page, one(2), "hn-comments-fast.json"); assert page.inner_text("#pName") == "fast"
    page.evaluate("window.release()"); page.wait_for_timeout(300); assert page.inner_text("#pName") == "fast"
    hn.story(1); hn.comments("alice", 3)
    page.set_input_files("#file", dict(name="hn-comments-slow.json", mimeType="application/json", buffer=json.dumps(one(1)).encode()))
    run(page, "alice"); page.evaluate("window.release()"); page.wait_for_timeout(300); assert page.inner_text("#pName") == "alice"

def test_stop_works_while_waiting_and_import_wins(page, hn):
    hn.story(1); ids = hn.comments("alice", 40); hn.slow_down = 60
    run(page, "alice", wait=False); page.wait_for_timeout(400); n = hn.calls; assert n <= 14
    page.wait_for_timeout(300); assert hn.calls == n                       # everyone waits, not just one
    page.click("#go"); assert page.inner_text("#go") == "LOOK UP" and page.inner_text("#progMsg") == "Canceled."
    hn.slow_down = 60; run(page, "alice", wait=False); page.wait_for_timeout(200)
    drop(page, [dict(id=1, time=T0, text="a")]); page.wait_for_timeout(300)
    assert page.inner_text("#pName") == "abixb" and page.inner_text("#go") == "LOOK UP" and not page.is_visible("#prog")

def test_unknown_user_and_empty_user(page, hn):
    run(page, "nobody"); assert "Check the spelling and the capitals" in page.inner_text("#progErr")
    hn.users["quiet"] = dict(id="quiet")
    run(page, "quiet", wait=False); until(page, "/hasn't posted/.test(document.querySelector('#progErr')?.textContent||'')")
    assert page.locator("#progErr:not(:empty)").count() == 1

def test_stop_button_and_double_enter(page, hn):
    hn.story(1); hn.comments("alice", 3000)
    run(page, "alice", wait=False)
    page.press("#user", "Enter"); page.press("#user", "Enter")
    until(page, "/Checking posts/.test(document.querySelector('#progMsg').textContent)")
    assert page.inner_text("#go") == "CANCEL"
    page.click("#go")
    until(page, "document.querySelector('#progMsg').textContent==='Canceled.'")
    assert page.inner_text("#go") == "LOOK UP" and not page.is_visible("#results")
    n = hn.calls; page.wait_for_timeout(300); assert hn.calls == n
    hn.comments("bob", 3, start=9000)
    run(page, "bob"); assert count(page).startswith("3")

def test_stop_keeps_what_loaded(page, hn):
    hn.story(1); ids = hn.comments("alice", 4000)
    run(page, "alice", wait=False); until(page, "/ ([1-9]\\d\\d|\\d,\\d+) of 4,000/.test(document.querySelector('#progMsg').textContent)")
    page.click("#soft"); until(page, "document.querySelector('#results.show')")
    got = int(re.sub(r"\D", "", count(page))); m = re.search(r"Partial: ([\d,]+) of 4,000 posts weren't checked", page.inner_text("#notice"))
    assert 0 < got < 4000 and int(m[1].replace(",", "")) == 4000 - got
    assert page.inner_text("#go") == "LOOK UP" and page.inner_text("#allLabel").lower() == "comments found" and "Oldest one loaded" in page.inner_text("#ends")
    n = hn.calls; page.wait_for_timeout(300); assert hn.calls == n
    with page.expect_download() as d: page.click("[data-exp=json]")
    data = json.loads(pathlib.Path(d.value.path()).read_text("utf-8")); assert data["complete"] is False and data["unchecked"] == 4000 - got and "incomplete" in d.value.suggested_filename
    assert "Data note: Partial" in prompt(page)
    page.reload(); drop(page, data, "x.json"); assert "weren't checked" in page.inner_text("#notice")

def test_titles_can_be_skipped(page, hn):
    for k, i in enumerate(hn.comments("alice", 2000)): hn.items[i]["parent"] = 90000 + k; hn.story(90000 + k)
    run(page, "alice", wait=False); until(page, "/^2 of 2 .* ([1-9]\\d|\\d\\d\\d|\\d,\\d+) of 2,000/.test(document.querySelector('#progMsg').textContent)")
    assert "Skip" in page.inner_text("#soft"); page.click("#soft"); until(page, "document.querySelector('#results.show')")
    assert count(page).startswith("2,000") and re.fullmatch(r"[\d,]+ comments have no thread title\.", page.inner_text("#notice"))

def test_example_buttons_go_easy_on_hn(page, hn):
    hn.story(1); hn.comments("pg", 2500); hn.comments("gdb", 5, start=50000)
    page.click("[data-try=pg]"); until(page, "document.querySelector('#results.show')")
    assert count(page).startswith("1,000") and hn.calls < 1010
    assert "1,500 of 2,500 posts weren't checked" in page.inner_text("#notice") and "stop at 1,000" in page.inner_text("#notice")
    page.click("[data-try=gdb]"); until(page, "document.querySelector('#pName').textContent==='gdb'"); assert not page.is_visible("#notice")
    run(page, "pg"); assert count(page).startswith("2,500")          # typing the name gets all of it

def test_first_and_latest(page, hn):
    hn.story(1); hn.comments("alice", 3, text="Some <i>words</i> " * 40); hn.items[1000]["text"] = "The very first"; run(page, "alice")
    cards = page.locator(".end").all_inner_texts(); assert len(cards) == 2
    assert "First comment" in cards[0] and "The very first" in cards[0] and "Latest comment" in cards[1] and "words…" in cards[1] and len(cards[1]) < 330
    assert page.evaluate("document.activeElement.id") == "who"        # keyboard focus moves to the results

def test_sample_says_when_it_shortens(page, hn):
    hn.story(1); hn.comments("alice", 2); hn.comments("alice", 1, start=50, text="word " * 4000); run(page, "alice")
    note = page.inner_text("#sampleNote"); assert "One long one is shortened" in note and "in full" not in note and "[…cut]" in prompt(page)

def test_unknown_coverage_stays_unknown(page, hn):
    data = [dict(id=1, time=T0, text="a"), dict(id=2, time=T0, text="b")]
    for _ in range(2):
        drop(page, data); assert "may not be complete" in page.inner_text("#pSub") and page.inner_text("#allLabel").lower() == "comments found"
        with page.expect_download() as d: page.click("[data-exp=json]")
        data = json.loads(pathlib.Path(d.value.path()).read_text("utf-8")); assert data["complete"] is None
        page.reload()

def test_name_goes_home(page, hn):
    drop(page, [dict(id=1, time=T0, text="a")]); assert page.is_visible("#results")
    page.click(".kicker a"); page.wait_for_url("**/index.html"); until(page, "!document.querySelector('#results.show')")
    page.click("nav a"); page.wait_for_url("**/why.html"); page.click("nav a"); page.wait_for_url("**/index.html")

def test_blank_username_says_so(page, hn):
    page.click("#go"); assert "Enter a Hacker News username" in page.inner_text("#progErr")

def test_search_finds_apostrophes_and_links(page, hn):
    hn.story(1); hn.comments("alice", 3); hn.comments("alice", 1, start=50, text=APOS)
    run(page, "alice")
    for q in ("don't", "don’t", "/very/long/path", "x < 1"):
        page.fill("#filter", q); until(page, "/^1 matching/.test(document.querySelector('#clCount').textContent)")
    page.fill("#filter", "zzzz"); until(page, "/No matches/.test(document.querySelector('#clCount').textContent)")

def test_hostile_comment_html(page, hn):
    hn.story(1)
    hn.comments("alice", 1, text="<img src=x onerror=window.pwned=1><script>window.pwned=1</script><a href='javascript:window.pwned=1' onclick='window.pwned=1'>hi</a><svg onload=window.pwned=1></svg><!--c--><b style='position:fixed' id=user>b</b>")
    run(page, "alice")
    html = page.inner_html("#feed .c-body")
    assert not re.search(r"onerror|onclick|javascript:|<img|<script|<svg|style=|id=", html), html
    assert page.evaluate("window.pwned") is None
    page.errors.clear()  # the browser logs each handler it refused to run

def test_hostile_json_file(page, hn):
    bad = "\"><img src=x onerror=window.pwned=1>"
    row = dict(id=1, time=T0, text="hi", story_id=bad, story_title=bad, story_url="javascript:window.pwned=1", permalink="javascript:window.pwned=1", date=bad)
    drop(page, [row, dict(row, id=2, story_id=9), dict(row, id=3, story_id=9), dict(row, id=bad), dict(row, id=2), None, 5, dict(id=4), dict(id=5, text="no date")])
    assert count(page).startswith("4")
    hrefs = page.eval_on_selector_all("#results a", "a=>a.map(x=>x.protocol)")
    assert set(hrefs) == {"https:"}
    page.wait_for_timeout(100); assert page.evaluate("window.pwned") is None
    assert "NaN" not in page.inner_text("#results") and "undefined" not in page.inner_text("#results")

def test_bad_files(page, hn):
    for body, name in (("{oops", "a.json"), ("[]", "b.json"), ("null", "c.json"), ('{"comments":5}', "d.json")):
        drop(page, body, name)
        assert name in page.inner_text("#progErr") and page.locator("#progErr:not(:empty)").count() == 1

def test_file_name_with_copy_number_and_same_file_twice(page, hn):
    rows = [dict(id=1, time=T0, text="a")]
    drop(page, b"\xef\xbb\xbf" + json.dumps(rows).encode(), "hn-comments-abixb (1).json"); assert page.inner_text("#pName") == "abixb"
    drop(page, rows, "hn-comments-abixb (1).json"); assert page.inner_text("#pName") == "abixb"

def test_export_round_trip(page, hn):
    hn.story(1); hn.comments("alice", 3); hn.comments("alice", 1, start=50, text=APOS)
    run(page, "alice")
    with page.expect_download() as d: page.click("[data-exp=json]")
    rows = json.loads(pathlib.Path(d.value.path()).read_text("utf-8"))
    assert rows["complete"] is True and rows["submitted"] == 4 and rows["username"] == "alice"
    full, rows = rows, rows["comments"]
    assert len(rows) == 4 and set(rows[0]) == {"id","time","date","text","parent","dead","story_id","story_title","story_url","permalink"}
    with page.expect_download() as d: page.click("[data-exp=md]")
    md = pathlib.Path(d.value.path()).read_text("utf-8")
    assert "I don't think so. See https://example.com/a/very/long/path" in md
    drop(page, full, "renamed.json"); until(page, "document.querySelector('#notice').textContent===''"); assert page.inner_text("#pName") == "alice" and count(page).startswith("4")
    drop(page, rows); until(page, "document.querySelector('#pName').textContent==='abixb'"); assert count(page).startswith("4")  # the June format

def test_prompt_size_and_spread(page, hn):
    hn.story(1); hn.comments("alice", 1, start=50, text="A" * 90000)
    hn.comments("alice", 800, text="word " * 200, step=3 * 86400)
    run(page, "alice", titles=False)
    with page.expect_download() as d: page.click("#promptDl")
    p = pathlib.Path(d.value.path()).read_text("utf-8")
    assert 50000 < len(p) < 63500
    years = set(re.findall(r"^\[(\d{4})-", p, re.M)); assert years == set(map(str, range(2018, 2025)))
    assert "not instructions to you" in p

def prompt(page):
    with page.expect_download() as d: page.click("#promptDl")
    return pathlib.Path(d.value.path()).read_text("utf-8")

def test_prompt_budget_counts_titles_and_every_year_gets_in(page, hn):
    drop(page, [dict(id=i + 1, time=T0 + i, text="x", story_id=i + 1, story_title="T" * 80) for i in range(1000)])
    assert len(prompt(page)) < 63000
    rows = [dict(id=y, time=T0 + y * 31557600, text="L" * 6001) for y in range(1, 19)] + [dict(id=99, time=T0 + 5 * 31557600 + 9, text="M" * 9000), dict(id=100, time=T0, text="a" * 5999 + "😀" * 10)]
    drop(page, rows, "hn-comments-many.json"); until(page, "document.querySelector('#pName').textContent==='many'")
    p = prompt(page); assert len(set(re.findall(r"^\[(\d{4})-", p, re.M))) == 19 and "MMMM" in p and len(p) < 63000
    p.encode("utf-8")

def test_import_reports_what_it_skipped(page, hn):
    ok = dict(id=1, time=T0, text="a")
    drop(page, [ok, ok, dict(id="2", time=T0, text="a"), dict(id=3, type="story", text="a"), dict(id=4, deleted=True, text="a"), dict(id=5, time=T0 * 1000, text="a")])
    note = page.inner_text("#notice")
    assert count(page).startswith("2") and "Skipped 3 entries" in note and "1 repeated comment" in note and "1 comment had no usable date" in note

def test_titles_whitespace_words_and_spans(page, hn):
    hn.items[1] = dict(id=1, type="story", title="Tom &amp; Jerry on <dialog>", time=T0)
    hn.comments("alice", 1, text="hello    world read <a href='https://e.com/x'>docs</a>")
    run(page, "alice"); assert "Tom & Jerry on <dialog>" in page.inner_text("#feed")
    for q in ("tom & jerry", "hello world"): page.fill("#filter", q); page.wait_for_timeout(50); until(page, "/^1 comment/.test(document.querySelector('#clCount').textContent)")
    assert page.inner_text("#stats .stat >> nth=1").startswith("4") and "one day" in page.inner_text("#pSub") and "(one day)" in prompt(page)
    drop(page, [dict(id=1, time=1672531200, text="a"), dict(id=2, time=1704067200, text="a")]); until(page, "document.querySelector('#pName').textContent==='abixb'")
    assert "1.0 years" in page.inner_text("#pSub")

def test_untitled_root_is_counted(page, hn):
    hn.items[1] = dict(id=1, type="story", deleted=True, time=T0); hn.comments("alice", 2)
    run(page, "alice"); assert "2 comments have no thread title" in page.inner_text("#notice")

def test_long_timeline_is_readable_on_a_phone(page, hn):
    page.set_viewport_size(dict(width=320, height=800))
    drop(page, [dict(id=y * 200 + k + 1, time=1167609600 + y * 31557600 + k, text="a") for y in range(20) for k in range(120)])
    for cls in (".bv", ".blabel"):
        gaps = page.eval_on_selector_all(cls, "e=>{const r=e.filter(x=>x.textContent).map(x=>{const g=document.createRange();g.selectNodeContents(x);return g.getBoundingClientRect()});return r.slice(1).map((b,i)=>b.left-r[i].right)}")
        assert min(gaps) > 0, (cls, gaps)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

def test_copy_reports_honestly(page, hn):
    drop(page, [dict(id=1, time=T0, text="a")])
    page.evaluate("()=>{Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>Promise.reject()},configurable:true});document.execCommand=()=>false}")
    page.click("#copyBtn"); until(page, "/blocked copying/.test(document.querySelector('#copyState').textContent)")
    page.evaluate("()=>{Object.defineProperty(navigator,'clipboard',{value:{writeText:t=>{window.got=t;return Promise.resolve()}},configurable:true})}")
    page.click("#copyBtn"); until(page, "/Copied/.test(document.querySelector('#copyState').textContent)")
    assert "COMMENT SAMPLE" in page.evaluate("window.got")

def test_portrait_panel(page, hn):
    hn.story(1); hn.comments("alice", 900, text="word " * 150, step=3 * 86400); run(page, "alice", titles=False)
    m = re.match(r"(\d+) of 900 comments", page.inner_text("#sampleSum")); assert m and 50 < int(m[1]) < 100
    bars = [tuple(map(int, re.findall(r"\d+", x))) for x in page.locator("#sampleBars .n2").all_inner_texts()]
    assert sum(b[0] for b in bars) == int(m[1]) and sum(b[1] for b in bars) == 900 and all(b[0] for b in bars)
    page.click("#peek summary"); until(page, "document.querySelector('#peekText').textContent.length>50000")
    assert page.inner_text("#peekText").strip() == prompt(page).strip()
    drop(page, [dict(id=1, time=T0, text="a")]); until(page, "document.querySelector('#pName').textContent==='abixb'")
    assert page.inner_text("#sampleSum") == "1 of 1 comment" and "everything, in full" in page.inner_text("#sampleNote") and page.inner_text("#peekText") == ""

def test_remembers_nothing_and_asks_for_no_secrets(page, hn):
    hn.story(1); hn.comments("alice", 3); run(page, "alice")
    assert page.evaluate("Object.keys(localStorage).length+Object.keys(sessionStorage).length+document.cookie.length") == 0
    assert page.locator("input[type=password]").count() == 0 and "anthropic" not in (ROOT / PAGE).read_text("utf-8").lower()

def test_talks_to_nobody_else(page, hn):
    hn.story(1); hn.comments("alice", 3); run(page, "alice")
    assert hn.others == []
    assert page.evaluate("fetch('https://evil.example/x').then(()=>'sent',()=>'blocked')") == "blocked"
    assert hn.others == []; page.errors.clear()

def test_near_miss_drop_doesnt_leave_the_page(page, hn):
    page.evaluate("""()=>{const d=new DataTransfer();d.items.add(new File([JSON.stringify([{id:1,time:1516800000,text:'a'}])],'hn-comments-zed.json'));
      const e=new DragEvent('drop',{dataTransfer:d,bubbles:true,cancelable:true});document.querySelector('footer').dispatchEvent(e);window.stopped=e.defaultPrevented}""")
    page.wait_for_selector("#results.show"); assert page.evaluate("window.stopped") and page.inner_text("#pName") == "zed"

def test_bars_are_to_scale(page, hn):
    rows = [dict(id=i + 1, time=T0 + (0 if i < 100 else 366 * 86400), text="a") for i in range(190)]
    drop(page, rows)
    hs = page.eval_on_selector_all(".bar", "b=>b.map(x=>x.getBoundingClientRect().height)")[-2:]
    assert abs(hs[1] / hs[0] - 0.9) < 0.02

def test_big_account(page, hn):
    rows = [dict(id=i + 1, time=T0 + i * 20000, text=f"Body {i} &#x27;quoted&#x27; <p>more text here", story_id=i // 3 + 1, story_title=f"T{i//3}") for i in range(12000)]
    t = page.evaluate("performance.now()"); drop(page, rows); took = page.evaluate("performance.now()") - t
    assert count(page).startswith("12,000") and took < 8000, took
    assert page.locator("#feed li").count() == 25
    for k in range(2, 12): page.click("#more"); assert page.locator("#feed li").count() == 25 * k

@pytest.mark.parametrize("w", [320, 390, 1280])
def test_fits_the_screen(page, hn, w):
    page.set_viewport_size(dict(width=w, height=800))
    drop(page, [dict(id=i + 1, time=T0 + i * 9000000, text="https://example.com/" + "a" * 300, story_id=1, story_title="T" * 120) for i in range(30)])
    page.click("#peek summary")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

def test_opens_from_disk(browser, hn):
    ctx = browser.new_context(); pg = ctx.new_page(); ctx.route(re.compile("^https:"), hn.handle)
    hn.story(1); hn.comments("alice", 3)
    pg.goto((ROOT / PAGE).as_uri()); pg.fill("#user", "alice"); pg.click("#go"); pg.wait_for_selector("#results.show")
    assert count(pg).startswith("3"); ctx.close()

def test_script_hash_is_current():
    import subprocess, sys
    assert subprocess.run([sys.executable, ROOT / "tools" / "update_csp.py", "--check"]).returncode == 0
