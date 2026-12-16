"""Rules for the printability score. Zero is a limit, not a reference STL."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import score  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
