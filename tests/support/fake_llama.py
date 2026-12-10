"""Local owned child for lifecycle testing; contains no model or external calls."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200);self.end_headers();self.wfile.write(b'{"status":"ok"}')
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
        self.wfile.write(json.dumps({'id':'owned-child','object':'chat.completion','model':'koma-llm','choices':[{'index':0,'message':{'role':'assistant','content':body['messages'][0]['content']},'finish_reason':'stop'}]}).encode())
    def log_message(self,*args):pass

HTTPServer(('127.0.0.1',8090),Handler).serve_forever()
