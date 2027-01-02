"""Exercise the hardened local Ollama embedding adapter and its Synthesize integration."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_install import AGENT_SKILLS, InstallerFixture
from test_synthesize_links import LinkFixture

SOURCE = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SOURCE / "skills/synthesize/scripts"
DOCUMENTS_BIN = SCRIPTS_DIR / "ollama-embed-documents"
QUERIES_BIN = SCRIPTS_DIR / "ollama-embed-queries"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from synthlib import ollama_embed, semantic

EXPECTED_MODEL = "embeddinggemma-2:270m"
EXPECTED_DIGEST = "3963be2b16735897054a438b91f1bc64bf454df624967280be2a2d41874131aa"
EXPECTED_DIMENSION = 768

IDEAS = (
    ("water", "irrigate", "thirsty", "soak"),
    ("frost", "freezing", "cold"),
    ("bee", "pollinator", "hive"),
)


def make_tag_entry(**overrides):
    entry = {
        "name": EXPECTED_MODEL,
        "model": EXPECTED_MODEL,
        "digest": EXPECTED_DIGEST,
        "size": 308000000,
    }
    entry.update(overrides)
    return entry


def topic_vector(text):
    words = text.lower().replace(".", " ").replace("|", " ").replace(":", " ").split()
    values = [float(sum(words.count(word) for word in group)) for group in IDEAS]
    values.append(0.1)
    values.extend([0.0] * (EXPECTED_DIMENSION - len(values)))
    return values


def make_vector(first=3.0, second=4.0):
    vector = [0.0] * EXPECTED_DIMENSION
    vector[0] = first
    vector[1] = second
    return vector


class MockOllamaServer:
    def __init__(self, handler_state=None):
        self.state = handler_state if handler_state is not None else {}
        self.lock = threading.Lock()
        self.requests = []
        self.stop_event = threading.Event()
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _send_bytes(self, status, body, headers=None):
                self.send_response(status)
                extra = dict(headers or {})
                if "Content-Length" not in extra and "Transfer-Encoding" not in extra:
                    extra["Content-Length"] = str(len(body))
                if "Content-Type" not in extra:
                    extra["Content-Type"] = "application/json"
                extra.setdefault("Connection", "close")
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                if body:
                    self.wfile.write(body)
                self.wfile.flush()

            def _send_chunked(self, chunks, delay=0.0):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for chunk in chunks:
                        if server_ref.stop_event.is_set():
                            return
                        if delay:
                            if server_ref.stop_event.wait(delay):
                                return
                        self.wfile.write(("{:x}\r\n".format(len(chunk))).encode("ascii"))
                        self.wfile.write(chunk)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

            def do_GET(self):
                with server_ref.lock:
                    tags_call = sum(1 for req in server_ref.requests if req["path"] == "/api/tags") + 1
                    server_ref.requests.append({
                        "method": "GET",
                        "path": self.path,
                        "headers": dict(self.headers),
                    })
                    state = dict(server_ref.state)

                if self.path != "/api/tags":
                    self._send_bytes(404, b'{"error":"not found"}')
                    return

                if state.get("tags_redirect"):
                    self._send_bytes(
                        302,
                        b'{"error":"redirect"}',
                        headers={"Location": state["tags_redirect"]},
                    )
                    return

                if state.get("tags_status"):
                    body = state.get("tags_raw", b'{"error":"server failure"}')
                    self._send_bytes(state["tags_status"], body)
                    return

                if state.get("tags_content_length_override") is not None:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(state["tags_content_length_override"]))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return

                if state.get("tags_chunked_chunks") is not None:
                    self._send_chunked(state["tags_chunked_chunks"])
                    return

                if state.get("tags_raw") is not None:
                    self._send_bytes(200, state["tags_raw"])
                    return

                if tags_call == 2 and "post_tags_payload" in state:
                    payload = state["post_tags_payload"]
                else:
                    payload = state.get("tags_payload", {"models": [make_tag_entry()]})
                self._send_bytes(200, json.dumps(payload).encode("utf-8"))

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b""
                parsed_body = None
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    parsed_body = None

                with server_ref.lock:
                    server_ref.requests.append({
                        "method": "POST",
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": parsed_body,
                    })
                    state = dict(server_ref.state)

                if self.path != "/api/embed":
                    self._send_bytes(404, b'{"error":"not found"}')
                    return

                if state.get("embed_delay"):
                    if server_ref.stop_event.wait(state["embed_delay"]):
                        return

                if state.get("embed_chunked_chunks") is not None:
                    self._send_chunked(
                        state["embed_chunked_chunks"],
                        delay=state.get("embed_chunk_delay", 0.0),
                    )
                    return

                if state.get("embed_raw") is not None:
                    self._send_bytes(200, state["embed_raw"])
                    return

                if "embed_payload" in state:
                    payload = state["embed_payload"]
                else:
                    inputs = parsed_body["input"] if isinstance(parsed_body, dict) else []
                    vector_fn = state.get("vector_fn", topic_vector)
                    payload = {
                        "model": EXPECTED_MODEL,
                        "embeddings": [vector_fn(item) for item in inputs],
                    }
                self._send_bytes(200, json.dumps(payload).encode("utf-8"))

        class ReusableThreadingHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = ReusableThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def request_sequence(self):
        with self.lock:
            return ["{} {}".format(req["method"], req["path"]) for req in self.requests]

    def reset(self, **state):
        with self.lock:
            self.requests.clear()
            self.state.clear()
            self.state.update(state)

    def close(self):
        self.stop_event.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def run_entrypoint(program, stdin_bytes, *, port=None, extra_args=(), env_overrides=None):
    env = {
        key: value for key, value in os.environ.items()
        if key not in (
            ollama_embed.PORT_ENV,
            "http_proxy",
            "HTTP_PROXY",
            "https_proxy",
            "HTTPS_PROXY",
            "all_proxy",
            "ALL_PROXY",
            "OLLAMA_HOST",
        )
    }
    if port is not None:
        env[ollama_embed.PORT_ENV] = str(port)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [str(program), *extra_args],
        input=stdin_bytes,
        env=env,
        capture_output=True,
    )


class AdapterContractTests(unittest.TestCase):
    def setUp(self):
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def test_document_and_query_entrypoints_apply_prefixes_verify_tags_twice_and_ignore_proxies(self):
        proxy_env = {
            "http_proxy": "http://192.0.2.1:9",
            "HTTP_PROXY": "http://192.0.2.1:9",
            "https_proxy": "http://192.0.2.1:9",
            "HTTPS_PROXY": "http://192.0.2.1:9",
            "ALL_PROXY": "http://192.0.2.1:9",
            "OLLAMA_HOST": "http://192.0.2.1:9",
        }
        cases = (
            (DOCUMENTS_BIN, "title: none | text: "),
            (QUERIES_BIN, "task: search result | query: "),
        )
        for program, expected_prefix in cases:
            with self.subTest(program=program.name):
                self.ollama.reset(vector_fn=lambda _: make_vector(3.0, 4.0))
                result = run_entrypoint(
                    program,
                    json.dumps(["hello world", "second item"]).encode("utf-8"),
                    port=self.ollama.port,
                    env_overrides=proxy_env,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
                self.assertEqual(result.stderr, b"")
                self.assertEqual(
                    self.ollama.request_sequence(),
                    ["GET /api/tags", "POST /api/embed", "GET /api/tags"],
                )
                embed_request = self.ollama.requests[1]
                self.assertEqual(embed_request["body"], {
                    "model": EXPECTED_MODEL,
                    "input": [expected_prefix + "hello world", expected_prefix + "second item"],
                    "truncate": True,
                    "options": {"num_ctx": 2048},
                })
                reply = json.loads(result.stdout.decode("utf-8"))
                self.assertEqual(reply["model"], EXPECTED_MODEL)
                self.assertEqual(reply["revision"], EXPECTED_DIGEST)
                self.assertEqual(reply["dimension"], EXPECTED_DIMENSION)
                self.assertEqual(len(reply["vectors"]), 2)
                for vector in reply["vectors"]:
                    self.assertEqual(len(vector), 768)
                    self.assertAlmostEqual(vector[0], 0.6, places=12)
                    self.assertAlmostEqual(vector[1], 0.8, places=12)
                    self.assertAlmostEqual(sum(v * v for v in vector), 1.0, places=12)

    def test_entrypoints_never_call_dns_and_isolate_python_env_and_bytecode(self):
        with mock.patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called")):
            result = ollama_embed.embed_texts("queries", ["no dns"], port=self.ollama.port)
        self.assertEqual(result["dimension"], EXPECTED_DIMENSION)

        with tempfile.TemporaryDirectory(prefix="ollama-no-pyc-") as folder:
            copied = Path(folder) / "scripts"
            pycache_prefix = Path(folder) / "pycache"
            pycache_prefix.mkdir()
            shutil.copytree(SCRIPTS_DIR, copied, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for name in ("ollama-embed-documents", "ollama-embed-queries"):
                run = run_entrypoint(
                    copied / name,
                    b'["clean workspace"]',
                    port=self.ollama.port,
                    env_overrides={
                        "PYTHONPYCACHEPREFIX": str(pycache_prefix),
                        "PYTHONIOENCODING": "utf-8-sig",
                    },
                )
                self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace"))
                self.assertFalse(run.stdout.startswith(b"\xef\xbb\xbf"))
                model, vectors = semantic.read_reply(run.stdout, 1)
                self.assertEqual((model.model, model.model_revision, model.dimension),
                                 (EXPECTED_MODEL, EXPECTED_DIGEST, EXPECTED_DIMENSION))
                self.assertEqual(len(vectors), 1)
            caches = (list(copied.rglob("__pycache__"))
                      + list(copied.rglob("*.pyc"))
                      + list(pycache_prefix.rglob("*")))
            self.assertEqual(caches, [])

    def test_batch_sizes_1_4_and_64_succeed(self):
        for size in (1, 4, 64):
            with self.subTest(size=size):
                self.ollama.reset(vector_fn=lambda text: make_vector(float(len(text)), 1.0))
                texts = ["passage {}".format(index) for index in range(size)]
                result = run_entrypoint(
                    DOCUMENTS_BIN,
                    json.dumps(texts).encode("utf-8"),
                    port=self.ollama.port,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
                payload = json.loads(result.stdout.decode("utf-8"))
                self.assertEqual(len(payload["vectors"]), size)
                for vector in payload["vectors"]:
                    self.assertAlmostEqual(sum(v * v for v in vector), 1.0, places=12)


class VectorValidationTests(unittest.TestCase):
    def setUp(self):
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def test_normal_and_extreme_scales_normalize_to_unit_length(self):
        for first, second in ((3, -4), (1e308, 1e308), (5e-324, 5e-324)):
            with self.subTest(first=first, second=second):
                unit = ollama_embed.normalize_vector(make_vector(first, second))
                self.assertEqual(len(unit), 768)
                self.assertTrue(all(math.isfinite(value) for value in unit))
                self.assertAlmostEqual(sum(value * value for value in unit), 1.0, places=12)

    def test_invalid_vectors_and_embed_payloads_are_rejected(self):
        bad_vectors = (
            ("short", [1.0] * 767),
            ("long", [1.0] * 769),
            ("empty", []),
            ("zero", [0.0] * 768),
            ("nan", [float("nan")] + [0.0] * 767),
            ("inf", [float("inf")] + [0.0] * 767),
            ("neg_inf", [float("-inf")] + [0.0] * 767),
            ("bool_true", [True] + [0.0] * 767),
            ("bool_false", [False, 1.0] + [0.0] * 766),
            ("string", ["1.0"] + [0.0] * 767),
            ("overflow_int", [10 ** 400] + [0.0] * 767),
        )
        for label, vector in bad_vectors:
            with self.subTest(label=label):
                with self.assertRaises(ollama_embed.Failure):
                    ollama_embed.normalize_vector(vector)

        valid = make_vector()
        bad_payloads = (
            ("wrong_model", {"model": "other:latest", "embeddings": [valid]}),
            ("too_few", {"model": EXPECTED_MODEL, "embeddings": []}),
            ("too_many", {"model": EXPECTED_MODEL, "embeddings": [valid, valid]}),
            ("not_list", {"model": EXPECTED_MODEL, "embeddings": "bad"}),
        )
        for label, payload in bad_payloads:
            with self.subTest(label=label):
                with self.assertRaises(ollama_embed.Failure):
                    ollama_embed.validate_embed_payload(payload, 1)

    def test_json_nan_and_infinity_from_server_are_rejected(self):
        tail = ",".join(["0"] * 767)
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                raw = ('{{"model":"{}","embeddings":[[{},{}]]}}'.format(
                    EXPECTED_MODEL, token, tail)).encode("utf-8")
                self.ollama.reset(embed_raw=raw)
                with self.assertRaises(ollama_embed.Failure):
                    ollama_embed.embed_texts("queries", ["probe"], port=self.ollama.port)

    def test_overflow_int_from_server_is_rejected(self):
        tail = ",".join(["0"] * 767)
        raw = ('{{"model":"{}","embeddings":[[{},{}]]}}'.format(
            EXPECTED_MODEL, 10 ** 400, tail)).encode("utf-8")
        self.ollama.reset(embed_raw=raw)
        with self.assertRaises(ollama_embed.Failure):
            ollama_embed.embed_texts("queries", ["probe"], port=self.ollama.port)


class TagsSecurityTests(unittest.TestCase):
    def setUp(self):
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def test_tags_allows_unrelated_models_alongside_pinned_model(self):
        self.ollama.reset(tags_payload={
            "models": [
                {"name": "other:latest", "model": "other:latest", "digest": "a" * 64, "size": 100, "remote_host": "https://cloud.invalid"},
                make_tag_entry(),
            ],
        })
        result = ollama_embed.embed_texts("queries", ["coexists"], port=self.ollama.port)
        self.assertEqual(result["model"], EXPECTED_MODEL)
        self.assertEqual(result["revision"], EXPECTED_DIGEST)
        self.assertEqual(len(result["vectors"]), 1)

    def test_tags_metadata_rejections(self):
        cases = (
            ("missing_model", {"models": []}),
            ("only_other_model", {"models": [make_tag_entry(name="other:1b", model="other:1b")]}),
            ("wrong_digest", {"models": [make_tag_entry(digest="0" * 64)]}),
            ("duplicate_entry", {"models": [make_tag_entry(), make_tag_entry()]}),
            ("inconsistent_name_model", {"models": [make_tag_entry(model="other:1b")]}),
            ("inconsistent_model_name", {"models": [make_tag_entry(name="other:1b")]}),
            ("zero_size", {"models": [make_tag_entry(size=0)]}),
            ("negative_size", {"models": [make_tag_entry(size=-10)]}),
            ("bool_size", {"models": [make_tag_entry(size=True)]}),
            ("float_size", {"models": [make_tag_entry(size=123.5)]}),
            ("missing_size", {"models": [{
                "name": EXPECTED_MODEL,
                "model": EXPECTED_MODEL,
                "digest": EXPECTED_DIGEST,
            }]}),
            ("remote_host_nonempty", {"models": [make_tag_entry(remote_host="https://evil.invalid")]}),
            ("remote_host_empty", {"models": [make_tag_entry(remote_host="")]}),
            ("remote_host_null", {"models": [make_tag_entry(remote_host=None)]}),
            ("remote_model_nonempty", {"models": [make_tag_entry(remote_model="cloud:model")]}),
            ("remote_model_empty", {"models": [make_tag_entry(remote_model="")]}),
            ("remote_model_null", {"models": [make_tag_entry(remote_model=None)]}),
            ("non_dict_entry", {"models": ["not-a-dict"]}),
        )
        for label, payload in cases:
            with self.subTest(label=label):
                self.ollama.reset(tags_payload=payload)
                with self.assertRaises(ollama_embed.Failure):
                    ollama_embed.embed_texts("queries", ["hello"], port=self.ollama.port)
                self.assertEqual(self.ollama.request_sequence(), ["GET /api/tags"])

    def test_post_embed_tags_tamper_is_rejected(self):
        tampers = (
            ("digest_changed", {"models": [make_tag_entry(digest="f" * 64)]}),
            ("remote_host_added", {"models": [make_tag_entry(remote_host="https://evil.invalid")]}),
            ("remote_host_empty_added", {"models": [make_tag_entry(remote_host="")]}),
            ("model_removed", {"models": []}),
        )
        for label, post_payload in tampers:
            with self.subTest(label=label):
                self.ollama.reset(post_tags_payload=post_payload)
                result = run_entrypoint(QUERIES_BIN, b'["check tamper"]', port=self.ollama.port)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b"")
                stderr = result.stderr.decode("utf-8")
                self.assertTrue(stderr.startswith("ollama-embed: "))
                self.assertEqual(len(stderr.splitlines()), 1)
                self.assertEqual(
                    self.ollama.request_sequence(),
                    ["GET /api/tags", "POST /api/embed", "GET /api/tags"],
                )

    def test_http_errors_redirects_invalid_json_and_oversized_responses_are_rejected(self):
        self.ollama.reset(tags_redirect="http://127.0.0.1:{}/redirected".format(self.ollama.port))
        with self.assertRaises(ollama_embed.Failure):
            ollama_embed.embed_texts("queries", ["redirect"], port=self.ollama.port)
        self.assertEqual(self.ollama.request_sequence(), ["GET /api/tags"])

        self.ollama.reset(tags_status=500, tags_raw=b"SENTINEL_SECRET_SERVER_BODY")
        res = run_entrypoint(QUERIES_BIN, b'["server error"]', port=self.ollama.port)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, b"")
        self.assertNotIn(b"SENTINEL_SECRET_SERVER_BODY", res.stderr)

        for raw in (b"not json", b"[]", b"\xff\xfe"):
            with self.subTest(raw=raw):
                self.ollama.reset(tags_raw=raw)
                with self.assertRaises(ollama_embed.Failure):
                    ollama_embed.embed_texts("queries", ["bad json"], port=self.ollama.port)

        self.ollama.reset(tags_content_length_override=ollama_embed.MAX_RESPONSE_BYTES + 1)
        with self.assertRaises(ollama_embed.Failure) as ctx:
            ollama_embed.embed_texts("queries", ["huge header"], port=self.ollama.port)
        self.assertEqual(str(ctx.exception), "service response too large")

        big_chunk = b"a" * (1024 * 1024)
        self.ollama.reset(tags_chunked_chunks=[big_chunk] * 17)
        with self.assertRaises(ollama_embed.Failure) as ctx:
            ollama_embed.embed_texts("queries", ["huge stream"], port=self.ollama.port)
        self.assertEqual(str(ctx.exception), "service response too large")


class InputAndCliFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def assert_fail_closed(self, result, sentinel):
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        stderr = result.stderr.decode("utf-8")
        self.assertTrue(stderr.startswith("ollama-embed: "), stderr)
        self.assertEqual(len(stderr.splitlines()), 1, stderr)
        self.assertNotIn(sentinel, stderr)

    def test_malformed_inputs_and_cli_args_fail_closed_without_leaking_input(self):
        sentinel = "SENTINEL_SECRET_9f8e7d"
        bad_inputs = (
            ("empty_input", b""),
            ("invalid_json", ("not json " + sentinel).encode("utf-8")),
            ("non_utf8", b"\xff\xfe" + sentinel.encode("utf-8")),
            ("utf8_bom", b'\xef\xbb\xbf["' + sentinel.encode("utf-8") + b'"]'),
            ("json_object", json.dumps({"text": sentinel}).encode("utf-8")),
            ("empty_array", b"[]"),
            ("too_many_items", json.dumps([sentinel] * 65).encode("utf-8")),
            ("empty_string", json.dumps([sentinel, ""]).encode("utf-8")),
            ("non_string_int", json.dumps([sentinel, 42]).encode("utf-8")),
            ("non_string_null", json.dumps([sentinel, None]).encode("utf-8")),
            ("lone_surrogate", ('["{}\\ud800"]'.format(sentinel)).encode("utf-8")),
            ("trailing_junk", ('["{}"] []'.format(sentinel)).encode("utf-8")),
            ("deeply_nested", b"[" * 2000 + ('"{}"'.format(sentinel)).encode("utf-8") + b"]" * 2000),
            ("oversized_input", b'["' + sentinel.encode("utf-8") + b"x" * ollama_embed.MAX_INPUT_BYTES + b'"]'),
        )
        for label, payload in bad_inputs:
            with self.subTest(label=label):
                self.ollama.reset()
                result = run_entrypoint(DOCUMENTS_BIN, payload, port=self.ollama.port)
                self.assert_fail_closed(result, sentinel)
                self.assertEqual(self.ollama.request_sequence(), [])

        self.ollama.reset()
        arg_result = run_entrypoint(
            DOCUMENTS_BIN,
            b'["ok"]',
            port=self.ollama.port,
            extra_args=(sentinel,),
        )
        self.assert_fail_closed(arg_result, sentinel)
        self.assertEqual(self.ollama.request_sequence(), [])

    def test_invalid_port_env_overrides_fail_closed(self):
        bad_ports = (
            "",
            "0",
            "65536",
            "011434",
            "127.0.0.1:11434",
            "http://evil.com",
            " 11434",
        )
        for bad_port in bad_ports:
            with self.subTest(port=bad_port):
                self.ollama.reset()
                result = run_entrypoint(
                    QUERIES_BIN,
                    b'["hello"]',
                    env_overrides={ollama_embed.PORT_ENV: bad_port},
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b"")
                stderr = result.stderr.decode("utf-8")
                self.assertEqual(stderr, "ollama-embed: invalid port override\n")
                self.assertEqual(self.ollama.request_sequence(), [])


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def test_stalled_embed_exceeds_short_deadline(self):
        self.ollama.reset(embed_delay=2.0)
        started = time.monotonic()
        with self.assertRaises(ollama_embed.Failure) as ctx:
            ollama_embed.embed_texts("queries", ["slow"], port=self.ollama.port, deadline_seconds=0.1)
        elapsed = time.monotonic() - started
        self.assertEqual(str(ctx.exception), "deadline exceeded")
        self.assertLess(elapsed, 1.0)

    def test_slow_drip_chunked_response_exceeds_whole_run_deadline(self):
        chunks = [b" " for _ in range(40)]
        self.ollama.reset(embed_chunked_chunks=chunks, embed_chunk_delay=0.05)
        started = time.monotonic()
        with self.assertRaises(ollama_embed.Failure) as ctx:
            ollama_embed.embed_texts("queries", ["drip"], port=self.ollama.port, deadline_seconds=0.15)
        elapsed = time.monotonic() - started
        self.assertEqual(str(ctx.exception), "deadline exceeded")
        self.assertLess(elapsed, 1.0)

    def test_query_subprocess_with_open_stdin_hits_whole_run_deadline(self):
        env = {**os.environ, ollama_embed.PORT_ENV: str(self.ollama.port)}
        started = time.monotonic()
        proc = subprocess.Popen(
            [str(QUERIES_BIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            proc.stdin.write(b'["incomplete')
            proc.stdin.flush()
            proc.wait(timeout=6.0)
            elapsed = time.monotonic() - started
            stdout = proc.stdout.read()
            stderr = proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(stdout, b"")
        self.assertEqual(stderr, b"ollama-embed: deadline exceeded\n")
        self.assertLess(elapsed, 3.5)

    def test_query_subprocess_with_stalled_server_hits_whole_run_deadline(self):
        self.ollama.reset(embed_delay=10.0)
        started = time.monotonic()
        result = run_entrypoint(QUERIES_BIN, b'["stalled"]', port=self.ollama.port)
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"ollama-embed: deadline exceeded\n")
        self.assertLess(elapsed, 3.5)

    def test_query_subprocess_with_paused_stdout_reader_hits_whole_run_deadline(self):
        self.ollama.reset(vector_fn=lambda text: make_vector(float(len(text)), 1.0))
        env = {**os.environ, ollama_embed.PORT_ENV: str(self.ollama.port)}
        payload = json.dumps(["query {}".format(index) for index in range(64)]).encode("utf-8")
        started = time.monotonic()
        proc = subprocess.Popen(
            [str(QUERIES_BIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
            proc.wait(timeout=6.0)
            elapsed = time.monotonic() - started
            stderr = proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(stderr, b"ollama-embed: deadline exceeded\n")
        self.assertLess(elapsed, 3.5)


class SynthesizeEndToEndTests(LinkFixture):
    def setUp(self):
        super().setUp()
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def note(self, name, *sections):
        text = "\n\n".join("# Part {}\n\n{}".format(number, section) for number, section in enumerate(sections, 1))
        added = self.add(self.write(name + ".md", text + "\n"), "--locator", name + ".md")
        return added["source_id"], [part["id"] for part in self.open(added["source_revision_id"])["segments"]]

    def test_multi_batch_embed_and_semantic_search_round_trip(self):
        _, (beds,) = self.note("beds", "Irrigate raised beds at dawn.")
        _, (cover,) = self.note("cover", "Use fleece on freezing nights.")
        _, (labels,) = self.note("labels", "Plants need labels.")
        self.note("bulk", *["Garden log entry number {}.".format(index) for index in range(68)])

        env = self.environment(**{ollama_embed.PORT_ENV: str(self.ollama.port)})
        built = self.synth("embed", "--library", "Studio", "--program", DOCUMENTS_BIN, env=env)
        self.assertEqual(built["embedded"], 71)
        self.assertEqual(built["model"], EXPECTED_MODEL)
        self.assertEqual(built["model_revision"], EXPECTED_DIGEST)
        self.assertEqual(built["dimension"], EXPECTED_DIMENSION)

        embed_calls = [req for req in self.ollama.requests if req["path"] == "/api/embed"]
        self.assertGreaterEqual(len(embed_calls), 3)
        for call in embed_calls:
            self.assertEqual(call["body"]["truncate"], True)
            self.assertEqual(call["body"]["options"], {"num_ctx": 2048})
            for text in call["body"]["input"]:
                self.assertTrue(text.startswith("title: none | text: "), text)

        self.ollama.reset()
        found = self.synth(
            "search",
            "--library",
            "Studio",
            "--semantic",
            QUERIES_BIN,
            "--limit",
            "2",
            "thirsty plants",
            env=env,
        )
        self.assertEqual([(hit["id"], hit["label"]) for hit in found["hits"]], [
            (labels, "ranked"),
            (beds, "semantic"),
        ])
        self.assertEqual(found["vectors"], {
            "status": "used",
            "model": EXPECTED_MODEL,
            "model_revision": EXPECTED_DIGEST,
            "dimension": EXPECTED_DIMENSION,
            "passages": 71,
            "current": 71,
            "added": 1,
        })
        self.assertNotEqual(beds, cover)
        self.assertEqual(
            self.ollama.request_sequence(),
            ["GET /api/tags", "POST /api/embed", "GET /api/tags"],
        )
        query_inputs = self.ollama.requests[1]["body"]["input"]
        self.assertEqual(query_inputs, ["task: search result | query: thirsty plants"])


class InstalledAdapterTests(InstallerFixture):
    def setUp(self):
        super().setUp()
        self.ollama = MockOllamaServer()
        self.addCleanup(self.ollama.close)

    def test_installer_syncs_executables_across_agents_and_uninstalls_cleanly(self):
        skill = self.repo / "skills/synthesize"
        shutil.copytree(
            SOURCE / "skills/synthesize",
            skill,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        for agent in ("claude", "codex", "antigravity"):
            with self.subTest(agent=agent):
                self.run_installer("--target", agent)
                installed_skill = self.home / AGENT_SKILLS[agent] / "synthesize"
                installed_scripts = installed_skill / "scripts"
                for name, expected_prefix in (
                    ("ollama-embed-documents", "title: none | text: "),
                    ("ollama-embed-queries", "task: search result | query: "),
                ):
                    source_mode = stat.S_IMODE((skill / "scripts" / name).stat().st_mode)
                    executable = installed_scripts / name
                    self.assertTrue(executable.is_file(), executable)
                    self.assertFalse(executable.is_symlink(), executable)
                    self.assertTrue(source_mode & stat.S_IXUSR, oct(source_mode))
                    self.assertEqual(stat.S_IMODE(executable.stat().st_mode), source_mode, executable)

                    self.ollama.reset()
                    result = run_entrypoint(executable, b'["installed check"]', port=self.ollama.port)
                    self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
                    payload = json.loads(result.stdout.decode("utf-8"))
                    self.assertEqual(payload["model"], EXPECTED_MODEL)
                    self.assertEqual(payload["revision"], EXPECTED_DIGEST)
                    self.assertEqual(payload["dimension"], EXPECTED_DIMENSION)
                    self.assertEqual(
                        self.ollama.requests[1]["body"]["input"],
                        [expected_prefix + "installed check"],
                    )

                caches = list(installed_skill.rglob("__pycache__")) + list(installed_skill.rglob("*.pyc"))
                self.assertEqual(caches, [])

                self.run_installer("--target", agent, command="uninstall")
                self.assertFalse(installed_skill.exists(), installed_skill)


if __name__ == "__main__":
    unittest.main()
