"""Rules for the printability score. Zero is a limit, not a reference STL."""

from __future__ import annotations

import base64
import math
import socket
import sys
import threading
import unittest
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import score  # noqa: E402
import score_gui  # noqa: E402


def job(**overrides) -> score.Job:
    values = dict(
        printer="form4",
        layer_mm=0.05,
        axis="z",
        copies=1,
        gap_mm=5.0,
        raft=False,
        ec=10.0,
        dp_mm=0.08,
        curve_c=25.0,
        cure_ratio=1.0,
        vat_ml=400.0,
        ambient_c=22.0,
        resin_c=25.0,
        early_layers=0,
        early_ratio=None,
        viscosity_cp=None,
        humidity_pct=None,
        scale=1.0,
    )
    values.update(overrides)
    return score.Job(**values)


def box(size=(10, 8, 2)) -> trimesh.Trimesh:
    return trimesh.creation.box(extents=size)


class ScaleTests(unittest.TestCase):
    def test_zero_is_the_limit_not_a_model(self):
        self.assertEqual(score.ease(0.20, 0.20), 0.0)
        self.assertAlmostEqual(score.ease(0.30, 0.20), 0.5)
        self.assertEqual(score.ease(0.40, 0.20), 1.0)
        self.assertAlmostEqual(score.ease(0.10, 0.20), -0.5)

    def test_cure_depth_matches_the_working_curve(self):
        depth = score.cure_depth_mm(0.1, math.e * 5, 5)
        self.assertAlmostEqual(depth, 0.1)

    def test_exposure_is_calculated_from_the_ratio(self):
        report = score.score_mesh(box(), job(cure_ratio=2, layer_mm=0.05, ec=10, dp_mm=0.08))
        expected = 10 * math.exp(2 * 0.05 / 0.08)
        self.assertAlmostEqual(report.measures["cureDepthMm"], 0.1)
        self.assertAlmostEqual(report.measures["exposure"], round(expected, 4), places=3)
        self.assertEqual(report.print_score, 1.0)

    def test_ratio_one_scores_zero_on_a_thick_part(self):
        report = score.score_mesh(box(), job(cure_ratio=1))
        self.assertEqual(report.print_score, 0.0)
        self.assertAlmostEqual(report.removal_score, 0.0, places=1)

    def test_wall_is_scored_against_the_layer_height(self):
        report = score.score_mesh(box((10, 8, 2)), job(layer_mm=4.0, cure_ratio=1))
        self.assertLess(report.print_score, 0.0)
        self.assertIn("layer", report.print_reason.lower())

    def test_cure_depth_is_withheld_when_temperatures_differ(self):
        report = score.score_mesh(
            box(),
            job(curve_c=22.0, resin_c=35.0, early_layers=2, early_ratio=2),
        )
        self.assertIsNone(report.measures["cureDepthMm"])
        self.assertIsNone(report.measures["exposure"])
        self.assertIsNone(report.measures["earlyExposure"])
        self.assertTrue(any("left out" in note.lower() for note in report.notes))
        self.assertGreater(report.print_score, -1.0)

    def test_early_undercure_pulls_the_print_score_down(self):
        report = score.score_mesh(box(), job(cure_ratio=2, early_layers=3, early_ratio=0.5))
        self.assertEqual(report.print_score, -0.5)
        self.assertIn("first 3", report.print_reason.lower())

    def test_hot_early_layers_do_not_lift_a_weak_body(self):
        report = score.score_mesh(box(), job(cure_ratio=0.5, early_layers=3, early_ratio=3))
        self.assertEqual(report.print_score, -0.5)
        self.assertIn("Cure depth", report.print_reason)

    def test_hot_early_layers_make_removal_harder(self):
        even = score.score_mesh(box(), job(cure_ratio=1, early_layers=0))
        hot = score.score_mesh(box(), job(cure_ratio=1, early_layers=2, early_ratio=2))
        self.assertAlmostEqual(even.removal_score, 0.0, places=1)
        self.assertLess(hot.removal_score, 0.0)
        self.assertIn("broader", hot.removal_reason.lower())

    def test_early_layers_need_a_ratio(self):
        with self.assertRaises(ValueError):
            score.score_mesh(box(), job(early_layers=2, early_ratio=None))

    def test_form4_vat_over_500_pins_at_minus_one(self):
        report = score.score_mesh(box(), job(vat_ml=600))
        self.assertEqual(report.print_score, -1.0)
        self.assertIn("500", report.print_reason)

    def test_form4l_vat_above_a_litre_does_not_pin_the_score(self):
        report = score.score_mesh(box(), job(printer="form4l", vat_ml=1600))
        self.assertGreater(report.print_score, -1.0)
        self.assertTrue(any("Form 4L" in note for note in report.notes))

    def test_too_many_copies_pin_the_score(self):
        report = score.score_mesh(box((100, 80, 2)), job(copies=4, gap_mm=5))
        self.assertEqual(report.print_score, -1.0)
        self.assertIn("do not fit", report.print_reason)

    def test_one_copy_can_fit_when_four_do_not(self):
        fits, how_many = score.pack_copies(1, 100, 80, 2, 5, (200, 125, 210))
        self.assertTrue(fits)
        fits_many, _ = score.pack_copies(4, 100, 80, 2, 5, (200, 125, 210))
        self.assertFalse(fits_many)
        self.assertGreaterEqual(how_many, 1)

    def test_viscosity_does_not_change_the_wall_or_the_score(self):
        plain = score.score_mesh(box(), job(viscosity_cp=None))
        thick = score.score_mesh(box(), job(viscosity_cp=8000))
        self.assertEqual(plain.measures["p5WallMm"], thick.measures["p5WallMm"])
        self.assertEqual(plain.print_score, thick.print_score)

    def test_viscosity_weight_grows_with_centipoise(self):
        mild = score.viscosity_scale(100, 1.0, 0.0, 1.0)
        heavy = score.viscosity_scale(10000, 1.0, 0.0, 1.0)
        self.assertGreater(heavy, mild)
        self.assertLess(heavy, 2.0)

    def test_viscosity_below_25_is_not_rewritten(self):
        report = score.score_mesh(box(), job(resin_c=18.0, viscosity_cp=5000))
        self.assertTrue(any("not rewritten" in note for note in report.notes))

    def test_humidity_does_not_move_the_score(self):
        dry = score.score_mesh(box(), job(humidity_pct=None))
        wet = score.score_mesh(box(), job(humidity_pct=80))
        self.assertEqual(dry.print_score, wet.print_score)

    def test_job_larger_than_the_vat_pins(self):
        report = score.score_mesh(box((80, 80, 40)), job(vat_ml=10))
        self.assertEqual(report.print_score, -1.0)
        self.assertIn("mL", report.print_reason)
        self.assertNotIn("cartridge", report.print_reason.lower())

    def test_raft_resin_counts_against_the_vat(self):
        plain = score.score_mesh(box(), job())
        rafted = score.score_mesh(box(), job(raft=True))
        self.assertGreater(rafted.measures["solidMl"], plain.measures["solidMl"])
        mid = (plain.measures["solidMl"] + rafted.measures["solidMl"]) / 2
        over = score.score_mesh(box(), job(raft=True, vat_ml=mid))
        self.assertEqual(over.print_score, -1.0)
        under = score.score_mesh(box(), job(raft=False, vat_ml=mid))
        self.assertGreater(under.print_score, -1.0)

    def test_open_mesh_pins_at_minus_one(self):
        mesh = box()
        mesh.faces = mesh.faces[:-1]
        report = score.score_mesh(mesh, job())
        self.assertEqual(report.print_score, -1.0)
        self.assertIn("watertight", report.print_reason.lower())

    def test_island_pins_the_layer(self):
        lower = trimesh.creation.box(extents=(4, 4, 1))
        upper = trimesh.creation.box(extents=(4, 4, 1))
        upper.apply_translation([0, 0, 3])
        mesh = trimesh.util.concatenate([lower, upper])
        report = score.score_mesh(mesh, job(layer_mm=0.25))
        self.assertEqual(report.print_score, -1.0)
        self.assertTrue(any(layer["islands"] for layer in report.layers))

    def test_removal_is_blank_without_a_touch(self):
        report = score.score_mesh(trimesh.Trimesh(), job())
        self.assertIsNone(report.removal_score)

    def test_one_copy_on_a_raft_is_easy_to_remove(self):
        report = score.score_mesh(box(), job(raft=True, copies=1))
        self.assertEqual(report.removal_score, 1.0)
        self.assertIn("raft", report.removal_reason.lower())

    def test_copies_on_a_raft_score_the_scraper_gap(self):
        tight = score.score_mesh(box(), job(raft=True, copies=2, gap_mm=5))
        wide = score.score_mesh(box(), job(raft=True, copies=2, gap_mm=20))
        self.assertEqual(tight.removal_score, -0.5)
        self.assertEqual(wide.removal_score, 1.0)

    def test_layer_curve_uses_the_same_scale(self):
        lower = trimesh.creation.box(extents=(4, 4, 1))
        upper = trimesh.creation.box(extents=(4, 4, 1))
        upper.apply_translation([0, 0, 3])
        mesh = trimesh.util.concatenate([lower, upper])
        report = score.score_mesh(mesh, job(layer_mm=0.25))
        self.assertGreater(len(report.layers), 1)
        for layer in report.layers:
            if layer["score"] is not None:
                self.assertGreaterEqual(layer["score"], -1.0)
                self.assertLessEqual(layer["score"], 1.0)

    def test_a_convex_part_lists_a_wall_and_no_throat(self):
        report = score.score_mesh(box(), job())
        self.assertIsNotNone(report.measures["p5WallMm"])
        self.assertIsNone(report.measures["throatMm"])
        self.assertGreater(report.measures["peakPlateAreaMm2"], 0)

    def test_ambient_outside_the_range_does_not_zero_the_score(self):
        report = score.score_mesh(box(), job(ambient_c=30))
        self.assertGreater(report.print_score, -1.0)
        self.assertTrue(any("18" in note for note in report.notes))

    def test_progress_updates_do_not_change_the_score(self):
        seen = []
        plain = score.score_mesh(box(), job())
        reported = score.score_mesh(box(), job(), progress=lambda fraction, status: seen.append((fraction, status)))
        self.assertEqual(plain.print_score, reported.print_score)
        self.assertEqual(plain.removal_score, reported.removal_score)
        self.assertGreater(len(seen), 2)
        self.assertLess(seen[0][0], seen[-1][0])

    def test_scale_two_doubles_the_wall_and_octuples_the_volume(self):
        plain = score.score_mesh(box((10, 8, 2)), job(scale=1))
        doubled = score.score_mesh(box((10, 8, 2)), job(scale=2))
        self.assertAlmostEqual(doubled.measures["p5WallMm"], plain.measures["p5WallMm"] * 2, places=3)
        self.assertAlmostEqual(doubled.measures["solidMl"], plain.measures["solidMl"] * 8, places=4)
        with self.assertRaises(ValueError):
            score.score_mesh(box(), job(scale=0))
        with self.assertRaises(ValueError):
            score.score_mesh(box(), job(scale=-2))

    def test_wall_rays_match_a_direct_triangle_test(self):
        mesh = trimesh.creation.icosphere(subdivisions=2, radius=4.0)
        origins = mesh.triangles_center[:12]
        directions = -mesh.face_normals[:12]
        direct = _direct_ray_distances(origins, directions, mesh.vertices[mesh.faces])
        fast = score._ray_distances(origins, directions, mesh.vertices[mesh.faces])
        np.testing.assert_allclose(fast, direct, rtol=1e-6, atol=1e-6)


def _direct_ray_distances(origins, directions, tris):
    """Every triangle, same hit rule the scorer used before the bounding tree."""
    distances = np.full(len(origins), np.inf)
    edge1 = tris[:, 1] - tris[:, 0]
    edge2 = tris[:, 2] - tris[:, 0]
    for index, (origin, direction) in enumerate(zip(origins, directions)):
        cross = np.cross(direction, edge2)
        area = np.einsum("ij,ij->i", cross, edge1)
        valid = np.abs(area) > 1e-8
        scale = np.zeros_like(area)
        scale[valid] = 1.0 / area[valid]
        offset = origin - tris[:, 0]
        bary_u = scale * np.einsum("ij,ij->i", offset, cross)
        moment = np.cross(offset, edge1)
        bary_v = scale * np.einsum("j,ij->i", direction, moment)
        distance = scale * np.einsum("ij,ij->i", edge2, moment)
        hit = valid & (bary_u >= 0) & (bary_v >= 0) & (bary_u + bary_v <= 1) & (distance > 1e-6)
        if np.any(hit):
            distances[index] = distance[hit].min()
    return distances


class UploadTests(unittest.TestCase):
    def test_stl_files_can_be_up_to_250_mb(self):
        self.assertEqual(score_gui.MAX_FILE_BYTES, 250_000_000)
        encoded_limit = ((score_gui.MAX_FILE_BYTES + 2) // 3) * 4
        self.assertGreater(score_gui.MAX_BODY, encoded_limit)
        original = score_gui.MAX_FILE_BYTES
        score_gui.MAX_FILE_BYTES = 80
        try:
            payload = {"stlBase64": base64.b64encode(b"x" * 120).decode()}
            with self.assertRaises(ValueError) as caught:
                score_gui._mesh_from_payload(payload)
            self.assertIn("250 MB", str(caught.exception))
        finally:
            score_gui.MAX_FILE_BYTES = original

    def test_large_upload_gets_100_continue_and_a_score(self):
        server = score_gui.make_server("127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            mesh = box((10, 8, 2))
            raw = mesh.export(file_type="stl")
            body = json_body(raw)
            header = (
                "POST /api/score HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                "Content-Type: application/json\r\n"
                f"Origin: http://127.0.0.1:{port}\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Expect: 100-continue\r\n"
                "Connection: close\r\n"
                "\r\n"
            )
            connection = socket.create_connection(("127.0.0.1", port), timeout=30)
            connection.sendall(header.encode())
            connection.settimeout(5)
            continued = connection.recv(64)
            self.assertTrue(continued.startswith(b"HTTP/1.1 100"), continued)
            connection.sendall(body)
            chunks = [continued]
            connection.settimeout(30)
            while True:
                piece = connection.recv(65536)
                if not piece:
                    break
                chunks.append(piece)
            text = b"".join(chunks).decode()
            connection.close()
            self.assertIn("printScore", text)
            self.assertIn("Scored.", text)
        finally:
            server.shutdown()
            server.server_close()


def json_body(stl_bytes: bytes) -> bytes:
    import json

    payload = {
        "stlBase64": base64.b64encode(stl_bytes).decode(),
        "printer": "form4",
        "layerMm": 0.05,
        "axis": "z",
        "copies": 1,
        "gapMm": 5,
        "raft": False,
        "earlyLayers": 0,
        "earlyRatio": None,
        "ec": 10,
        "dpMm": 0.08,
        "curveC": 25,
        "cureRatio": 1,
        "vatMl": 400,
        "ambientC": 22,
        "resinC": 25,
        "viscosityCp": None,
        "humidityPct": None,
        "scale": 1,
    }
    return json.dumps(payload).encode()


if __name__ == "__main__":
    unittest.main()
