import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from http.cookies import SimpleCookie

ROOT = Path(__file__).parent
lock = threading.RLock()
sessions = {}
pairs = {}
waiting = []
reports = {}
bans = {}
strikes = {}


def now():
    return int(time.time())


def client_ip(handler):
    # Render terminates HTTPS at its proxy and forwards the visitor IP.
    forwarded = handler.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()[:64]
    return handler.client_address[0]


def blocked(ip):
    until = bans.get(ip, 0)
    return until == -1 or until > now()


def leave(session_id):
    if session_id in waiting:
        waiting.remove(session_id)
    user = sessions.get(session_id)
    if not user:
        return
    pair_id = user.get('pair')
    user['pair'] = None
    user['audio'] = None
    if pair_id in pairs:
        for member in pairs[pair_id]['users']:
            if member in sessions:
                sessions[member]['pair'] = None
                sessions[member]['audio'] = None
        del pairs[pair_id]


def match_waiting():
    # Pair the oldest two live people waiting. If only the same two people
    # remain online after skipping, they are allowed to meet again.
    live = []
    for session_id in waiting:
        user = sessions.get(session_id)
        if (user and user.get('pair') is None and not blocked(user['ip'])
                and now() >= user.get('match_after', 0)):
            live.append(session_id)
    waiting[:] = live
    while len(waiting) >= 2:
        first = waiting.pop(0)
        second = waiting.pop(0)
        pair_id = secrets.token_hex(12)
        pairs[pair_id] = {'users': [first, second], 'reactions': {}, 'notes': {}, 'heard': set()}
        sessions[first]['pair'] = pair_id
        sessions[second]['pair'] = pair_id


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, status=200, cookie=None, content_type='application/json'):
        body = json.dumps(data, ensure_ascii=False).encode() if content_type == 'application/json' else data
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Permissions-Policy', 'geolocation=(self), microphone=(self)')
        self.send_header('Content-Length', str(len(body)))
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path == '/':
            return self.reply((ROOT / 'index.html').read_bytes(), content_type='text/html; charset=utf-8')
        if path == '/health':
            return self.reply({'status': 'ok'})
        if path == '/api/state':
            return self.do_POST()
        return self.reply({'error': 'not found'}, 404)

    def do_POST(self):
        path = self.path.split('?', 1)[0]
        ip = client_ip(self)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 <= length <= 600_000:
                raise ValueError('invalid size')
            data = json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(data, dict):
                raise ValueError('invalid body')
        except Exception:
            return self.reply({'error': 'invalid request'}, 400)

        with lock:
            if blocked(ip):
                return self.reply({'error': 'banned'}, 403)

            cookie_header = self.headers.get('Cookie', '')
            parsed = SimpleCookie(cookie_header)
            session_id = parsed['echo'].value if 'echo' in parsed else ''
            cookie = None
            if session_id not in sessions:
                session_id = secrets.token_urlsafe(24)
                sessions[session_id] = {'ip': ip, 'pair': None, 'audio': None, 'last': now(), 'match_after': 0}
                secure = '; Secure' if self.headers.get('X-Forwarded-Proto', '').lower() == 'https' else ''
                cookie = f'echo={session_id}; HttpOnly; SameSite=Strict; Path=/; Max-Age=86400{secure}'

            user = sessions[session_id]
            user['last'] = now()

            for old_id, old_user in list(sessions.items()):
                if now() - old_user['last'] > 120:
                    leave(old_id)
                    sessions.pop(old_id, None)

            pair = pairs.get(user['pair'])
            other = next((member for member in pair['users'] if member != session_id), None) if pair else None

            def out(payload, status=200):
                return self.reply(payload, status, cookie)

            if path == '/api/join':
                leave(session_id)
                country = data.get('country', '')
                user['country'] = country if isinstance(country, str) and len(country) == 2 and country.isascii() and country.isalpha() else ''
                user['match_after'] = 0
                if session_id not in waiting:
                    waiting.append(session_id)
                match_waiting()

            elif path == '/api/skip':
                # End this pair for both people, then keep both in the matching queue.
                pair_id = user.get('pair')
                pair_to_skip = pairs.get(pair_id)
                other = next((member for member in pair_to_skip['users'] if member != session_id), None) if pair_to_skip else None
                if pair_to_skip:
                    pairs.pop(pair_id, None)
                    for member_id in pair_to_skip['users']:
                        member = sessions.get(member_id)
                        if member:
                            member['pair'] = None
                            member['audio'] = None
                            # Brief cooldown prevents instant rematching from hiding
                            # the searching screen; after it expires they can meet again.
                            member['match_after'] = now() + 3
                            if member_id not in waiting:
                                waiting.append(member_id)
                elif session_id not in waiting:
                    waiting.append(session_id)
                match_waiting()

            elif path == '/api/leave':
                leave(session_id)

            elif path == '/api/audio':
                pair = pairs.get(user['pair'])
                if not pair or data.get('pair') != user['pair'] or user['audio']:
                    return out({'error': 'not ready'}, 409)
                audio = data.get('audio')
                if not isinstance(audio, str) or not audio.startswith(('data:audio/webm', 'data:audio/mp4', 'data:audio/ogg')):
                    return out({'error': 'invalid audio'}, 400)
                user['audio'] = audio

            elif path in ('/api/heard', '/api/note'):
                pair = pairs.get(user['pair'])
                other = next((member for member in pair['users'] if member != session_id), None) if pair else None
                if not pair or data.get('pair') != user['pair'] or not user['audio'] or not sessions[other]['audio']:
                    return out({'error': 'not ready'}, 409)
                if path == '/api/heard':
                    pair['heard'].add(session_id)
                else:
                    note = data.get('note')
                    if session_id not in pair['heard'] or session_id in pair['notes']:
                        return out({'error': 'note unavailable'}, 409)
                    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 60 or re.search(r'https?://|www\.|[\w.+-]+@[\w.-]+|(?:\d[\s()+.-]*){7,}', note, re.I):
                        return out({'error': 'invalid note'}, 400)
                    pair['notes'][session_id] = note.strip()

            elif path == '/api/react':
                pair = pairs.get(user['pair'])
                other = next((member for member in pair['users'] if member != session_id), None) if pair else None
                if not pair or data.get('pair') != user['pair'] or not user['audio'] or not sessions[other]['audio']:
                    return out({'error': 'not ready'}, 409)
                emoji = data.get('emoji')
                if emoji not in ['❤️', '😂', '👏', '🔥', '😮', '👍', '🥹']:
                    return out({'error': 'invalid reaction'}, 400)
                pair['reactions'][session_id] = emoji

            elif path in ('/api/accept', '/api/message'):
                return out({'error': 'removed'}, 410)

            elif path == '/api/report':
                pair = pairs.get(user['pair'])
                other = next((member for member in pair['users'] if member != session_id), None) if pair else None
                if pair and other and data.get('pair') == user['pair']:
                    target_ip = sessions[other]['ip']
                    reason = str(data.get('reason', ''))[:300]
                    if ip != target_ip:
                        reports[(ip, target_ip)] = {'reporter': ip, 'target': target_ip, 'reason': reason, 'created': now()}
                        count = sum(1 for report in reports.values() if report['target'] == target_ip)
                        if count >= 3:
                            level = strikes.get(target_ip, 0) + 1
                            strikes[target_ip] = level
                            bans[target_ip] = now() + 86400 if level == 1 else now() + 259200 if level == 2 else -1
                            for member_id, member in list(sessions.items()):
                                if member['ip'] == target_ip:
                                    leave(member_id)
                            for report_key in list(reports):
                                if reports[report_key]['target'] == target_ip:
                                    del reports[report_key]
                    leave(session_id)

            elif path != '/api/state':
                return out({'error': 'not found'}, 404)

            if path == '/api/state':
                match_waiting()
            pair = pairs.get(user['pair'])
            other = next((member for member in pair['users'] if member != session_id), None) if pair else None
            active_users = sum(1 for active in sessions.values() if now() - active['last'] <= 15)
            return out({
                'state': 'match' if pair else 'waiting' if session_id in waiting else 'idle',
                'activeUsers': active_users,
                'pair': user['pair'],
                'country': user.get('country', ''),
                'peerCountry': sessions[other].get('country', '') if other else '',
                'ownAudio': bool(user['audio']),
                'audio': sessions[other]['audio'] if other and user['audio'] else None,
                'heard': bool(pair and session_id in pair['heard']),
                'ownNote': pair['notes'].get(session_id, '') if pair else '',
                'peerNote': pair['notes'].get(other, '') if pair else '',
                'ownReaction': pair['reactions'].get(session_id, '') if pair else '',
                'peerReaction': pair['reactions'].get(other, '') if pair else ''
            })

    def log_message(self, format, *args):
        # Keep request logs minimal; do not print visitor IP addresses.
        pass


if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8000'))
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    print(f'ECHO listening on port {port}')
    server.serve_forever()
