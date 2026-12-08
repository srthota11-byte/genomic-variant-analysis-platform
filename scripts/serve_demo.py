"""Serve the exported demo at its real project path, without route rewrites."""
import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


class ProjectHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.serve(True)

    def do_HEAD(self):
        self.serve(False)

    def serve(self, body):
        path = urlsplit(self.path).path
        if path != mount and not path.startswith(mount + "/"):
            self.send_error(404)
            return
        if path == mount:
            self.send_response(301)
            self.send_header("Location", mount + "/")
            self.end_headers()
            return
        self.path = path[len(mount):]
        (super().do_GET if body else super().do_HEAD)()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default=4173, type=int)
    parser.add_argument("--mount", default="/genomic-variant-analysis-platform")
    args = parser.parse_args()
    mount = args.mount.rstrip("/")
    export = Path("web/out")
    if not (export / "index.html").is_file():
        parser.error("build the Pages export in web/out first")
    ThreadingHTTPServer(("127.0.0.1", args.port),
                        lambda *a, **kw: ProjectHandler(*a, directory=str(export), **kw)).serve_forever()
