"""Minimal OAuth 2.1 server for clients that cannot send a fixed token (Gemini).

It keeps no database. Client IDs, codes and tokens are signed with a key that
comes from the MCP token. A new MCP token revokes all of them.
The user signs in by entering the MCP token one time on the sign-in page.
"""

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

CODE_TTL = 300
ACCESS_TTL = 3600
REFRESH_TTL = 365 * 86400
MAX_BODY = 16 * 1024

# Exact redirect URIs, then patterns. Add others with OAUTH_REDIRECT_URIS.
REDIRECT_URIS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://vscode.dev/redirect",
    "https://grok.com/connectors-oauth-exchange-code/",
    "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback",
    "https://www.perplexity.ai/rest/connections/oauth_callback",
    "https://enterprise.perplexity.ai/rest/connections/oauth_callback",
    # Cursor and Grok Bot
    "cursor://anysphere.cursor-mcp/oauth/callback",
    "https://www.cursor.com/agents/mcp/oauth/callback",
}
REDIRECT_PATTERNS = (
    # Gemini: https://developers.google.com/connected-apps/mcp/oauth
    r"https://oauth-redirect(-sandbox|-test)?\.googleusercontent\.com/[ra]/[A-Za-z0-9_-]+",
    r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]+",
    # Microsoft Copilot Studio: one shared address, or one for each connector.
    r"https://global\.consent\.azure-apim\.net/redirect(/[A-Za-z0-9._-]+)?",
    # Local clients, for example a command-line tool.
    r"http://(localhost|127\.0\.0\.1)(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?",
)

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to comfyui-mcp</title><style>
body{{font-family:system-ui,sans-serif;max-width:26rem;margin:3rem auto;padding:0 1rem}}
input,button{{box-sizing:border-box;width:100%;padding:.8rem;margin:.4rem 0;font-size:1rem}}
.error{{color:#c00}}</style></head><body>
<h1>Allow access?</h1>
<p>An app wants to control your ComfyUI and use your GPU.
It returns to <b>{host}</b>.</p>
<p>Continue only if you started this connection.</p>
{error}
<form method="post" action="/oauth/authorize">{hidden}
<label>MCP token<input type="password" name="token" required autocomplete="current-password"></label>
<button type="submit">Allow</button></form></body></html>"""

PAGE_HEADERS = {
    "cache-control": "no-store",
    # No form-action: some browsers also apply it to the redirect after sign-in.
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'",
    "referrer-policy": "no-referrer",
}
NO_STORE = {"cache-control": "no-store", "pragma": "no-cache"}
PARAMS = ("response_type", "client_id", "redirect_uri", "state", "scope",
          "code_challenge", "code_challenge_method", "resource")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def short_hash(text: str) -> str:
    return b64(hashlib.sha256(text.encode()).digest()[:16])


def error(code: str, description: str = "", status: int = 400):
    # Never print codes, tokens or secrets.
    print(f"oauth: error {code} {description}", flush=True)
    body = {"error": code}
    if description:
        body["error_description"] = description
    return JSONResponse(body, status_code=status, headers=NO_STORE)


class OAuth:
    def __init__(self, token: str, public_url: str = "", extra_redirects: str = ""):
        self.token = token
        self.key = hmac.new(token.encode(), b"comfyui-mcp-oauth-v1", hashlib.sha256).digest()
        self.public_url = public_url.rstrip("/")
        self.redirects = REDIRECT_URIS | set(extra_redirects.split())
        self.used_codes: dict[str, int] = {}

    # Signed values

    def mac(self, text: str) -> str:
        return b64(hmac.new(self.key, text.encode(), hashlib.sha256).digest())

    def sign(self, kind: str, data: dict) -> str:
        body = b64(json.dumps(data, separators=(",", ":")).encode())
        return f"{body}.{self.mac(f'{kind}.{body}')}"

    def read(self, kind: str, value: str) -> dict | None:
        body, _, mac = value.partition(".")
        if not hmac.compare_digest(mac.encode(), self.mac(f"{kind}.{body}").encode()):
            return None
        data = json.loads(unb64(body))
        if "exp" in data and data["exp"] < time.time():
            return None
        return data

    # Used by the MCP endpoint

    def base_url(self, request) -> str:
        return self.public_url or f"https://{request.headers.get('host', '')}"

    def authorized(self, request) -> bool:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not value:
            return False
        if hmac.compare_digest(value.encode(), self.token.encode()):
            return True
        return self.read("access", value) is not None

    def unauthorized(self, request) -> Response:
        url = f"{self.base_url(request)}/.well-known/oauth-protected-resource/mcp"
        return Response("Unauthorized", status_code=401,
                        headers={"www-authenticate": f'Bearer resource_metadata="{url}"'})

    # Endpoints

    async def resource_metadata(self, request):
        base = self.base_url(request)
        return JSONResponse({
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp"],
        })

    async def server_metadata(self, request):
        base = self.base_url(request)
        return JSONResponse({
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "none", "client_secret_post", "client_secret_basic"],
            "scopes_supported": ["mcp"],
        })

    def redirect_ok(self, uri) -> bool:
        return isinstance(uri, str) and (
            uri in self.redirects or any(re.fullmatch(p, uri) for p in REDIRECT_PATTERNS))

    async def body(self, request) -> bytes:
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_BODY:
                return b""
        return data

    async def form(self, request) -> dict:
        data = (await self.body(request)).decode(errors="replace")
        return {k: v[0] for k, v in parse_qs(data).items()}

    async def register(self, request):
        try:
            info = json.loads(await self.body(request))
            uris = info["redirect_uris"]
            method = info.get("token_endpoint_auth_method", "client_secret_basic")
        except (ValueError, KeyError, TypeError, AttributeError):
            return error("invalid_client_metadata")
        if not isinstance(uris, list) or not 0 < len(uris) <= 20:
            return error("invalid_redirect_uri")
        bad = [u for u in uris if not self.redirect_ok(u)]
        if bad:
            for u in bad:
                print(f"oauth: refused redirect URI {u!r:.200}", flush=True)
            return error("invalid_redirect_uri", "This redirect URI is not allowed.")
        if method not in ("none", "client_secret_post", "client_secret_basic"):
            return error("invalid_client_metadata", "Unsupported auth method.")
        # Store short hashes, so the client ID stays short.
        client_id = self.sign("client", {
            "r": [short_hash(u) for u in uris], "m": method, "n": secrets.token_hex(4)})
        reply = {
            "client_id": client_id,
            "client_id_issued_at": int(time.time()),
            "redirect_uris": uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": method,
        }
        if method != "none":
            reply["client_secret"] = self.mac(f"secret.{client_id}")
            reply["client_secret_expires_at"] = 0
        print(f"oauth: client registered, auth method {method}", flush=True)
        return JSONResponse(reply, status_code=201, headers=NO_STORE)

    def page(self, params: dict, message: str = "", status: int = 200):
        hidden = "".join(
            f'<input type="hidden" name="{k}" value="{html.escape(params[k])}">'
            for k in PARAMS if k in params)
        return HTMLResponse(
            PAGE.format(
                host=html.escape(urlsplit(params["redirect_uri"]).netloc),
                error=f'<p class="error">{message}</p>' if message else "",
                hidden=hidden),
            status_code=status, headers=PAGE_HEADERS)

    async def authorize(self, request):
        post = request.method == "POST"
        params = await self.form(request) if post else dict(request.query_params)
        client = self.read("client", params.get("client_id", ""))
        uri = params.get("redirect_uri", "")
        # Never redirect to a URI that this client did not register.
        # An address that is no longer allowed stops here too.
        if client is None or short_hash(uri) not in client["r"] or not self.redirect_ok(uri):
            print("oauth: authorize refused, unknown client or redirect URI", flush=True)
            return Response("Unknown client or redirect URI.", status_code=400)
        if (params.get("response_type") != "code"
                or params.get("code_challenge_method") != "S256"
                or not params.get("code_challenge")):
            print("oauth: authorize refused, no PKCE S256", flush=True)
            return Response("The request must use a code with PKCE S256.", status_code=400)
        if not post:
            return self.page(params)
        entered = params.get("token", "").strip()
        if not hmac.compare_digest(entered.encode(), self.token.encode()):
            return self.page(params, "Wrong token.", status=401)
        code = self.sign("code", {
            "c": short_hash(params["client_id"]), "r": short_hash(uri),
            "p": params["code_challenge"], "n": secrets.token_hex(8),
            "exp": int(time.time()) + CODE_TTL})
        print(f"oauth: sign-in accepted, returns to {urlsplit(uri).netloc}", flush=True)
        query = {"code": code}
        if "state" in params:
            query["state"] = params["state"]
        joiner = "&" if "?" in uri else "?"
        return RedirectResponse(uri + joiner + urlencode(query), status_code=303,
                                headers={**NO_STORE, "referrer-policy": "no-referrer"})

    async def issue(self, request):
        form = await self.form(request)
        client_id = form.get("client_id", "")
        secret = form.get("client_secret", "")
        scheme, _, basic = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "basic":
            try:
                user, _, password = base64.b64decode(basic).decode().partition(":")
            except ValueError:
                return error("invalid_client", "Bad Basic header.", status=401)
            client_id, secret = unquote(user), unquote(password)
        client = self.read("client", client_id)
        if client is None:
            return error("invalid_client", "Unknown client ID.", status=401)
        if client["m"] != "none" and not hmac.compare_digest(
                secret.encode(), self.mac(f"secret.{client_id}").encode()):
            why = "Wrong client secret." if secret else "No client secret."
            return error("invalid_client", why, status=401)
        owner = short_hash(client_id)
        grant = form.get("grant_type")

        if grant == "authorization_code":
            code = self.read("code", form.get("code", ""))
            challenge = b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
            if (code is None or code["c"] != owner
                    or code["r"] != short_hash(form.get("redirect_uri", ""))
                    or not hmac.compare_digest(code["p"].encode(), challenge.encode())):
                if code is None:
                    why = "The code is wrong or expired."
                elif code["c"] != owner:
                    why = "The code belongs to another client."
                elif code["r"] != short_hash(form.get("redirect_uri", "")):
                    why = "redirect_uri does not match."
                else:
                    why = "PKCE check failed." if form.get("code_verifier") else "No code_verifier."
                return error("invalid_grant", why)
            now = time.time()
            self.used_codes = {n: e for n, e in self.used_codes.items() if e > now}
            if code["n"] in self.used_codes:
                return error("invalid_grant", "The code was already used.")
            self.used_codes[code["n"]] = code["exp"]
            refresh = self.sign("refresh", {"c": owner, "exp": int(now) + REFRESH_TTL})
        elif grant == "refresh_token":
            # Google asks for the same refresh token each time.
            refresh = form.get("refresh_token", "")
            data = self.read("refresh", refresh)
            if data is None or data["c"] != owner:
                return error("invalid_grant", "Bad refresh token.")
        else:
            return error("unsupported_grant_type")

        print(f"oauth: token issued for grant {grant}", flush=True)
        access = self.sign("access", {"c": owner, "exp": int(time.time()) + ACCESS_TTL})
        return JSONResponse({
            "access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
            "refresh_token": refresh, "scope": "mcp"}, headers=NO_STORE)

    def routes(self) -> list:
        routes = [
            Route("/oauth/register", self.register, methods=["POST"]),
            Route("/oauth/authorize", self.authorize, methods=["GET", "POST"]),
            Route("/oauth/token", self.issue, methods=["POST"]),
        ]
        # Clients look for the metadata with and without the /mcp suffix.
        for suffix in ("", "/mcp"):
            routes += [
                Route(f"/.well-known/oauth-protected-resource{suffix}", self.resource_metadata),
                Route(f"/.well-known/oauth-authorization-server{suffix}", self.server_metadata),
                Route(f"/.well-known/openid-configuration{suffix}", self.server_metadata),
            ]
        return routes
