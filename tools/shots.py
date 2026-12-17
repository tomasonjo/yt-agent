"""shots.py: the owners' shot review page. A small web app on this computer (http://127.0.0.1:8765) that shows each
Short shot by shot: the video (or, before it is rendered, the shots from the spec) with a timeline of its shots and the
text over each. Click a shot and a side panel shows what only the graph connects cheaply: the other Shorts that use
the same seconds of its clip, the owners' earlier comments on that clip in any video, and the lessons that name the
clip or are about the Short's animal or place. Pause anywhere and write a comment on that shot: the page grabs the
exact frame you were looking at and saves it beside the comment. The agent reads the comments, fixes the Short, and
marks each one done with a reply that shows under it.

  python3 tools/shots.py serve [--port 8765] [--open]     start the page (Ctrl-C stops it); --open opens a browser
  python3 tools/shots.py comments [<date>] [--all]        the open comments (--all: the done ones too), each with its
                                                          shot, the clip and seconds, and the frame they saw (Read it)
  python3 tools/shots.py done <date> <id> "<reply>"       mark a comment fixed, with what you changed. Mark it AFTER
                                                          the render that fixes it: once the Short is rendered again,
                                                          the page tucks fixed comments away under "earlier versions"

Everything the page shows comes from the graph (tools/catalogue.py, RelateDB). The files stay the truth: a comment is
written to shorts/<date>/comments.json (and comment_frames/<id>.jpg when a short.mp4 exists), and the graph picks it
up on the next read, because every question rebuilds the graph first when a file is newer. Comments are not part of
the approval signature, so a comment never makes an approved Short "changed after approval".
Listens on 127.0.0.1 only. The page itself is tools/shots.html, read fresh on every load.
"""
import argparse, base64, contextlib, fcntl, json, os, re, sys, time, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalogue as cat   # noqa: E402  (also moves to the repo root)

ID = re.compile(r'^\d{4}-\d\d-\d\d(?:-\d+)?$')


def now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def short_dir(sid):
    if not ID.match(sid or '') or not os.path.isfile(f'shorts/{sid}/spec.json'):
        raise ValueError(f'no Short {sid}')
    return f'shorts/{sid}'


@contextlib.contextmanager
def comments_file(sid):
    """comments.json of one Short, read and written under a lock (the page and the agent may write at once)."""
    d = short_dir(sid)
    os.makedirs('.cache', exist_ok=True)
    with open(f'.cache/comments-{sid}.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = cat.read_json(f'{d}/comments.json') or {'comments': []}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            with open(f'{d}/comments.json.tmp', 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write('\n')
            os.replace(f'{d}/comments.json.tmp', f'{d}/comments.json')


def add_comment(body):
    sid = body.get('short') or ''
    d = short_dir(sid)
    text = (body.get('text') or '').strip()
    if not text:
        raise ValueError('write something first')
    if len(text) > 4000:
        raise ValueError('the comment is too long')
    shots = cat.spec_shots(cat.read_json(f'{d}/spec.json') or {})   # the files, not the graph: they are the truth
    n = body.get('shot')
    shot = next((s for s in shots if s['n'] == n), None) if n is not None else None
    if n is not None and not shot:
        raise ValueError(f'no shot {n}')
    at = body.get('at_s')
    at = round(float(at), 2) if isinstance(at, (int, float)) else (shot['t'] if shot else None)
    frame = None
    if body.get('frame') and os.path.isfile(f'{d}/short.mp4'):   # the picture they were looking at, from the player
        m = re.fullmatch(r'data:image/jpeg;base64,([A-Za-z0-9+/=]+)', body['frame'])
        jpg = base64.b64decode(m.group(1)) if m else b''
        if not jpg.startswith(b'\xff\xd8') or len(jpg) > 8_000_000:
            raise ValueError('the picture is not a jpg')
        frame = jpg
    with comments_file(sid) as data:
        cid = 'c%d' % (max([int(c['id'][1:]) for c in data['comments'] if re.fullmatch(r'c\d+', str(c.get('id')))] or [0]) + 1)
        c = {'id': cid, 'shot': n, 'at_s': at, 'text': text, 'status': 'open', 'reply': '', 'created': now_iso(),
             'render': cat.render_sig(d)}
        if shot:
            c['clip'], c['clip_s'] = shot['clip'], round(shot['in'] + (at - shot['t']), 2)
        if frame:
            os.makedirs(f'{d}/comment_frames', exist_ok=True)
            with open(f'{d}/comment_frames/{cid}.jpg', 'wb') as f:
                f.write(frame)
            c['frame'] = f'comment_frames/{cid}.jpg'
        data['comments'].append(c)
    return c


def mark_done(sid, cid, reply):
    d = short_dir(sid)
    with comments_file(sid) as data:
        c = next((c for c in data['comments'] if c.get('id') == cid), None)
        if not c:
            raise ValueError(f'no comment {cid} in {sid}')
        c.update(status='done', reply=reply, done_at=now_iso(), done_render=cat.render_sig(d))


# ---------- HTTP ----------
TYPES = {'.html': 'text/html; charset=utf-8', '.jpg': 'image/jpeg', '.mp4': 'video/mp4', '.json': 'application/json'}
FILES = re.compile(r'^/file/(shorts/\d{4}-\d\d-\d\d(?:-\d+)?/(?:short\.mp4|thumb\.jpg|comment_frames/c\d+\.jpg))$')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):   # quiet: one line per error only
        if args and str(args[1])[:1] in '45':
            sys.stderr.write('%s %s\n' % (self.address_string(), fmt % args))

    def send(self, code, body, ctype='application/json'):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode() if ctype == 'application/json' else str(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        """A file with Range support, so the video player can seek."""
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range') or '')
        if m and (m.group(1) or m.group(2)):
            start = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
            end = int(m.group(2)) if m.group(1) and m.group(2) else size - 1
            end, code = min(end, size - 1), 206
            if start > end:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.end_headers()
                return
        self.send_response(code)
        self.send_header('Content-Type', TYPES.get(os.path.splitext(path)[1], 'application/octet-stream'))
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        if code == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        with open(path, 'rb') as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(left, 1 << 18))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ('/', '/index.html'):
                with open('tools/shots.html', 'rb') as f:
                    return self.send(200, f.read(), TYPES['.html'])
            if u.path == '/api/shorts':
                return self.send(200, {'shorts': cat.short_list()})
            if u.path == '/api/short':
                d = cat.short_detail(q.get('id', ''))
                if not d:
                    return self.send(404, {'error': 'no such Short'})
                for c in d['comments']:   # the frame as a URL the page can load
                    c['frame_url'] = f"/file/{c['frame']}" if c.get('frame') else None
                d['video_url'] = f"/file/shorts/{d['short']['id']}/short.mp4" if d['short']['video'] else None
                return self.send(200, d)
            m = FILES.match(u.path)
            if m and os.path.isfile(m.group(1)):
                return self.send_file(m.group(1))
            return self.send(404, 'not found\n', 'text/plain')
        except Exception as e:   # noqa: BLE001  (the page shows the error)
            return self.send(500, {'error': str(e)})

    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            if n > 12_000_000:
                return self.send(413, {'error': 'too big'})
            body = json.loads(self.rfile.read(n) or b'{}')
            if self.path == '/api/comment':
                return self.send(200, add_comment(body))
            return self.send(404, {'error': 'not found'})
        except (ValueError, KeyError, TypeError) as e:
            return self.send(400, {'error': str(e)})
        except Exception as e:   # noqa: BLE001
            return self.send(500, {'error': str(e)})


def serve(port, open_browser):
    try:
        httpd = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    except OSError as e:
        sys.exit(f'cannot start on port {port}: {e}')
    url = f'http://127.0.0.1:{port}/'
    print(f'Shot review is running: {url}\nLeave this window open while you review; Ctrl-C stops it.', flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------- the command line ----------
def comments_cmd(sid, show_all):
    if sid:
        short_dir(sid)
    rows = [c for c in cat.comments_list(sid or '') if show_all or c['status'] == 'open']
    if not rows:
        print('no comments yet' if show_all else 'no open comments')
        return
    shots = {}
    for c in rows:
        if c['short'] not in shots:
            shots[c['short']] = {s['n']: s for s in cat.rows(cat.Q_SHOTS, id=c['short'])}
            info = cat.rows('MATCH (v:Short {id: $id}) RETURN v.title AS title, v.state AS state', id=c['short'])[0]
            print(f"== {c['short']}  {info['title'] or ''}  [{info['state']}]")
        s = shots[c['short']].get(c['shot'])
        where = f"shot {c['shot']}" if c['shot'] is not None else 'the whole Short'
        print(f"  {c['id']} [{c['status']}{', earlier version' if c['earlier'] else ''}] {where}"
              + (f", at {c['at_s']:.1f} s of the Short" if c['at_s'] is not None else '') + f"  ({c['created']})")
        print(f"     \"{c['text']}\"")
        if c['clip']:
            print(f"     clip {c['clip']} at {c['clip_s']:.1f} s" if c['clip_s'] is not None else f"     clip {c['clip']}")
        if s and c['shot_unchanged']:
            print(f"     shot {s['n']} now: {s['clip']} @ {s['in']:.1f}-{s['in'] + s['dur']:.1f} s"
                  + (f", text \"{s['text']}\"" if s['text'] else ''))
        elif c['shot'] is not None:
            print(f"     the shot changed since: shot {c['shot']} is now "
                  + (f"{s['clip']} @ {s['in']:.1f}-{s['in'] + s['dur']:.1f} s" if s else 'gone'))
        if c['frame']:
            print(f"     what they saw: {c['frame']}")
        if c['status'] == 'open' and not c['current']:
            print('     (written on an earlier render)')
        if c['reply']:
            print(f"     reply: {c['reply']}")


def main(argv):
    if not argv or argv[0] not in ('serve', 'comments', 'done'):
        print(__doc__)
        sys.exit(2 if argv else 0)
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == 'serve':
            ap = argparse.ArgumentParser(prog='shots.py serve')
            ap.add_argument('--port', type=int, default=8765)
            ap.add_argument('--open', action='store_true')
            a = ap.parse_args(rest)
            serve(a.port, a.open)
        elif cmd == 'comments':
            ap = argparse.ArgumentParser(prog='shots.py comments')
            ap.add_argument('date', nargs='?')
            ap.add_argument('--all', action='store_true')
            a = ap.parse_args(rest)
            comments_cmd(a.date, a.all)
        else:
            if len(rest) != 3 or not rest[2].strip():
                sys.exit('usage: python3 tools/shots.py done <date> <id> "<what you changed>"')
            mark_done(rest[0], rest[1], rest[2].strip())
            print(f'comment {rest[1]} in {rest[0]} marked fixed')
    except ValueError as e:
        sys.exit(f'shots: {e}')


if __name__ == '__main__':
    main(sys.argv[1:])
