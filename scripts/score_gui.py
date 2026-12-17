#!/usr/bin/env python3
"""Local page for a gyroid printability score.

    python scripts/score_gui.py

Opens a page on this machine. The STL is millimeters. The score is a decimal
from -1 to +1. Negative is difficult and positive is easy.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import trimesh

import score

PAGE = Path(__file__).with_name("score_gui.html").read_bytes()
# An STL up to 250 MB. The POST body is that file in base64, plus the job JSON.
MAX_FILE_BYTES = 250_000_000
MAX_BODY = ((MAX_FILE_BYTES + 2) // 3) * 4 + 2_000_000


def _same_origin_write(headers) -> bool:
    site = headers.get("Sec-Fetch-Site")
    if site is not None:
        return site in {"same-origin", "none"}
    origin = headers.get("Origin")
    return origin is not None and origin != "null"


def _number(value, name: str, required: bool = True) -> float | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"{name} is required.")
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number.") from exc
    return number


def _job_from_json(payload: dict) -> score.Job:
    printer = payload.get("printer")
    if printer not in score.PRINTERS:
        raise ValueError("Choose Form 4 or Form 4L.")
    axis = payload.get("axis", "z")
    if axis not in {"x", "y", "z"}:
        raise ValueError("Build axis must be x, y, or z.")
    early_layers = int(_number(payload.get("earlyLayers"), "Early layers", required=False) or 0)
    return score.Job(
        printer=printer,
        layer_mm=_number(payload.get("layerMm"), "Layer height"),
        axis=axis,
        copies=int(_number(payload.get("copies"), "Copy count")),
        gap_mm=_number(payload.get("gapMm"), "Gap"),
        raft=bool(payload.get("raft")),
        ec=_number(payload.get("ec"), "Ec"),
        dp_mm=_number(payload.get("dpMm"), "Dp"),
        curve_c=_number(payload.get("curveC"), "Working-curve temperature"),
        cure_ratio=_number(payload.get("cureRatio"), "Cure-depth ratio"),
        vat_ml=_number(payload.get("vatMl"), "Vat volume"),
        ambient_c=_number(payload.get("ambientC"), "Ambient temperature"),
        resin_c=_number(payload.get("resinC"), "Resin temperature"),
        early_layers=early_layers,
        early_ratio=_number(payload.get("earlyRatio"), "Early cure-depth ratio", required=early_layers > 0),
        viscosity_cp=_number(payload.get("viscosityCp"), "Viscosity", required=False),
        humidity_pct=_number(payload.get("humidityPct"), "Humidity", required=False),
        scale=_number(payload.get("scale"), "Scale factor"),
    )


def _mesh_from_payload(payload: dict) -> trimesh.Trimesh:
    raw = payload.get("stlBase64")
    if not raw:
        raise ValueError("An STL file is required.")
    try:
        data = base64.b64decode(raw, validate=False)
    except Exception as exc:
        raise ValueError("The STL could not be read.") from exc
    if len(data) < 84:
        raise ValueError("The STL is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("STL files can be up to 250 MB.")
    loaded = trimesh.load(io.BytesIO(data), file_type="stl")
    if isinstance(loaded, trimesh.Scene):
        meshes = [piece for piece in loaded.geometry.values() if isinstance(piece, trimesh.Trimesh)]
        if not meshes:
            raise ValueError("The STL has no triangles.")
        loaded = trimesh.util.concatenate(meshes)
    if not isinstance(loaded, trimesh.Trimesh):
        raise ValueError("The STL has no triangles.")
    return loaded


class _MovingStatus:
    """Keep the bar moving between the stages the scorer reports."""

    def __init__(self, emit):
        self._emit = emit
        self._fraction = 0.0
        self._status = "Starting the score"
        self._ceiling = 0.08
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._creep, daemon=True)
        self._thread.start()

    def __call__(self, fraction: float, status: str) -> None:
        with self._lock:
            self._fraction = max(self._fraction, float(fraction))
            self._status = status
            self._ceiling = min(0.97, max(self._ceiling, self._fraction + 0.18))
            current, text = self._fraction, self._status
        self._emit(current, text)

    def _creep(self) -> None:
        while not self._stop.wait(0.4):
            with self._lock:
                if self._fraction >= self._ceiling - 0.004:
                    continue
                self._fraction += (self._ceiling - self._fraction) * 0.12
                current, text = self._fraction, self._status
            self._emit(current, text)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 answers Expect: 100-continue. Chrome sends that header for a
    # large STL and will not upload the file until the 100 arrives. HTTP/1.0
    # never sends it, and the browser reports "failed to fetch".
    protocol_version = "HTTP/1.1"
    server_version = "gyroid-printability"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if urlparse(self.path).path == "/":
            self._bytes(200, "text/html; charset=utf-8", PAGE)
            return
        self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        if not _same_origin_write(self.headers):
            self._json(403, {"error": "This page only accepts requests from itself."})
            return
        if urlparse(self.path).path != "/api/score":
            self._json(404, {"error": "Not found."})
            return
        try:
            payload = self._read_json()
            job = _job_from_json(payload)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        except Exception as exc:
            self._json(400, {"error": f"The score could not be computed. {exc}"})
            return
        self._start_stream()
        try:
            self._progress(0.02, "Reading the STL")
            mesh = _mesh_from_payload(payload)
            bar = _MovingStatus(self._progress)
            try:
                report = score.score_mesh(mesh, job, bar)
            finally:
                bar.close()
            self._progress(1.0, "Scored.")
            self._chunk({"progress": 1.0, "status": "Scored.", "report": score.report_dict(report)})
        except ValueError as exc:
            self._chunk({"error": str(exc)})
        except Exception as exc:
            self._chunk({"error": f"The score could not be computed. {exc}"})
        finally:
            self._end_stream()

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            raise ValueError("The request body is missing.")
        if length > MAX_BODY:
            raise ValueError("STL files can be up to 250 MB.")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("Request body is not JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Request body is not an object.")
        return payload

    def _start_stream(self) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self._stream_lock = threading.Lock()

    def _chunk(self, payload: dict) -> None:
        data = (json.dumps(payload) + "\n").encode()
        frame = f"{len(data):X}\r\n".encode() + data + b"\r\n"
        with self._stream_lock:
            self.wfile.write(frame)
            self.wfile.flush()

    def _progress(self, fraction: float, status: str) -> None:
        self._chunk({"progress": round(float(fraction), 4), "status": status})

    def _end_stream(self) -> None:
        with self._stream_lock:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self._bytes(status, "application/json; charset=utf-8", data)

    def _bytes(self, status: int, content_type: str, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    hosted_port = os.environ.get("PORT")
    parser = argparse.ArgumentParser(description="Open the gyroid printability score.")
    parser.add_argument("--host", default="0.0.0.0" if hosted_port else "127.0.0.1")
    parser.add_argument("--port", type=int, default=int(hosted_port) if hosted_port else 4731)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    server = make_server(args.host, args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Printability score at {url}")
    if not args.no_browser and not hosted_port:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
