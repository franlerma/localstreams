import pytest

from utils.playlist import parse_name, parse_playlist


@pytest.mark.parametrize("name,resolution", [
    ("M+ LaLiga 1080p **", 1080),
    ("m+ laliga 720p *", 720),
    ("M+LaLiga FHD", 1080),
    ("M+ LaLiga [4K UHD]", 2160),
    ("M+ LaLiga (1080p50)", 1080),
    ("M+ LáLiga ᴴᴰ", 720),
    ("M+ LaLiga - 576p", 576),
    ("M+ LaLiga", 0),
])
def test_same_channel(name, resolution):
    assert parse_name(name) == ("m+laliga", resolution)


@pytest.mark.parametrize("a,b", [
    ("M+ LaLiga", "M+ LaLiga 2 1080p **"),
    ("M+ LaLiga", "DAZN LaLiga 1080p"),
    ("M+ LaLiga", "M+ LaLiga TV"),
    ("M+ LaLiga", "LaLiga"),
    ("DAZN 1", "DAZN 11"),
    ("Canal 1 2", "Canal 12"),
    ("Sky Sport Golf", "Sky Sports Golf"),
    ("Canal 360", "Canal"),
])
def test_different_channels(a, b):
    assert parse_name(a)[0] != parse_name(b)[0]


def test_spaces_do_not_matter():
    assert parse_name("SPORT TV3 1080p")[0] == parse_name("Sport TV 3")[0]


def test_parse_playlist():
    channels = parse_playlist(
        '#EXTM3U url-tvg="http://x/a,b"\n'
        '#EXTGRP: group-title="DAZN"\n'
        '#EXTINF:-1 tvg-id="a" group-title="Uno, dos",Canal 1080p\r\n'
        '#EXTVLCOPT:network-caching=1000\n'
        '\n'
        'http://host/1\n'
        '#EXTINF:-1,Noticias, hoy\n'
        'live/2.m3u8\n'
        'http://host/sin-nombre\n'
        '#EXTINF:-1,1080p **\n'
        'http://host/solo-calidad\n',
        "http://lista/dir/lista.m3u",
    )
    assert [(c.name, c.url, c.resolution) for c in channels] == [
        ("Canal 1080p", "http://host/1", 1080),
        ("Noticias, hoy", "http://lista/dir/live/2.m3u8", 0),
    ]
