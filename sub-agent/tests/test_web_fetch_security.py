import asyncio
import socket
from unittest.mock import Mock, patch

import pytest

from agent.tools.web_fetch import WebFetchTool, _Unsafe, _TooLarge


def public_record(address):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 80))]


def test_private_dns_answer_is_rejected_before_connect():
    with patch.object(socket, "getaddrinfo", return_value=public_record("127.0.0.1")):
        with pytest.raises(_Unsafe):
            WebFetchTool._resolve("example.test", 80)


def test_mixed_public_and_private_dns_answers_are_rejected():
    records = public_record("93.184.216.34") + public_record("10.0.0.1")
    with patch.object(socket, "getaddrinfo", return_value=records):
        with pytest.raises(_Unsafe):
            WebFetchTool._resolve("example.test", 80)


def test_url_validation_rejects_credentials_and_non_http_schemes():
    with pytest.raises(ValueError):
        WebFetchTool._validate_url("http://user:pass@example.test/")
    with pytest.raises(ValueError):
        WebFetchTool._validate_url("file:///etc/passwd")


def test_invalid_max_length_types_are_rejected_without_network_access():
    tool = WebFetchTool()
    for value in (True, "100", 0, 20_001):
        result = asyncio.run(tool.execute({"url": "https://example.test", "max_length": value}))
        assert result["success"] is False
        assert result["error"]["code"] == "InvalidMaxLength"


def test_response_size_is_bounded():
    response = Mock()
    response.status = 200
    response.headers.get_all.side_effect = lambda name, *args: (
        [str(WebFetchTool.MAX_BYTES + 1)] if name == "Content-Length" else []
    )
    with patch.object(WebFetchTool, "_resolve", return_value=["93.184.216.34"]), \
         patch("agent.tools.web_fetch._HTTPConnection") as connection_type:
        connection_type.return_value.getresponse.return_value = response
        with pytest.raises(_TooLarge):
            WebFetchTool._request("http://example.test/")


def test_short_text_is_preserved_and_scripts_are_removed():
    with patch.object(WebFetchTool, "_request", return_value=(
        200, None, b"<html><title>T</title><script>bad()</script><p>OK</p></html>"
    )):
        result = WebFetchTool._fetch_url("https://example.test/", 5000)
    assert result["success"] is True
    assert result["text"] == "T\nOK"


def test_redirect_target_is_validated_before_second_request():
    response = Mock(status=302)
    response.headers.get_all.return_value = ["http://127.0.0.1/"]
    with patch.object(socket, "getaddrinfo", side_effect=lambda host, *a, **kw: public_record(
        "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
    )), patch("agent.tools.web_fetch._HTTPSConnection") as connection:
        connection.return_value.getresponse.return_value = response
        with pytest.raises(_Unsafe):
            WebFetchTool._fetch_url("https://example.test/", 5000)
        connection.assert_called_once()
