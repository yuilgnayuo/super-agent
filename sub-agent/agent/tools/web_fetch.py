"""Fetch public web pages with DNS-pinned connections."""
import asyncio
import http.client
import ipaddress
import socket
import ssl
import time
from typing import Any, Dict
from urllib.parse import urljoin, urlsplit

from .base import BaseTool, ToolMetadata


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=10)
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), self.timeout)


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class WebFetchTool(BaseTool):
    MAX_BYTES = 2_000_000
    MAX_REDIRECTS = 5

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="web-fetch", display_name="网页内容读取",
            description="读取指定URL的网页内容并提取主要文本信息",
            category="network", version="1.0.0",
            parameters={"type": "object", "properties": {
                "url": {"type": "string", "description": "要读取的网页URL", "required": True},
                "max_length": {"type": "integer", "default": 5000,
                               "description": "最大提取字符数", "required": False},
            }},
            returns={"type": "object", "properties": {
                "text": {"type": "string"}, "title": {"type": "string"}}},
            risk_level="low", requires_approval=False, timeout=15,
        )

    @staticmethod
    def _error(code, message):
        return {"success": False, "error": {"code": code, "message": message}}

    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        url = params.get("url")
        if not isinstance(url, str) or not url or url != url.strip():
            return self._error("InvalidURL", "URL为空或格式错误")
        length = params.get("max_length", 5000)
        if type(length) is not int or not 1 <= length <= 20000:
            return self._error("InvalidMaxLength", "max_length必须是1到20000之间的整数")
        try:
            self._validate_url(url)
        except ValueError as exc:
            return self._error("InvalidURL", str(exc))
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(asyncio.to_thread(self._fetch_url, url, length), 12)
            result["fetch_time"] = round(time.monotonic() - started, 3)
            return result
        except asyncio.TimeoutError:
            return self._error("FetchTimeout", "网页读取超时")
        except _Unsafe as exc:
            return self._error("UnsafeURL", str(exc))
        except _TooLarge as exc:
            return self._error("ContentTooLarge", str(exc))
        except Exception as exc:
            return self._error("FetchError", f"网页读取失败: {exc}")

    @staticmethod
    def _validate_url(url):
        if not isinstance(url, str) or not url or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
            raise ValueError("URL格式错误")
        try:
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                raise ValueError("仅支持带主机名的http/https URL")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("不允许URL用户信息")
            host = parsed.hostname
            if "%" in host:
                raise ValueError("不允许主机名包含百分号")
            host = host.encode("idna").decode("ascii")
            port = parsed.port
            if port is None:
                port = 443 if parsed.scheme.lower() == "https" else 80
            if not 1 <= port <= 65535:
                raise ValueError("端口无效")
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            target = target.encode("ascii").decode("ascii")
            return parsed.scheme.lower(), host, port, target
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f"URL格式错误: {exc}") from exc

    @staticmethod
    def _resolve(host, port):
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise _Unsafe("无法安全解析目标主机") from exc
        addresses = []
        for family, _, _, _, sockaddr in records:
            if family not in (socket.AF_INET, socket.AF_INET6):
                raise _Unsafe("不支持的地址类型")
            try:
                address = ipaddress.ip_address(sockaddr[0])
            except ValueError as exc:
                raise _Unsafe("无效的DNS地址") from exc
            # IPv6 transition and translation prefixes can embed an IPv4
            # destination, so reject IPv6 when its route cannot be verified.
            if address.version != 4 or not address.is_global or address.is_multicast:
                raise _Unsafe("目标地址不是可用公网地址")
            if str(address) not in addresses:
                addresses.append(str(address))
        if not addresses:
            raise _Unsafe("没有可用的公网地址")
        return addresses

    @classmethod
    def _request(cls, url):
        try:
            scheme, host, port, target = cls._validate_url(url)
        except ValueError as exc:
            raise _Unsafe(str(exc)) from exc
        addresses = cls._resolve(host, port)
        # No proxy, no automatic redirect and no second DNS lookup of host.
        connection = (_HTTPSConnection if scheme == "https" else _HTTPConnection)(host, port, addresses[0])
        authority = f"[{host}]" if ":" in host else host
        if port != (443 if scheme == "https" else 80):
            authority += f":{port}"
        try:
            connection.request("GET", target, headers={"Host": authority, "User-Agent": "Mozilla/5.0 WebFetch", "Accept-Encoding": "identity", "Connection": "close"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                locations = response.headers.get_all("Location", [])
                if len(locations) != 1:
                    raise _Unsafe("重定向目标无效")
                return response.status, locations[0], b""
            if not 200 <= response.status < 300:
                raise ValueError(f"HTTP状态码 {response.status}")
            encodings = response.headers.get_all("Content-Encoding", [])
            if any(value.strip().lower() != "identity" for value in encodings):
                raise _Unsafe("不支持压缩响应")
            lengths = response.headers.get_all("Content-Length", [])
            if len(lengths) > 1:
                raise _Unsafe("响应长度不明确")
            if lengths:
                if not lengths[0].isascii() or not lengths[0].isdigit():
                    raise _Unsafe("响应长度无效")
                if int(lengths[0]) > cls.MAX_BYTES:
                    raise _TooLarge("网页内容超过大小限制")
            content = response.read(cls.MAX_BYTES + 1)
            if len(content) > cls.MAX_BYTES:
                raise _TooLarge("网页内容超过大小限制")
            return response.status, None, content
        finally:
            connection.close()

    @classmethod
    def _fetch_url(cls, url, max_length):
        from lxml import html
        current = url
        for redirects in range(cls.MAX_REDIRECTS + 1):
            status, location, content = cls._request(current)
            if status not in (301, 302, 303, 307, 308):
                break
            if redirects == cls.MAX_REDIRECTS:
                raise _Unsafe("重定向次数超过限制")
            if not location or any(ord(c) <= 32 or ord(c) == 127 for c in location) or "\\" in location:
                raise _Unsafe("重定向目标无效")
            current = urljoin(current, location)
        try:
            tree = html.fromstring(content)
            titles = tree.xpath('//title/text()')
            title = titles[0].strip() if titles else ""
            for element in tree.xpath('//script | //style'):
                element.drop_tree()
            text = "\n".join(part.strip() for part in tree.xpath('//text()') if part.strip())
            if len(text) > max_length:
                text = text[:max_length] + "\n...(内容已截断)"
            return {"success": True, "url": current, "title": title, "text": text, "text_length": len(text)}
        except Exception as exc:
            return cls._error("ParseError", f"HTML解析失败: {exc}")


class _Unsafe(Exception):
    pass


class _TooLarge(Exception):
    pass
