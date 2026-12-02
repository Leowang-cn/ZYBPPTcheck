"""Pure logic regression tests; no browser or LibreOffice is started."""

from dataclasses import replace
from pathlib import Path
import asyncio
import io
import socket
import zipfile
import pytest
from render_service.config import Settings
from render_service.errors import RenderError
from render_service.pagination import PageState, parse_counter, is_new_page
from render_service.security import (
    checked_host,
    public_ip,
    parse_cookies,
    safe_extract_zip,
    choose_html_entry,
)


def test_step_and_page_decisions():
    a = PageState((1, 19), "canvas", "Lesson", 0, 0, 0, "step")
    b = replace(a, counter=(2, 19), phash=65535, changed_fraction=0.7)
    assert not is_new_page(a, b)
    assert is_new_page(a, replace(b, page_key="new iframe"))
    assert is_new_page(a, replace(b, title="New title"))
    assert is_new_page(a, replace(b, control_kind="page"))
    assert not is_new_page(a, replace(b, control_kind="unknown", changed_fraction=0.1))
    assert parse_counter("步骤 19 / 19") == (19, 19)
    assert parse_counter("20 / 19") is None


@pytest.mark.parametrize(
    "ip",
    [
        "10.0.0.1",
        "172.16.2.2",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "100.74.62.127",
        "::ffff:127.0.0.1",
        "0.0.0.0",
    ],
)
def test_private_network(ip):
    assert not public_ip(ip)


@pytest.mark.parametrize(
    "addresses,allowed",
    [
        (["10.32.140.51"], True),
        (["172.16.2.2"], True),
        (["192.168.1.1"], True),
        (["::ffff:10.32.140.51"], True),
        (["8.8.8.8"], True),
        (["2606:4700:4700::1111"], True),
        (["10.32.140.50", "10.32.140.51", "8.8.8.8"], True),
        (["127.0.0.1"], False),
        (["127.1.2.3"], False),
        (["169.254.169.254"], False),
        (["169.254.1.1"], False),
        (["::1"], False),
        (["fe80::1"], False),
        (["::ffff:127.0.0.1"], False),
        (["::ffff:169.254.169.254"], False),
        (["0.0.0.0"], False),
        (["0.1.2.3"], False),
        (["::"], False),
        (["224.0.0.1"], False),
        (["ff02::1"], False),
        (["240.0.0.1"], False),
        (["192.0.2.1"], False),
        (["fc00::1"], False),
        (["100.74.62.127"], False),
        (["10.32.140.51", "127.0.0.1"], False),
        (["8.8.8.8", "::1"], False),
        ([], False),
    ],
)
def test_whitelisted_network_resolution(monkeypatch, addresses, allowed):
    from render_service.security import BrowserNetworkPolicy

    async def exercise():
        async def resolver(host, port, **kwargs):
            assert (host, port) == ("course.example", 443)
            return [
                (
                    socket.AF_INET6 if ":" in address else socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    (address, port),
                )
                for address in addresses
            ]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
        policy = BrowserNetworkPolicy(
            replace(Settings(), allowed_hosts=("course.example",))
        )
        if allowed:
            assert (
                await policy.validate_courseware_url("https://course.example/course")
                == "course.example"
            )
        else:
            with pytest.raises(RenderError) as caught:
                await policy.validate_courseware_url("https://course.example/course")
            assert (caught.value.status_code, caught.value.error) == (
                403,
                "private_network_blocked",
            )

    asyncio.run(exercise())


def test_non_whitelisted_private_host_is_url_not_allowed(monkeypatch):
    from render_service.security import BrowserNetworkPolicy

    async def exercise():
        queries = []

        async def resolver(*args, **kwargs):
            queries.append(args)
            return [(2, 1, 6, "", ("10.32.140.51", 443))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
        policy = BrowserNetworkPolicy(
            replace(Settings(), allowed_hosts=("course.example",))
        )
        with pytest.raises(RenderError) as caught:
            await policy.validate_courseware_url("https://other.example/course")
        assert (caught.value.status_code, caught.value.error) == (403, "url_not_allowed")
        assert not queries

    asyncio.run(exercise())


def test_hosts_and_cookie():
    assert (
        checked_host("https://course.example/path", ("course.example",))
        == "course.example"
    )
    for url in [
        "https://course.example.evil/",
        "http://127.0.0.1/",
        "file:///tmp/a",
        "https://x@course.example/",
        "https://course.example:123/",
    ]:
        with pytest.raises(RenderError):
            checked_host(url, ("course.example",))
    cookies = parse_cookies("sid=abc==; other=quoted-value", "course.example")
    assert cookies[0]["value"] == "abc=="
    assert cookies[0]["domain"] == "course.example"
    for value in ["", "sid=1\r\nHost: x", "invalid", "sid=1; sid=2"]:
        with pytest.raises(RenderError):
            parse_cookies(value, "course.example")


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "/absolute",
        "C:/escape",
        "x\\..\\evil",
        "nested/../../evil",
        "CON",
        "abc:stream",
    ],
)
def test_zip_traversal(tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(name, "x")
    with pytest.raises(RenderError):
        safe_extract_zip(archive, tmp_path / "out", Settings())


def test_zip_limits_and_entry(tmp_path):
    archive = tmp_path / "ok.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("nested/index.html", "<html>lesson</html>")
    with pytest.raises(RenderError):
        safe_extract_zip(
            archive, tmp_path / "too-small", replace(Settings(), max_unpacked_bytes=2)
        )
    safe_extract_zip(archive, tmp_path / "out", Settings())
    assert choose_html_entry(tmp_path / "out", None).name == "index.html"
    with pytest.raises(RenderError):
        choose_html_entry(tmp_path / "out", "../../outside.html")


def test_dns_mixed_public_private(monkeypatch):
    from render_service.security import resolve_public

    async def exercise():
        async def resolver(*args, **kwargs):
            return [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", ("10.1.1.1", 443))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
        with pytest.raises(RenderError):
            await resolve_public("course.example", 443)

    asyncio.run(exercise())


def test_zip_symlink_and_compression_bomb(tmp_path):
    import stat

    for kind in ("symlink", "bomb", "count"):
        archive = tmp_path / (kind + ".zip")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            if kind == "symlink":
                member = zipfile.ZipInfo("link")
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(member, "/outside")
            elif kind == "bomb":
                z.writestr("data", b"0" * (2 * 1024 * 1024))
            else:
                z.writestr("one", "a")
                z.writestr("two", "b")
        with pytest.raises(RenderError):
            safe_extract_zip(
                archive,
                tmp_path / kind,
                replace(Settings(), max_zip_files=1) if kind == "count" else Settings(),
            )
