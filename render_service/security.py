"""Input validation and pinned-DNS browser egress isolation."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import ipaddress
import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import socket
import stat
from urllib.parse import urlsplit, unquote
import zipfile
from typing import Any, Iterator
from .config import Settings
from .errors import RenderError

logger = logging.getLogger(__name__)
_RFC1918_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_IPV4_ZERO_NETWORK = ipaddress.ip_network("0.0.0.0/8")


def checked_host(url: str, allowed: tuple[str, ...]) -> str:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or not host
            or parsed.port not in {None, 80, 443}
        ):
            raise ValueError
        if host not in allowed or any(c in url for c in "\r\n\x00"):
            raise ValueError
        return host
    except ValueError:
        raise RenderError(403, "url_not_allowed") from None


def public_ip(value: str, *, allow_private: bool = False) -> bool:
    """Allow public unicast, optionally including only RFC1918 private IPv4."""
    try:
        ip = ipaddress.ip_address(value)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or (ip.version == 4 and ip in _IPV4_ZERO_NETWORK)
        ):
            return False
        if allow_private and isinstance(ip, ipaddress.IPv4Address):
            if any(ip in network for network in _RFC1918_NETWORKS):
                return True
        return ip.is_global
    except ValueError:
        return False


async def resolve_public(
    host: str, port: int, *, allow_private: bool = False
) -> list[str]:
    """Validate every DNS answer; private access requires prior allowlist checking."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except OSError:
        raise RenderError(403, "dns_resolution_failed") from None
    addresses = list(dict.fromkeys(str(i[4][0]) for i in infos))
    if not addresses or not all(
        public_ip(ip, allow_private=allow_private) for ip in addresses
    ):
        raise RenderError(403, "private_network_blocked")
    return addresses


def parse_cookies(value: str, host: str) -> list[dict[str, Any]]:
    if not value or len(value) > 65536 or any(c in value for c in "\r\n\x00"):
        raise RenderError(422, "invalid_cookie")
    result = []
    seen = set()
    for pair in value.split(";"):
        pair = pair.strip()
        if not pair:
            continue
        name, sep, content = pair.partition("=")
        if (
            not sep
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or name in seen
        ):
            raise RenderError(422, "invalid_cookie")
        seen.add(name)
        # Domain without a leading dot is scoped to this exact host. No
        # storage_state, persistent context, HAR, trace, or download is enabled.
        result.append(
            {
                "name": name,
                "value": content,
                "domain": host,
                "path": "/",
                "secure": True,
            }
        )
    if not result:
        raise RenderError(422, "invalid_cookie")
    return result


def safe_zip_path(name: str) -> PurePosixPath:
    if "\x00" in name or "\\" in name or ":" in name or name.startswith("/"):
        raise RenderError(422, "unsafe_zip_path")
    path = PurePosixPath(name)
    if ".." in path.parts or not path.parts or PureWindowsPath(name).drive:
        raise RenderError(422, "unsafe_zip_path")
    if any(
        p.rstrip(" .").upper().split(".")[0]
        in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
        for p in path.parts
    ):
        raise RenderError(422, "unsafe_zip_path")
    if any(p.endswith((" ", ".")) for p in path.parts):
        raise RenderError(422, "unsafe_zip_path")
    return path


def inspect_zip(path: Path, settings: Settings) -> list[zipfile.ZipInfo]:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if (
                len(infos) > settings.max_zip_files
                or sum(i.file_size for i in infos) > settings.max_unpacked_bytes
            ):
                raise RenderError(413, "zip_limits_exceeded")
            names = set()
            for info in infos:
                safe = safe_zip_path(info.filename)
                normalized = str(safe).casefold()
                mode = info.external_attr >> 16
                if (
                    normalized in names
                    or stat.S_ISLNK(mode)
                    or (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR})
                    or info.flag_bits & 1
                ):
                    raise RenderError(422, "unsafe_zip_entry")
                names.add(normalized)
                if (
                    info.file_size > 1024 * 1024
                    and info.file_size / max(info.compress_size, 1) > 1000
                ):
                    raise RenderError(413, "zip_compression_ratio_exceeded")
            return infos
    except (zipfile.BadZipFile, OSError):
        raise RenderError(422, "invalid_zip") from None


def safe_extract_zip(path: Path, destination: Path, settings: Settings) -> None:
    infos = inspect_zip(path, settings)
    destination.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with zipfile.ZipFile(path) as archive:
            for info in infos:
                target = destination.joinpath(*safe_zip_path(info.filename).parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("xb") as output:
                    count = 0
                    while chunk := source.read(1024 * 1024):
                        count += len(chunk)
                        total += len(chunk)
                        if (
                            total > settings.max_unpacked_bytes
                            or count > info.file_size
                        ):
                            raise RenderError(413, "zip_limits_exceeded")
                        output.write(chunk)
    except (zipfile.BadZipFile, RuntimeError, OSError):
        raise RenderError(422, "invalid_zip") from None


def choose_html_entry(directory: Path, entry: str | None) -> Path:
    if entry:
        path = directory.joinpath(*safe_zip_path(entry).parts)
        if not path.is_file() or path.suffix.lower() not in {".html", ".htm"}:
            raise RenderError(422, "invalid_html_entry")
        return path
    candidates = sorted(
        p for p in directory.rglob("*") if p.suffix.lower() in {".html", ".htm"}
    )
    preferred = [p for p in candidates if p.name.lower() == "index.html"]
    if len(preferred) == 1:
        return preferred[0]
    if len(candidates) == 1:
        return candidates[0]
    raise RenderError(422, "html_entry_required")


@contextmanager
def readonly_tree(directory: Path) -> Iterator[None]:
    modes = {}
    try:
        for path in [*directory.rglob("*"), directory]:
            modes[path] = path.stat().st_mode
            path.chmod(0o555 if path.is_dir() else 0o444)
        yield
    finally:
        for path, mode in modes.items():
            try:
                path.chmod(mode)
            except FileNotFoundError:
                pass


class BrowserNetworkPolicy:
    """Route filtering plus an HTTP CONNECT proxy that dials a checked IP.

    DNS is resolved again for every new connection, and the validated address is
    passed directly to open_connection: Chromium cannot re-resolve it or bypass
    filtering via DNS rebinding. All WebSockets/UDP transports are disabled.
    """

    def __init__(self, settings: Settings, local_root: Path | None = None) -> None:
        self.settings = settings
        self.local_root = local_root.resolve() if local_root else None
        self.hosts = (
            () if local_root else settings.allowed_hosts + settings.resource_hosts
        )
        self.server: asyncio.Server | None = None
        self.connections: set[asyncio.Task[Any]] = set()
        self.blocked: set[str] = set()

    async def validate_courseware_url(self, url: str) -> str:
        if urlsplit(url).scheme != "https":
            raise RenderError(403, "url_not_allowed")
        host = checked_host(url, self.settings.allowed_hosts)
        await resolve_public(
            host,
            urlsplit(url).port or (443 if urlsplit(url).scheme == "https" else 80),
            allow_private=host in self.settings.allowed_hosts,
        )
        return host

    def record_block(self, host: str) -> None:
        # Only a DNS hostname, never URL paths, query strings, headers, or Cookie.
        if re.fullmatch(r"[a-z0-9.-]{1,253}", host) and host not in self.blocked:
            self.blocked.add(host)
            logger.info("Blocked resource host: %s", host)

    async def __aenter__(self) -> BrowserNetworkPolicy:
        self.server = await asyncio.start_server(
            self._client, "127.0.0.1", 0, limit=65536
        )
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for task in tuple(self.connections):
            task.cancel()
        await asyncio.gather(*tuple(self.connections), return_exceptions=True)

    @property
    def launch_options(self) -> dict[str, Any]:
        if self.server is None:
            raise RuntimeError("Network policy must be entered before Chromium starts")
        port = self.server.sockets[0].getsockname()[1]
        return {
            "proxy": {"server": f"http://127.0.0.1:{port}", "bypass": ""},
            "args": [
                "--proxy-bypass-list=<-loopback>",
                "--disable-quic",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        }

    async def install(self, context: Any) -> None:
        async def route_handler(route: Any) -> None:
            url = route.request.url
            parsed = urlsplit(url)
            if parsed.scheme in {"data", "blob", "about"}:
                await route.continue_()
                return
            if parsed.scheme == "file" and self.local_root:
                from urllib.request import url2pathname

                try:
                    path = Path(url2pathname(unquote(parsed.path))).resolve()
                    if parsed.netloc not in {
                        "",
                        "localhost",
                    } or not path.is_relative_to(self.local_root):
                        raise ValueError
                    await route.continue_()
                    return
                except (ValueError, OSError):
                    pass
            if parsed.scheme in {"http", "https"}:
                try:
                    host = checked_host(url, self.hosts)
                    headers = dict(route.request.headers)
                    if host not in self.settings.allowed_hosts:
                        headers = {
                            key: value
                            for key, value in headers.items()
                            if key.lower() not in {"cookie", "authorization"}
                        }
                    await route.continue_(headers=headers)
                    return
                except RenderError:
                    self.record_block(parsed.hostname or "")
            await route.abort("blockedbyclient")

        await context.route("**/*", route_handler)
        await context.route_web_socket("**/*", lambda ws: ws.close())

    async def _client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task:
            self.connections.add(task)
        remote: asyncio.StreamWriter | None = None
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            if len(raw) > 65536:
                raise ValueError("headers too large")
            line = raw.split(b"\r\n", 1)[0].decode("ascii")
            method, target, _version = line.split(" ", 2)
            if method == "CONNECT":
                parsed = urlsplit("https://" + target)
                host = checked_host("https://" + target, self.hosts)
                port = parsed.port or 443
            else:
                parsed = urlsplit(target)
                host = checked_host(target, self.hosts)
                port = parsed.port or 80

            addresses = await resolve_public(
                host, port, allow_private=host in self.hosts
            )
            remote_reader, remote = await asyncio.wait_for(
                asyncio.open_connection(addresses[0], port), 15
            )
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                header_lines = raw.split(b"\r\n")[1:]
                headers = [
                    header
                    for header in header_lines
                    if header
                    and not header.lower().startswith(
                        (b"host:", b"proxy-", b"connection:")
                    )
                ]
                request = (
                    f"{method} {path} HTTP/1.1\r\n"
                    f"Host: {host}\r\nConnection: close\r\n"
                ).encode()
                remote.write(request + b"\r\n".join(headers) + b"\r\n\r\n")
                await remote.drain()
            await writer.drain()

            async def relay(
                source: asyncio.StreamReader,
                destination: asyncio.StreamWriter,
            ) -> None:
                while data := await source.read(65536):
                    destination.write(data)
                    await destination.drain()

            relays = [
                asyncio.create_task(relay(reader, remote)),
                asyncio.create_task(relay(remote_reader, writer)),
            ]
            try:
                _done, pending = await asyncio.wait(
                    relays,
                    return_when=asyncio.FIRST_COMPLETED,
                    timeout=600,
                )
            finally:
                for relay_task in relays:
                    if not relay_task.done():
                        relay_task.cancel()
                await asyncio.gather(*relays, return_exceptions=True)
        except Exception:
            # Never log request headers, URL paths, browser exceptions, or cookies.
            try:
                writer.write(
                    b"HTTP/1.1 403 Forbidden\r\n"
                    b"Connection: close\r\n"
                    b"Content-Length: 0\r\n\r\n"
                )
                await writer.drain()
            except OSError:
                pass
        finally:
            if remote is not None:
                remote.close()
            writer.close()
            if task:
                self.connections.discard(task)
