"""Health server and one posting loop. All Slack callbacks are gone."""
import json
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import posting
import posting_state


class Health:
    def __init__(self, clock=time.time):
        self.clock=clock; self.heartbeat=0; self.error='starting';self.last_post=clock();self.stalled=False

    def update(self, result):
        now=self.clock();self.heartbeat=now;self.error=''
        if result['sent']:self.last_post=now
        self.stalled=bool(result['waiting'] and result['oldest'] and now-result['oldest']>7200 and now-self.last_post>14400)
        if result['errors']:self.error=result['errors'][0]

    def snapshot(self):
        reasons=[]
        if self.clock()-self.heartbeat>600:reasons.append('poster_heartbeat_stale')
        if self.error:reasons.append(self.error)
        if self.stalled:reasons.append('delivery_stalled')
        return {'ready':not reasons,'reasons':reasons,'mode':'posting-only'}


def handler(health):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ('/healthz','/readyz'):
                self.send_error(404);return
            data=health.snapshot()
            self.send_response(200 if self.path=='/healthz' or data['ready'] else 503)
            self.send_header('Content-Type','application/json');self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_POST(self):
            self.send_response(410);self.end_headers()

        def log_message(self,*args):pass
    return Handler


def run():
    health=Health()
    server=ThreadingHTTPServer(('0.0.0.0',int(os.environ.get('PORT','8080'))),handler(health))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def stop(*_):raise SystemExit(0)
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    try:
        state=posting_state.configured()
        with state.exclusive():
            remote=posting.Remote();remote.verify()
            poster=posting.Poster(remote,state)
            monitor=state.get('__health__')
            health.last_post=monitor.get('last_post',health.last_post)
            while True:
                try:
                    result=poster.poll();health.update(result)
                    state.put('__health__',{'last_post':health.last_post})
                except posting.RemoteError as e:
                    health.error=e.reason  # No Slack alerts or business record writes.
                time.sleep(60)
    finally:server.shutdown();server.server_close()
