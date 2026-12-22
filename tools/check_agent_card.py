#!/usr/bin/env python3
"""Fetch one A2A agent card and say, with a date, what was found.

Usage: python3 check_agent_card.py URL [URL ...]    (one JSON line per card)

Only public https addresses are fetched: a card list can name any address, so private, loopback and
link-local addresses are refused before any request is made. The card's own words are recorded; nothing
here checks that an agent is safe, only that its card loads and has the fields its declared version needs.
"""
import http.client
import ipaddress
import json
import socket
import ssl
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

MAX_BYTES = 200_000
TIMEOUT = 15
USER_AGENT = "CoordinAgent-cardcheck/1.0 (+https://coordinagent.org)"
V1_FIELDS = ("name", "description", "version", "supportedInterfaces", "capabilities", "defaultInputModes", "defaultOutputModes", "skills")
V03_FIELDS = ("name", "description", "url", "version", "capabilities", "defaultInputModes", "defaultOutputModes", "skills")


def refuse_reason(url: str) -> str | None:
    """None when the address is a public https address; otherwise why it is refused."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return "not an https address"
    try:
        found = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)}
    except socket.gaierror:
        return "name does not resolve"
    for text in found:
        if not ipaddress.ip_address(text).is_global:
            return f"resolves to a non-public address ({text})"
    return None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to an address it has just checked is public, so the name cannot resolve to something else between the check and the connection."""

    def connect(self) -> None:  # noqa: D102
        infos = socket.getaddrinfo(self.host, self.port or 443, proto=socket.IPPROTO_TCP)
        if not infos or any(not ipaddress.ip_address(info[4][0]).is_global for info in infos):
            raise OSError("resolves to a non-public address")
        last_error: OSError | None = None
        for info in infos:
            try:
                raw = socket.create_connection((info[4][0], info[4][1]), self.timeout)
            except OSError as problem:
                last_error = problem
                continue
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            return
        raise last_error or OSError("no address to connect to")


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:  # noqa: D102
        return self.do_open(_PinnedHTTPSConnection, req, context=ssl.create_default_context())


class _PublicOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(  # noqa: D102
        self, req: urllib.request.Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> urllib.request.Request | None:
        if refuse_reason(newurl):
            raise urllib.error.URLError(f"redirect refused: {refuse_reason(newurl)}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str) -> dict:
    """The raw result of one request: status, content type, final address, body text or an error."""
    why = refuse_reason(url)
    if why:
        return {"error": why}
    opener = urllib.request.build_opener(_PublicOnly, _PinnedHTTPSHandler, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with opener.open(request, timeout=TIMEOUT) as reply:
            body = reply.read(MAX_BYTES + 1)
            return {"status": reply.status, "type": reply.headers.get("Content-Type", ""), "final": reply.geturl(),
                    "body": body[:MAX_BYTES], "cut": len(body) > MAX_BYTES}
    except urllib.error.HTTPError as problem:
        return {"status": problem.code, "error": f"HTTP {problem.code}"}
    except (urllib.error.URLError, OSError, ValueError) as problem:
        return {"error": str(getattr(problem, "reason", problem))[:120]}


# Names shared by many unrelated owners: two sites under one of these are not the same site, and a few two-part endings.
SHARED = ("workers.dev", "pages.dev", "vercel.app", "onrender.com", "up.railway.app", "railway.app", "herokuapp.com", "netlify.app", "github.io",
          "fly.dev", "lovable.app", "streamlit.app", "hf.space", "web.app", "firebaseapp.com", "bolt.host", "deno.dev",
          "azurewebsites.net", "run.app", "appspot.com", "ngrok.io", "ngrok-free.app", "replit.app", "repl.co", "glitch.me",
          "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.nz", "co.jp", "co.kr", "com.br", "com.mx", "co.in", "co.za",
          "com.sg")


def _site(host: str) -> str:
    """The owner part of a host name: one label plus the ending, where the ending may be a shared hosting name."""
    host = host.lower().rstrip(".")
    for suffix in sorted(SHARED, key=len, reverse=True):
        if host.endswith("." + suffix) or host == suffix:
            owner = host[: -len(suffix)].rstrip(".").split(".")[-1]
            return f"{owner}.{suffix}" if owner else suffix
    return ".".join(host.split(".")[-2:])


def read_card(card: dict, card_url: str) -> dict:
    """What the card says, and which fields its declared version needs but lacks."""
    style = "1.0" if "supportedInterfaces" in card else ("0.3 or earlier" if "url" in card else "unclear")
    needed = V1_FIELDS if style == "1.0" else V03_FIELDS
    listed = card.get("supportedInterfaces")
    interfaces = [str(i.get("url", "")) for i in (listed if isinstance(listed, list) else []) if isinstance(i, dict)]
    if not interfaces and isinstance(card.get("url"), str):
        interfaces = [card["url"]]
    offered = card.get("skills")
    skills = [str(s.get("name", s.get("id", ""))) for s in (offered if isinstance(offered, list) else []) if isinstance(s, dict)]
    schemes = card.get("securitySchemes")
    related = [_site(urlsplit(u).hostname or "") == _site(urlsplit(card_url).hostname or "") for u in interfaces]
    provider = card.get("provider")
    return {
        "name": str(card.get("name", ""))[:120],
        "says": " ".join(str(card.get("description", "")).split())[:300],
        "skills": "; ".join(skills)[:300],
        "auth": ("declared: " + ", ".join(sorted(schemes))) if isinstance(schemes, dict) and schemes else "none declared",
        "spec_style": style,
        "declared_version": str(card.get("version", ""))[:40],
        "provider": str(provider.get("organization", ""))[:120] if isinstance(provider, dict) else "",
        "interfaces": interfaces[:5],
        "interface_on_related_domain": all(related) if related else None,
        "missing_fields": [f for f in needed if f not in card],
    }


def check(url: str) -> dict:
    """One card, start to finish. Never raises; a failure is recorded as the result."""
    result = {"card_url": url, "fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "reachable": "no", "valid_json": False}
    got = fetch(url)
    if "status" in got:
        result["http_status"] = got["status"]
    if "error" in got and "body" not in got:
        result["problem"] = got["error"]
        return result
    result["http_status"], result["content_type"], result["final_url"] = got["status"], got["type"].split(";")[0], got["final"]
    if got["cut"]:
        result["problem"] = f"card larger than {MAX_BYTES} bytes; not read"
        return result
    result["reachable"] = "yes"
    try:
        card = json.loads(got["body"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        result["problem"] = "not valid JSON"
        return result
    if not isinstance(card, dict):
        result["problem"] = "JSON is not an object"
        return result
    result["valid_json"] = True
    try:
        result.update(read_card(card, url))
    except (TypeError, ValueError, AttributeError, KeyError) as problem:
        result["problem"] = f"the card has fields of the wrong type ({type(problem).__name__})"
        result["valid_json"] = False
    return result


if __name__ == "__main__":
    for address in sys.argv[1:]:
        print(json.dumps(check(address), ensure_ascii=False))
