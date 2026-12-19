import asyncio
import http.client
import json
import os
import time
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import (
    ACE_EMPTY, ACE_ERROR, ACE_HANG, ACE_HD, ACE_HD_STALLED, ACE_LIVE, ACE_OK, open_hangs,
    playlists
)


def get(server, path, params=()):
    conn = http.client.HTTPConnection(urlsplit(server).netloc, timeout=15)
    conn.request("GET", f"{path}?{urlencode(params)}")
    response = conn.getresponse()
    response.conn = conn
    return response


def close(response):
    response.close()
    response.conn.close()


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_until(condition, timeout=5):
    deadline = time.time() + timeout
    while not condition():
        assert time.time() < deadline, "condición no cumplida a tiempo"
        time.sleep(0.05)


def streamlink(server, url, **extra):
    return get(server, "/streamlink/video", {"url": url, **extra})


# --- Compartir stream ---

def test_two_clients_share_one_process(server, starts):
    url = "http://ch/shared"
    a, b = streamlink(server, url), streamlink(server, url)
    data_a, data_b = a.read(50_000), b.read(50_000)
    assert len(starts(url)) == 1
    # Todo cliente empieza en un límite de paquete TS
    for data in (data_a, data_b):
        assert all(data[i] == 0x47 for i in range(0, len(data), 188))

    pid = starts(url)[0][0]
    close(a)
    time.sleep(1)
    assert alive(pid), "el proceso debe seguir mientras quede un cliente"
    assert b.read(10_000)
    close(b)
    wait_until(lambda: not alive(pid))


def test_returning_within_grace_reuses_process(server, starts):
    url = "http://ch/grace"
    a = streamlink(server, url)
    a.read(1000)
    close(a)
    time.sleep(0.2)
    b = streamlink(server, url)
    time.sleep(1)
    assert b.read(1000)
    assert len(starts(url)) == 1
    close(b)


def test_different_quality_is_another_process(server, starts):
    url = "http://ch/quality"
    responses = [streamlink(server, url, quality=q) for q in ("720p", "720", "", "best")]
    assert [q for _, q in starts(url)] == ["720p,best", "best"]
    for r in responses:
        close(r)


def test_mp4_is_not_shared(server, starts):
    url = "http://ch/mp4"
    a, b = streamlink(server, url), streamlink(server, url)
    assert a.read(12)[4:8] == b.read(12)[4:8] == b"ftyp"
    pids = [pid for pid, _ in starts(url)]
    assert len(pids) == 2
    close(a)
    close(b)
    wait_until(lambda: not any(alive(p) for p in pids))


def test_single_slow_client_is_not_dropped(server):
    r = streamlink(server, "http://ch/flood-one")
    r.read(1000)
    time.sleep(1.5)
    assert len(r.read(20_000_000)) == 20_000_000
    close(r)


def test_slow_client_does_not_block_others(server):
    url = "http://ch/flood-two"
    slow = streamlink(server, url)
    slow.read(1000)
    time.sleep(0.5)
    fast = streamlink(server, url)
    assert len(fast.read(50_000_000)) == 50_000_000
    # Al lento se le corta la conexión
    while slow.read(1_000_000):
        pass
    close(slow)
    close(fast)


def test_failure_is_reported(server):
    r = streamlink(server, "http://ch/fail")
    assert r.status == 500
    assert b"No playable streams" in r.read()


@pytest.mark.parametrize("quality", ["--version", "--versionp", "-o", "720p,--player=x", "best "])
def test_quality_cannot_inject_arguments(server, starts, quality):
    url = "http://ch/inject"
    for path, params in (("/streamlink/video", {"url": url}), ("/play", {"src": f"streamlink:{url}"})):
        assert get(server, path, {**params, "quality": quality}).status == 400
    assert starts(url) == []


# --- AceStream ---

@pytest.mark.parametrize("quality,sent", [("720p", "720"), ("720", "720"), ("best", "none"), ("", "none")])
def test_acestream_quality(server, quality, sent):
    r = get(server, "/acestream/video", {"id": ACE_OK, "quality": quality})
    assert (r.status, r.read()) == (200, f"ace quality={sent}".encode())


@pytest.mark.parametrize("stream_id", [ACE_ERROR, ACE_EMPTY])
def test_acestream_failure_is_an_error(server, stream_id):
    assert get(server, "/acestream/video", {"id": stream_id}).status == 504


# --- /play ---

def play(server, *sources, **extra):
    return get(server, "/play", [("src", s) for s in sources] + list(extra.items()))


def test_first_working_source_wins(server, starts):
    r = play(server, "streamlink:http://ch/fail-1", f"acestream:{ACE_ERROR}",
             f"acestream:{ACE_OK}", "streamlink:http://ch/unused")
    assert r.read() == b"ace quality=none"
    assert starts("http://ch/unused") == []


def test_order_is_respected(server):
    r = play(server, "streamlink:http://ch/first", f"acestream:{ACE_OK}")
    assert r.read(1) == b"\x47"
    close(r)


def test_hung_sources_time_out_and_are_cleaned(server, starts):
    r = play(server, "streamlink:http://ch/hang", f"acestream:{ACE_HANG}", f"acestream:{ACE_OK}")
    assert r.read() == b"ace quality=none"
    wait_until(lambda: not alive(starts("http://ch/hang")[0][0]))


def test_slow_source_does_not_delay_the_next_one(server):
    start = time.time()
    r = play(server, f"acestream:{ACE_HANG}", f"acestream:{ACE_OK}")
    assert r.read() == b"ace quality=none"
    # Escalonado: sin esperar a que la primera agote su segundo, y cerrándola al ganar la otra
    assert 0.3 <= time.time() - start < 0.8
    wait_until(lambda: not open_hangs)


def test_losing_source_is_not_a_failure(server):
    from handlers import play as play_handler

    play(server, f"acestream:{ACE_HANG}", f"acestream:{ACE_OK}").read()
    assert not any(h.failures for h in play_handler.history.values())


def test_no_more_than_three_sources_at_once(server, monkeypatch):
    from handlers import play as play_handler

    opening, most = set(), []

    async def hang(source):
        opening.add(source)
        most.append(len(opening))
        try:
            await asyncio.sleep(30)
        finally:
            opening.discard(source)

    monkeypatch.setattr(play_handler, "_open", hang)
    assert play(server, *(f"http://ch/{i}" for i in range(5))).status == 502
    assert (len(most), max(most), opening) == (5, 3, set())


@pytest.mark.parametrize("others,found", [(2, True), (3, False)])
def test_late_source_is_only_cut_if_another_is_waiting(server, monkeypatch, others, found):
    from handlers import play as play_handler

    real_open = play_handler._open

    async def late(source):
        if source.kind != "acestream":
            await asyncio.sleep(30)
        await asyncio.sleep(1.5)  # Más de PLAY_SOURCE_TIMEOUT
        return await real_open(source)

    monkeypatch.setattr(play_handler, "_open", late)
    r = play(server, f"acestream:{ACE_OK}", *(f"http://ch/{i}" for i in range(others)))
    assert (r.status == 200) is found


def test_late_source_that_used_to_work_is_not_cut(server, monkeypatch):
    from handlers import play as play_handler

    real_open = play_handler._open

    async def late(source):
        if source.kind != "acestream":
            await asyncio.sleep(30)
        await asyncio.sleep(1.5)
        return await real_open(source)

    monkeypatch.setattr(play_handler, "_open", late)
    play_handler._history(play_handler.parse_source(f"acestream:{ACE_OK}")).succeeded()
    assert play(server, f"acestream:{ACE_OK}", *(f"http://ch/{i}" for i in range(4))).status == 200


def test_source_that_worked_is_tried_first(server):
    sources = (f"acestream:{ACE_HANG}", f"acestream:{ACE_OK}")
    play(server, *sources).read()
    start = time.time()
    play(server, *sources).read()
    assert time.time() - start < 0.28


def test_recent_failure_goes_last_but_is_retried_if_alone(server, starts):
    bad = "streamlink:http://ch/fail-memory"
    for _ in range(2):
        play(server, bad, f"acestream:{ACE_OK}").read()
    assert len(starts("http://ch/fail-memory")) == 1
    assert play(server, bad).status == 502
    assert len(starts("http://ch/fail-memory")) == 2


def test_direct_url_redirects_if_it_responds(server, cdn):
    r = play(server, f"{cdn}/missing.m3u8", f"{cdn}/live.m3u8")
    assert (r.status, r.getheader("location")) == (307, f"{cdn}/live.m3u8")


def test_expired_cached_page_is_resolved_again(server, cdn, monkeypatch):
    from handlers import brightcove

    async def resolve(url):
        return f"{cdn}/live.m3u8"

    monkeypatch.setattr(brightcove, "resolve_brightcove_url", resolve)
    brightcove.save_to_cache("http://page", f"{cdn}/expired.m3u8")
    assert play(server, "brightcove:http://page").status == 502
    assert play(server, "brightcove:http://page").status == 307


def test_no_valid_source(server):
    assert play(server, "foo:bar", "ftp://x").status == 400


def test_history_decides_the_order(server, monkeypatch):
    from handlers import play as play_handler

    now = [1000.0]
    monkeypatch.setattr(play_handler.time, "monotonic", lambda: now[0])
    best, dead, good = (play_handler.parse_source(f"http://ch/{n}") for n in ("best", "dead", "good"))

    def order():
        return play_handler._candidates([best, dead, good])

    assert order() == [best, dead, good]
    play_handler._history(good).succeeded()
    assert order() == [good, best, dead]

    # Un tropiezo no la deja detrás de las que nunca han funcionado
    for source in (best, dead, good):
        play_handler._history(source).failed()
    assert order() == [good, best, dead]

    # Al caducar la preferencia vuelve el orden original, salvo las que siguen fallando
    play_handler._history(dead).failed()
    now[0] += 601
    assert order() == [best, dead, good]
    play_handler._history(dead).failed()
    now[0] += 3599
    assert order() == [best, good, dead]


def test_source_that_used_to_work_gets_a_second_try(server, monkeypatch):
    from handlers import play as play_handler

    real_open, calls = play_handler._open, []

    async def flaky(source):
        calls.append(source)
        if len(calls) == 2:
            raise play_handler.HTTPException(504, "peer perdido")
        return await real_open(source)

    monkeypatch.setattr(play_handler, "_open", flaky)
    for _ in range(2):
        assert play(server, f"acestream:{ACE_OK}").read() == b"ace quality=none"
    assert len(calls) == 3


# --- collect ---

def collect_url(server, cdn, *names, playlist="tv.m3u"):
    return f"{server}/collect?" + urlencode([("url", f"{cdn}/lists/{playlist}")] + [("name", n) for n in names])


@pytest.fixture
def tv(server):
    entries = [
        ("M+ LaLiga 2 1080p **", "http://ch/other"),
        ("M+ LaLiga *", "http://ch/unknown"),
        ("M+ LaLiga 720p **", f"{server}/acestream/video?id={ACE_OK}"),
        ("M+ LaLiga 1080p *", f"{server}/acestream/video?id={ACE_ERROR}"),
        ("M+ LaLiga 1080p **", f"{server}/acestream/video?id={ACE_EMPTY}"),
        ("Movistar LaLiga 4K", "http://ch/alias"),
    ]
    playlists["tv.m3u"] = "#EXTM3U\n" + "".join(f"#EXTINF:-1,{n}\n{u}\n" for n, u in entries)
    yield
    playlists.clear()


def collected(url):
    r = get(url.split("/collect")[0], "/collect", _query(url))
    return [c["name"] for c in json.loads(r.read())]


def test_collect_finds_the_exact_channel_best_first(server, cdn, tv):
    assert collected(collect_url(server, cdn, "M+ LaLiga")) == [
        "M+ LaLiga 1080p *", "M+ LaLiga 1080p **", "M+ LaLiga 720p **", "M+ LaLiga *"]
    assert collected(collect_url(server, cdn, "m+ laliga 2")) == ["M+ LaLiga 2 1080p **"]
    assert collected(collect_url(server, cdn, "M+ LaLiga", "Movistar LaLiga"))[0] == "Movistar LaLiga 4K"


def test_play_collect(server, cdn, tv, starts):
    r = play(server, collect_url(server, cdn, "M+ LaLiga"), quality="720p")
    assert r.read() == b"ace quality=720"


def test_play_uses_other_sources_if_collect_finds_nothing(server, cdn, tv):
    for url in (collect_url(server, cdn, "No existe"), collect_url(server, cdn, "x", playlist="404.m3u")):
        assert play(server, url, f"acestream:{ACE_OK}").read() == b"ace quality=none"
        assert play(server, url).status == 502


def test_collect_keeps_last_copy_if_the_list_fails(server, cdn, tv):
    url = collect_url(server, cdn, "M+ LaLiga 2")
    assert collected(url)
    playlists.clear()
    assert collected(url) == ["M+ LaLiga 2 1080p **"]


# --- Prueba de fondo de una fuente mejor ---

def canal(server, cdn, *entries):
    playlists["probe.m3u"] = "#EXTM3U\n" + "".join(
        f"#EXTINF:-1,Canal {name}\n{server}/acestream/video?id={ace}\n" for name, ace in entries)
    return collect_url(server, cdn, "Canal", playlist="probe.m3u")


def state(ace):
    from handlers import play as play_handler
    return play_handler.history.get(play_handler.parse_source(f"acestream:{ace}"))


def test_better_source_is_used_next_time(server, cdn):
    url = canal(server, cdn, ("1080p", ACE_HD), ("720p", ACE_OK))
    assert play(server, url).read() == b"ace quality=none"
    wait_until(lambda: state(ACE_HD))
    wait_until(lambda: not open_hangs)
    r = play(server, url)
    assert r.read(1) == b"\x47"
    close(r)
    wait_until(lambda: not open_hangs)


def test_better_source_without_enough_video_is_discarded(server, cdn):
    url = canal(server, cdn, ("1080p", ACE_HD_STALLED), ("720p", ACE_OK))
    play(server, url).read()
    wait_until(lambda: state(ACE_HD_STALLED))
    wait_until(lambda: not open_hangs)
    assert state(ACE_HD_STALLED).failures == 1
    assert play(server, url).read() == b"ace quality=none"


def test_better_source_that_was_not_opened_is_probed_too(server, cdn):
    url = canal(server, cdn, ("1080p", ACE_HD), ("720p", ACE_OK))
    play(server, f"acestream:{ACE_OK}").read()
    assert play(server, url).read() == b"ace quality=none"
    wait_until(lambda: state(ACE_HD))
    assert state(ACE_HD).worked


@pytest.mark.parametrize("names", [("1080p *", "1080p **"), ("", "720p"), ("1080p", "")])
def test_only_higher_resolutions_are_probed(server, cdn, names):
    from handlers import play as play_handler

    url = canal(server, cdn, (names[0], ACE_HD), (names[1], ACE_OK))
    assert play(server, url).read() == b"ace quality=none"
    assert not play_handler._probing
    wait_until(lambda: not open_hangs)
    assert not state(ACE_HD)


def test_opening_another_channel_stops_the_probe(server, cdn):
    url = canal(server, cdn, ("1080p", ACE_HANG), ("720p", ACE_OK))
    play(server, url).read()
    assert open_hangs
    play(server, f"acestream:{ACE_OK}").read()
    wait_until(lambda: not open_hangs, timeout=1)
    assert not state(ACE_HANG)


# --- Último ID que funcionó ---

def watch(server, src, seconds=1.0):
    r = play(server, src)
    assert r.status == 200
    deadline = time.time() + seconds
    while time.time() < deadline:
        assert r.read(4)
    close(r)


def saved(m3u_dir):
    path = m3u_dir / "last_working.json"
    return {k: v["id"] for k, v in json.loads(path.read_text()).items()} if path.exists() else {}


def lista(server, cdn, name, *entries, playlist="live.m3u"):
    playlists[playlist] = "#EXTM3U\n" + "".join(
        f"#EXTINF:-1,{n}\n{server}/acestream/video?id={ace}\n" for n, ace in entries)
    return collect_url(server, cdn, name, playlist=playlist)


def test_watched_id_is_used_when_the_channel_disappears(server, cdn, m3u_dir):
    url = lista(server, cdn, "M+ LaLiga", ("M+ LaLiga 1080p **", ACE_LIVE))
    watch(server, url)
    assert saved(m3u_dir) == {"m+laliga": ACE_LIVE}
    lista(server, cdn, "M+ LaLiga", ("Otro canal", ACE_OK))
    watch(server, url, 0.1)
    # Vale con otra lista: se guarda por el nombre del canal
    watch(server, collect_url(server, cdn, "m+ laliga 720p", playlist="no-existe.m3u"), 0.1)
    assert play(server, collect_url(server, cdn, "M+ LaLiga 2", playlist="live.m3u")).status == 502


def test_id_is_not_saved_unless_watched_for_a_while(server, cdn, m3u_dir):
    watch(server, lista(server, cdn, "Canal", ("Canal", ACE_LIVE)), 0.2)
    assert play(server, lista(server, cdn, "Corto", ("Corto", ACE_OK))).read()
    assert saved(m3u_dir) == {}


def test_watching_the_saved_id_renews_it(server, cdn, m3u_dir):
    from handlers import play as play_handler

    url = lista(server, cdn, "Canal", ("Canal", ACE_LIVE))
    watch(server, url)
    entry = play_handler.last_working._entries["canal"]
    entry["time"] -= 2 * 86_400
    old = entry["time"]
    lista(server, cdn, "Canal", ("Otro", ACE_OK))
    watch(server, url)
    assert play_handler.last_working._entries["canal"]["time"] > old


def test_saved_id_is_not_used_while_the_channel_is_listed(server, cdn, m3u_dir):
    url = lista(server, cdn, "Canal", ("Canal", ACE_LIVE))
    watch(server, url)
    assert saved(m3u_dir) == {"canal": ACE_LIVE}
    lista(server, cdn, "Canal", ("Canal", ACE_ERROR))
    assert play(server, url).status == 502


def test_saved_id_respects_the_blacklist(server, cdn, m3u_dir):
    url = lista(server, cdn, "Canal", ("Canal", ACE_LIVE))
    watch(server, url)
    assert saved(m3u_dir) == {"canal": ACE_LIVE}
    lista(server, cdn, "Canal", ("Otro", ACE_OK))
    (m3u_dir / "play_blacklist.txt").write_text(ACE_LIVE)
    assert play(server, url).status == 502


# --- Lista negra ---

@pytest.mark.parametrize("source", [
    f"acestream:{ACE_OK}",
    f"acestream:{ACE_OK.upper()}",
    f"http://otro:15123/acestream/video?id={ACE_OK}",
    f"http://otro:6878/ace/getstream?id={ACE_OK}",
])
def test_play_never_uses_blacklisted_ids(server, m3u_dir, source):
    (m3u_dir / "play_blacklist.txt").write_text(f"{ACE_OK}  # no arranca\n")
    assert play(server, source).status == 502
    r = play(server, source, "streamlink:http://ch/not-blacklisted")
    assert r.read(1) == b"\x47"
    close(r)


def test_blacklist_only_affects_play(server, m3u_dir):
    (m3u_dir / "play_blacklist.txt").write_text(ACE_OK)
    assert get(server, "/acestream/video", {"id": ACE_OK}).status == 200


def test_blacklist_changes_apply_without_restart(server, m3u_dir):
    path = m3u_dir / "play_blacklist.txt"
    for content, status in ((ACE_OK, 502), (f"# {ACE_OK}", 200), (ACE_OK, 502), (None, 200)):
        path.write_text(content) if content else path.unlink()
        assert play(server, f"acestream:{ACE_OK}").status == status


def test_collect_marks_blacklisted(server, cdn, tv, m3u_dir):
    (m3u_dir / "play_blacklist.txt").write_text(ACE_OK)
    url = collect_url(server, cdn, "M+ LaLiga")
    channels = json.loads(get(server, "/collect", _query(url)).read())
    assert [c["name"] for c in channels if c["blocked"]] == ["M+ LaLiga 720p **"]


# --- Cliente que se va mientras espera ---

def request_and_leave(server, path, params, when):
    """Pide un stream y cierra la conexión en cuanto se cumple la condición."""
    conn = http.client.HTTPConnection(urlsplit(server).netloc, timeout=15)
    conn.request("GET", f"{path}?{urlencode(params)}")
    wait_until(when)
    conn.close()


def test_leaving_while_acestream_starts(server):
    request_and_leave(server, "/acestream/video", {"id": ACE_HANG}, lambda: open_hangs)
    wait_until(lambda: not open_hangs)


def test_leaving_while_streamlink_starts(server, starts):
    url = "http://ch/hang-leave"
    request_and_leave(server, "/streamlink/video", {"url": url}, lambda: starts(url))
    wait_until(lambda: not alive(starts(url)[0][0]))


def test_leaving_play_stops_trying_sources(server, starts):
    from handlers import play as play_handler

    first, second = "http://ch/hang-play", "http://ch/after-leaving"
    sources = [("src", f"streamlink:{first}"), ("src", f"streamlink:{second}")]
    request_and_leave(server, "/play", sources, lambda: starts(first))
    wait_until(lambda: not alive(starts(first)[0][0]))
    time.sleep(1.5)
    assert starts(second) == []
    # Irse no es un fallo de la fuente
    assert not play_handler.history


# --- Plantillas ---

def test_macros(server, m3u_dir, starts):
    (m3u_dir / "t.m3u").write_text(
        "#EXTM3U\n"
        "{{ streamlink('http://ch/fail?a=1&b=2') }}\n"
        "{{ play(streamlink('http://ch/fail?a=1&b=2'), 'acestream:" + ACE_OK + "', quality='720p') }}\n"
        "{{ play(acestream('" + ACE_OK + "'), quality=quality) }}\n"
    )
    lines = get(server, "/m3u/t.m3u").read().decode().splitlines()
    assert len(lines) == 4
    netloc = urlsplit(server).netloc
    expected = [None, b"ace quality=720", b"ace quality=none"]
    for line, body in zip(lines[1:], expected):
        assert line.startswith(f"http://{netloc}/")
        r = get(server, line.removeprefix(server).split("?")[0], _query(line))
        if body:
            assert r.read() == body
        else:
            assert r.status == 500
    # La URL llega entera, también a través de play
    assert [q for _, q in starts("http://ch/fail?a=1&b=2")] == ["best", "720p,best"]


@pytest.mark.parametrize("bad,message", [
    ("{{ play(collect('http://x', DAZN LaLiga 2')) }}", "expected token ',', got 'LaLiga'"),
    ("{{ no_existe('x') }}", "'no_existe' is undefined"),
])
def test_template_error_says_where(server, m3u_dir, bad, message):
    (m3u_dir / "bad.m3u").write_text(f"#EXTM3U\n#EXTINF:-1,Canal\n{bad}\n")
    r = get(server, "/m3u/bad.m3u")
    detail = json.loads(r.read())["detail"]
    assert r.status == 500
    assert "bad.m3u, línea 3:" in detail and message in detail


def test_missing_playlist(server):
    assert get(server, "/m3u/missing.m3u").status == 404


def test_collect_macro_inside_play(server, cdn, m3u_dir, tv):
    (m3u_dir / "c.m3u").write_text("{{ play(collect('" + cdn + "/lists/tv.m3u', 'M+ LaLiga')) }}\n")
    line = get(server, "/m3u/c.m3u").read().decode().strip()
    assert get(server, "/play", _query(line)).read() == b"ace quality=none"


def _query(url):
    from urllib.parse import parse_qsl
    return parse_qsl(urlsplit(url).query)
