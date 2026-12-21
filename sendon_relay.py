"""Restricted HTTPS transport for Sendon calls from the checkout outbox."""
import hmac
import ipaddress
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SENDON_ORIGIN = 'https://api.sendon.io'
SEND_PATH = '/v2/messages/kakao/alim-talk'
PROFILE_LIST_PATH = '/v2/messages/kakao/send-profiles'
TEMPLATE_LIST_PATH = re.compile(r'/v2/messages/kakao/send-profiles/[A-Za-z0-9_-]{1,120}/templates')
STATUS_PATH = re.compile(r'/v2/statistics/messaging/groups/[a-fA-F0-9-]{36}/messages')
MAX_BYTES = 100_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_for(env, path, authorization, data=None):
    headers = {'Authorization': authorization}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    relay = env.get('SENDON_RELAY_URL', '').strip().rstrip('/')
    token = env.get('SENDON_RELAY_TOKEN', '')
    if relay or token:
        parsed = urlsplit(relay)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                or parsed.path or parsed.query or parsed.fragment or len(token) < 32):
            raise ValueError('Invalid Sendon relay configuration')
        headers['X-Sendon-Relay-Token'] = token
    return Request((relay or SENDON_ORIGIN) + path, data=data, headers=headers)


def handler_for(token, upstream=None):
    if len(token) < 32:
        raise ValueError('Sendon relay token must be at least 32 characters')
    open_upstream = upstream or build_opener(NoRedirect).open

    class RelayHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, data=b''):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def forward(self):
            method = self.command
            if method == 'GET' and self.path == '/healthz':
                return self.reply(200, b'{"status":"ok"}')
            check_egress = method == 'GET' and self.path == '/egress'
            if not (check_egress or (method == 'POST' and self.path == SEND_PATH)
                    or (method == 'GET' and (self.path == PROFILE_LIST_PATH
                        or TEMPLATE_LIST_PATH.fullmatch(self.path) or STATUS_PATH.fullmatch(self.path)))):
                return self.reply(404)
            provided = self.headers.get('X-Sendon-Relay-Token', '')
            if not hmac.compare_digest(token.encode(), provided.encode()):
                return self.reply(401)
            if check_egress:
                try:
                    with open_upstream(Request('https://api.ipify.org?format=json'), timeout=5) as response:
                        address = ipaddress.IPv4Address(json.loads(response.read(200))['ip'])
                except (OSError, ValueError, KeyError, TypeError):
                    return self.reply(502)
                return self.reply(200, json.dumps({'ip': str(address)}).encode())
            authorization = self.headers.get('Authorization', '')
            if not re.fullmatch(r'Basic [A-Za-z0-9+/=]+', authorization):
                return self.reply(400)
            data = None
            if method == 'POST':
                length = self.headers.get('Content-Length', '')
                if not length.isascii() or not length.isdigit() or not 0 < int(length) <= MAX_BYTES:
                    return self.reply(413)
                self.connection.settimeout(5)
                try:
                    data = self.rfile.read(int(length))
                except OSError:
                    return self.reply(400)
                if len(data) != int(length):
                    return self.reply(400)
            try:
                with open_upstream(request_for({}, self.path, authorization, data), timeout=8) as response:
                    status, body = response.status, response.read(MAX_BYTES + 1)
            except HTTPError as error:
                return self.reply(error.code if 400 <= error.code < 600 else 502)
            except OSError:
                return self.reply(502)
            if len(body) > MAX_BYTES or not 200 <= status < 300:
                return self.reply(502)
            return self.reply(status, body)

        do_GET = do_POST = forward

    return RelayHandler


if __name__ == '__main__':
    host = '0.0.0.0'
    port = int(os.environ.get('PORT', '10000'))
    ThreadingHTTPServer((host, port), handler_for(os.environ['SENDON_RELAY_TOKEN'])).serve_forever()
