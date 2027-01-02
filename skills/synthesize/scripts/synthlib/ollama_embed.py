"""Security-hardened local Ollama embedding adapter for Synthesize."""

from dataclasses import dataclass
import http.client
import io
import json
import math
import os
import signal
import socket
import sys
import threading
import time

HOST = "127.0.0.1"
DEFAULT_PORT = 11434
PORT_ENV = "SYNTHESIZE_OLLAMA_PORT"
MODEL = "embeddinggemma-2:270m"
DIGEST = "3963be2b16735897054a438b91f1bc64bf454df624967280be2a2d41874131aa"
DIMENSION = 768
NUM_CTX = 2048
MAX_TEXTS = 64
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
READ_CHUNK_BYTES = 65536


@dataclass(frozen=True)
class Role:
    name: str
    prefix: str
    deadline_seconds: float


ROLES = {
    "documents": Role("documents", "title: none | text: ", 115.0),
    "queries": Role("queries", "task: search result | query: ", 2.7),
}


class Failure(Exception):
    """Expected fail-closed adapter error with a fixed, untrusted-data-free message."""


class _LoopbackHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, timeout):
        if host != HOST:
            raise Failure("invalid service host")
        super().__init__(HOST, port, timeout=timeout)
        self.loopback_sock = None

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect((HOST, self.port))
        except BaseException:
            sock.close()
            raise
        self.sock = sock
        self.loopback_sock = sock


def _reject_json_constant(token):
    raise ValueError("disallowed JSON constant")


def parse_port(environ=None):
    env = os.environ if environ is None else environ
    if PORT_ENV not in env:
        return DEFAULT_PORT
    raw = env[PORT_ENV]
    if not isinstance(raw, str) or not (1 <= len(raw) <= 5) or not (raw.isascii() and raw.isdigit()):
        raise Failure("invalid port override")
    port = int(raw)
    if str(port) != raw or not (1 <= port <= 65535):
        raise Failure("invalid port override")
    return port


def _validate_texts(texts):
    if not isinstance(texts, list) or not (1 <= len(texts) <= MAX_TEXTS):
        raise Failure("invalid input texts")
    for item in texts:
        if not isinstance(item, str) or not item:
            raise Failure("invalid input texts")
    try:
        "".join(texts).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise Failure("invalid input texts") from exc
    return texts


def parse_texts(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise Failure("invalid input")
    if len(raw) > MAX_INPUT_BYTES:
        raise Failure("input too large")
    try:
        decoded = bytes(raw).decode("utf-8")
        payload = json.loads(decoded, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise Failure("invalid input") from exc
    return _validate_texts(payload)


def validate_tags_payload(payload):
    if not isinstance(payload, dict):
        raise Failure("invalid model metadata")
    models = payload.get("models")
    if not isinstance(models, list) or not all(isinstance(entry, dict) for entry in models):
        raise Failure("invalid model metadata")
    matches = [
        entry for entry in models
        if entry.get("name") == MODEL or entry.get("model") == MODEL
    ]
    if len(matches) != 1:
        raise Failure("required model unavailable")
    entry = matches[0]
    if "name" in entry and entry["name"] != MODEL:
        raise Failure("invalid model metadata")
    if "model" in entry and entry["model"] != MODEL:
        raise Failure("invalid model metadata")
    if entry.get("digest") != DIGEST:
        raise Failure("model digest mismatch")
    size = entry.get("size")
    if type(size) is not int or size <= 0:
        raise Failure("invalid model metadata")
    if "remote_host" in entry or "remote_model" in entry:
        raise Failure("remote model not allowed")
    return entry


def normalize_vector(vector):
    if not isinstance(vector, list) or len(vector) != DIMENSION:
        raise Failure("invalid embedding vector")
    values = []
    for element in vector:
        if type(element) not in (int, float):
            raise Failure("invalid embedding vector")
        try:
            number = float(element)
        except OverflowError as exc:
            raise Failure("invalid embedding vector") from exc
        if not math.isfinite(number):
            raise Failure("invalid embedding vector")
        values.append(number)
    largest = max(abs(v) for v in values)
    if not largest:
        raise Failure("invalid embedding vector")
    scaled = [v / largest for v in values]
    length = math.sqrt(sum(v * v for v in scaled))
    return [v / length for v in scaled]


def validate_embed_payload(payload, expected_count):
    if not isinstance(payload, dict):
        raise Failure("invalid embed response")
    if payload.get("model") != MODEL:
        raise Failure("unexpected embed model")
    vectors = payload.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != expected_count:
        raise Failure("invalid embed response")
    return [normalize_vector(vector) for vector in vectors]


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Failure("deadline exceeded")
    return remaining


def _read_bounded(response, sock, limit, deadline):
    if response.length is not None and response.length > limit:
        raise Failure("service response too large")
    chunks = []
    total = 0
    while not response.isclosed():
        remaining = _remaining(deadline)
        if sock is not None and sock.fileno() != -1:
            sock.settimeout(remaining)
        chunk = response.read1(min(READ_CHUNK_BYTES, limit + 1 - total))
        if not chunk:
            if response.length:
                raise Failure("service request failed")
            break
        total += len(chunk)
        if total > limit:
            raise Failure("service response too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _request_json(method, path, port, deadline, body=None):
    conn = _LoopbackHTTPConnection(HOST, port, timeout=_remaining(deadline))
    headers = {"Connection": "close"}
    payload_bytes = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload_bytes = json.dumps(body, allow_nan=False).encode("ascii")
    response = None
    try:
        conn.request(method, path, body=payload_bytes, headers=headers)
        if conn.loopback_sock is not None and conn.loopback_sock.fileno() != -1:
            conn.loopback_sock.settimeout(_remaining(deadline))
        response = conn.getresponse()
        if response.status != 200:
            raise Failure("service returned unexpected status")
        raw = _read_bounded(response, conn.loopback_sock, MAX_RESPONSE_BYTES, deadline)
    except Failure:
        raise
    except (TimeoutError, socket.timeout) as exc:
        raise Failure("deadline exceeded") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Failure("service request failed") from exc
    finally:
        if response is not None:
            response.close()
        conn.close()
    try:
        decoded = raw.decode("utf-8")
        parsed = json.loads(decoded, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise Failure("invalid service response") from exc
    if not isinstance(parsed, dict):
        raise Failure("invalid service response")
    return parsed


def embed_texts(role_name, texts, *, port=DEFAULT_PORT, deadline_seconds=None):
    role = ROLES.get(role_name)
    if role is None:
        raise Failure("unknown role")
    if type(port) is not int or not (1 <= port <= 65535):
        raise Failure("invalid port override")
    validated = _validate_texts(texts)
    seconds = role.deadline_seconds if deadline_seconds is None else deadline_seconds
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
        raise Failure("invalid deadline")
    deadline = time.monotonic() + float(seconds)
    validate_tags_payload(_request_json("GET", "/api/tags", port, deadline))
    embed_payload = _request_json(
        "POST",
        "/api/embed",
        port,
        deadline,
        body={
            "model": MODEL,
            "input": [role.prefix + text for text in validated],
            "truncate": True,
            "options": {"num_ctx": NUM_CTX},
        },
    )
    validate_tags_payload(_request_json("GET", "/api/tags", port, deadline))
    vectors = validate_embed_payload(embed_payload, len(validated))
    return {
        "model": MODEL,
        "revision": DIGEST,
        "dimension": DIMENSION,
        "vectors": vectors,
    }


def _read_stdin_bounded(stream, limit):
    chunks = []
    total = 0
    while True:
        chunk = stream.read(min(READ_CHUNK_BYTES, limit + 1 - total))
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        total += len(chunk)
        if total > limit:
            raise Failure("input too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _write_output(stream, payload):
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        if isinstance(stream, io.TextIOBase) or hasattr(stream, "encoding"):
            stream.write(payload.decode("ascii"))
        else:
            stream.write(payload)
        stream.flush()
        return
    view = memoryview(payload)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def main(role_name, argv=None, stdin=None, stdout=None, stderr=None, environ=None):
    argv = sys.argv if argv is None else argv
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    alarm_armed = False
    previous_handler = None
    previous_timer = None

    def _disarm_alarm():
        nonlocal alarm_armed
        if alarm_armed:
            alarm_armed = False
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            signal.signal(signal.SIGALRM, previous_handler)
            if previous_timer is not None and (previous_timer[0] or previous_timer[1]):
                signal.setitimer(signal.ITIMER_REAL, previous_timer[0], previous_timer[1])

    try:
        role = ROLES.get(role_name)
        if role is None:
            raise Failure("unknown role")
        if len(argv) != 1:
            raise Failure("unexpected arguments")
        port = parse_port(environ)
        started = time.monotonic()
        if (
            threading.current_thread() is threading.main_thread()
            and hasattr(signal, "SIGALRM")
            and hasattr(signal, "setitimer")
        ):
            def _on_alarm(signum, frame):
                raise Failure("deadline exceeded")

            previous_handler = signal.signal(signal.SIGALRM, _on_alarm)
            alarm_armed = True
            previous_timer = signal.setitimer(signal.ITIMER_REAL, role.deadline_seconds)
        raw = _read_stdin_bounded(stdin, MAX_INPUT_BYTES)
        texts = parse_texts(raw)
        remaining = role.deadline_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise Failure("deadline exceeded")
        result = embed_texts(role_name, texts, port=port, deadline_seconds=remaining)
        payload = json.dumps(result, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
        _write_output(stdout, payload)
        return 0
    except Failure as failure:
        _disarm_alarm()
        stderr.write("ollama-embed: {}\n".format(failure))
        stderr.flush()
        return 1
    except Exception:
        _disarm_alarm()
        stderr.write("ollama-embed: internal failure\n")
        stderr.flush()
        return 1
    finally:
        _disarm_alarm()


if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) >= 2 else None
    cli_argv = [sys.argv[0], *sys.argv[2:]] if len(sys.argv) >= 2 else [sys.argv[0]]
    raise SystemExit(main(role, argv=cli_argv))
