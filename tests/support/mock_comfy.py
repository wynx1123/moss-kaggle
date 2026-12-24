"""Tiny fake ComfyUI for locally smoke-testing the gateway (no GPU needed)."""
import base64
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
SEEN = {"prompt": None, "uploads": []}


class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/system_stats"):
            return self._json({"system": {"device": "cpu"}, "devices": []})
        if self.path.startswith("/object_info"):
            return self._json({
                "SaveImage": {"input": {"required": {"filename_prefix": ["STRING"]}}},
                "LoraLoaderModelOnly": {"input": {"required": {"lora_name": [["mock-style.safetensors"]]}}},
            })
        if self.path.startswith("/history/"):
            pid = self.path.rsplit("/", 1)[-1]
            return self._json({pid: {"status": {"status_str": "success", "completed": True},
                                     "outputs": {"9": {"images": [{"filename": "koma_api_00001_.png",
                                                                   "subfolder": "", "type": "output"}]}}}})
        if self.path.startswith("/view"):
            self.send_response(200)
            self.send_header("content-type", "image/png")
            self.send_header("content-length", str(len(PNG)))
            self.end_headers()
            self.wfile.write(PNG)
            return
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(n)
        if self.path.startswith("/upload/image"):
            idx = len(SEEN["uploads"]) + 1
            name = f"mock_upload_{idx}.png"
            SEEN["uploads"].append(name)
            return self._json({"name": name, "subfolder": "", "type": "input"})
        if self.path.startswith("/prompt"):
            SEEN["prompt"] = json.loads(raw)
            with open("last_workflow.json", "w", encoding="utf-8") as f:
                json.dump(SEEN["prompt"], f, ensure_ascii=False, indent=1)
            return self._json({"prompt_id": "fake-prompt-id"})
        return self._json({"error": "not found"}, 404)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8188), H).serve_forever()
