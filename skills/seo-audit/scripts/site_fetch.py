"""Sequential HTTPS GETs to a single public host, with no redirects or credentials."""

from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import re
import socket
import ssl
import time
from urllib.parse import quote, unquote, urlsplit

from site_robots import BOT


MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10
EXCLUDE = {"admin", "api", "cart", "checkout", "delete", "login", "logout", "signout",
           "unsubscribe", "wp-admin", "wp-login.php", "wp-json"}


def eligible(url, start, *, sitemap=False):
    parts = urlsplit(url)
    if parts[:2] != urlsplit(start)[:2] or parts.scheme != "https" or parts.port is not None:
        return False
    if parts.query or parts.fragment or parts.username is not None or len(url) > 2048:
        return False
    path = unquote(parts.path, errors="replace").lower()
    if (path.startswith("//") or any(c in path for c in "\\?#;%\ufffd")
            or any(ord(c) < 32 or ord(c) == 127 for c in path)
            or re.search(r"%2f", parts.path, re.I)):
        return False
    if set(path.split("/")) & (EXCLUDE | {".", ".."}):
        return False
    tail = path.rsplit("/", 1)[-1]
    return sitemap or "." not in tail or tail.endswith((".html", ".htm", ".php", ".aspx"))


def public_ip(host):
    if (not host or "." not in host or len(host) > 253
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in host.split("."))):
        raise ValueError("Invalid host")
    endpoints = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ip_address(item[4][0]) for item in endpoints]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                      or getattr(ip, "is_site_local", False) for ip in ips):
        raise ValueError("Not a public IP")
    return str(min(ips, key=lambda ip: ip.version))


class Client:
    def __init__(self, start):
        self.start = start
        self.host = urlsplit(start).hostname
        self.ip = public_ip(self.host)
        self.context = ssl.create_default_context()
        self.requests = 0
        self.delay = 1

    def get(self, url):
        if urlsplit(url)[:2] != urlsplit(self.start)[:2]:
            raise ValueError
        if self.requests:
            time.sleep(self.delay)
        self.requests += 1
        conn = HTTPSConnection(self.host, timeout=TIMEOUT, context=self.context)
        result = {"status": None}
        try:
            # Connect only to the validated IP. HTTPS still checks the original hostname.
            with socket.create_connection((self.ip, 443), timeout=TIMEOUT) as sock:
                conn.sock = self.context.wrap_socket(sock, server_hostname=self.host)
                path = quote(urlsplit(url).path or "/", safe="/%:@!$&'()*+,=-._~")
                conn.request("GET", path, headers={"User-Agent": BOT + "/1.0", "Connection": "close"})
                with conn.getresponse() as response:
                    result.update(status=response.status, content_type=response.getheader("Content-Type", ""),
                                  x_robots_tag=response.headers.get_all("X-Robots-Tag", []),
                                  location=response.getheader("Location"))
                    if response.status != 200:
                        return result
                    if response.getheader("Content-Encoding", "identity").lower() != "identity":
                        result["error"] = "encoded_body"
                        return result
                    body = response.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        result["error"] = "body_too_large"
                    elif response.length:
                        result["error"] = "incomplete_body"
                    else:
                        result["body"] = body.decode("utf-8-sig")
        except UnicodeError:
            result["error"] = "invalid_utf8"
        except (OSError, HTTPException):
            result["error"] = "request_failed"
        finally:
            conn.close()
        return result
