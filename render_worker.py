"""Entry point for the background worker on Render's free tier.

Render free instances must be *web services* (they need an open HTTP port), so this starts a tiny health endpoint on
$PORT and runs the Celery worker with the beat scheduler embedded (-B) next to it. One process, one service:

    python render_worker.py

Ping  https://<worker>.onrender.com/healthz  every 5-10 minutes (UptimeRobot / cron-job.org) so the free instance
does not go to sleep. If it does sleep, nothing is lost: tasks wait in Redis and the periodic sweep re-sends any ticket
e-mail that is still pending as soon as the worker wakes up.
"""
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'ok'
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def main():
    port = int(os.environ.get('PORT', '10000'))
    server = HTTPServer(('0.0.0.0', port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cmd = [sys.executable, '-m', 'celery', '-A', 'bookmyseat', 'worker', '-B', '-l', 'info',
           '--concurrency', os.environ.get('CELERY_CONCURRENCY', '2'), '--schedule', '/tmp/celerybeat-schedule']
    sys.exit(subprocess.call(cmd))


if __name__ == '__main__':
    main()
