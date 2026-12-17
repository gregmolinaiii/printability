"""Print and removal scores for a gyroid STL on a Form 4 or Form 4L.

The print score and the removal score are each one decimal from -1 to +1.
Negative is difficult, positive is easy, and zero is a limit: the layer
height for the wall, or a cure depth equal to that layer. No STL is the
zero. The part score is the worst term, not the average.

Exposure is calculated from Ec, Dp, and a cure-depth ratio. Early layers
can use a second ratio. A room-temperature working curve and a viscosity
measured at 25 °C are not shifted to another temperature. Cure depth is
used only when the resin temperature matches the curve temperature.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from scipy import ndimage as ndi
from skimage.feature import peak_local_max

SCRAPER_MM = 10.0
TEMP_MATCH_C = 0.5
VISCOSITY_AT_C = 25.0
HEATER_MIN_C = 25.0
HEATER_MAX_C = 45.0
AMBIENT_MIN_C = 18.0
AMBIENT_MAX_C = 28.0
FORM4L_FAR_ABOVE_ML = 1500.0
MAX_LAYERS = 400
MAX_THICKNESS_SAMPLES = 2500
MAX_VOXELS = 1_200_000
HORIZONTAL_COS = 0.85


@dataclass(frozen=True)
class Printer:
    key: str
    label: str
    build_mm: tuple[float, float, float]
    pixel_mm: float
    vat_max_ml: float | None
    vat_reference_ml: float


PRINTERS = {
    "form4": Printer("form4", "Form 4", (200.0, 125.0, 210.0), 0.050, 500.0, 300.0),
    "form4l": Printer("form4l", "Form 4L", (353.0, 196.0, 350.0), 0.050, None, 1000.0),
}


@dataclass
class Job:
    printer: str
    layer_mm: float
    axis: str
    copies: int
    gap_mm: float
    raft: bool
    ec: float
    dp_mm: float
    curve_c: float
    cure_ratio: float
    vat_ml: float
    ambient_c: float
    resin_c: float
    early_layers: int = 0
    early_ratio: float | None = None
    viscosity_cp: float | None = None
    humidity_pct: float | None = None
    scale: float = 1.0


@dataclass
class Term:
    name: str
    score: float
    detail: str
    layer_z: float | None = None
    pins: bool = False


@dataclass
class ScoreReport:
    print_score: float
    removal_score: float | None
    print_reason: str
    removal_reason: str | None
    notes: list[str] = field(default_factory=list)
    layers: list[dict] = field(default_factory=list)
    worst_layer_z: float | None = None
    measures: dict = field(default_factory=dict)


def clamp_unit(value: float) -> float:
    return float(min(1.0, max(-1.0, value)))


def ease(value: float, limit: float) -> float:
    """Positive when value is above a larger-is-easier limit. +1 at twice the limit."""
    if limit <= 0:
        raise ValueError("Limit must be positive.")
    return clamp_unit((value - limit) / limit)


def burden(value: float, limit: float) -> float:
    """Positive when value is below a larger-is-harder limit. +1 when value is 0."""
    if limit <= 0:
        raise ValueError("Limit must be positive.")
    return clamp_unit((limit - value) / limit)


def show(value: float) -> float:
    return round(float(value), 2)


def temperatures_match(resin_c: float, curve_c: float) -> bool:
    return abs(resin_c - curve_c) <= TEMP_MATCH_C


def at_viscosity_temperature(resin_c: float) -> bool:
    return abs(resin_c - VISCOSITY_AT_C) <= TEMP_MATCH_C


def cure_depth_mm(dp_mm: float, exposure: float, ec: float) -> float | None:
    if dp_mm <= 0 or exposure <= 0 or ec <= 0:
        raise ValueError("Dp, exposure, and Ec must be positive.")
    if exposure <= ec:
        return 0.0
    return float(dp_mm * math.log(exposure / ec))


def exposure_for_ratio(ec: float, dp_mm: float, layer_mm: float, ratio: float) -> float:
    """Dose whose cure depth is `ratio` times the layer height."""
    if ec <= 0 or dp_mm <= 0 or layer_mm <= 0 or ratio <= 0:
        raise ValueError("Ec, Dp, layer height, and the cure-depth ratio must be positive.")
    return float(ec * math.exp(ratio * layer_mm / dp_mm))


def cure_depth_for_ratio(layer_mm: float, ratio: float) -> float:
    if layer_mm <= 0 or ratio <= 0:
        raise ValueError("Layer height and the cure-depth ratio must be positive.")
    return float(ratio * layer_mm)


def viscosity_scale(
    viscosity_cp: float | None,
    throat_mm: float | None,
    coverage: float,
    fill_ratio: float | None,
) -> float:
    """Grow above 1 as cP/throat, tank coverage, and a low vat get worse.

    The weight reaches 1 near 10,000 cP per millimetre of throat. It is a bound,
    not a measured viscosity law. Throat and plate area are listed and have no
    typed limit, so this bound does not move the score.
    """
    weight = 0.0
    if viscosity_cp is not None and viscosity_cp > 0 and throat_mm is not None and throat_mm > 0:
        weight = min(1.0, math.log10(1.0 + viscosity_cp / throat_mm) / 4.0)
    low = 0.0
    if fill_ratio is not None:
        low = min(1.0, max(0.0, 1.0 - fill_ratio))
    coverage = min(1.0, max(0.0, coverage))
    return 1.0 + (weight + low) * (0.5 + coverage)


def apply_scale(score: float, scale: float) -> float:
    if scale <= 1.0:
        return clamp_unit(score)
    if score >= 0:
        return clamp_unit(score / scale)
    return clamp_unit(score * scale)


def _worst(terms: list[Term]) -> Term | None:
    chosen: Term | None = None
    for term in terms:
        if chosen is None:
            chosen = term
            continue
        if term.score < chosen.score - 1e-9:
            chosen = term
        elif abs(term.score - chosen.score) <= 1e-9 and term.pins and not chosen.pins:
            chosen = term
    return chosen


def _rotation_to_z(axis: str) -> np.ndarray:
    if axis == "z":
        return np.eye(4)
    if axis == "x":
        return trimesh.transformations.rotation_matrix(math.pi / 2.0, [0, 1, 0])
    if axis == "y":
        return trimesh.transformations.rotation_matrix(-math.pi / 2.0, [1, 0, 0])
    raise ValueError("Build axis must be x, y, or z.")


def orient_mesh(mesh: trimesh.Trimesh, axis: str, lift_mm: float) -> trimesh.Trimesh:
    placed = mesh.copy()
    placed.apply_transform(_rotation_to_z(axis))
    placed.apply_translation(-placed.bounds[0])
    if lift_mm > 0:
        placed.apply_translation([0.0, 0.0, lift_mm])
    return placed


def pack_copies(
    count: int,
    size_x: float,
    size_y: float,
    size_z: float,
    gap_mm: float,
    build: tuple[float, float, float],
) -> tuple[bool, int]:
    """Return whether `count` fits, and the most copies that fit at this gap."""
    bx, by, bz = build
    if size_z > bz + 1e-6 or size_x > bx + 1e-6 or size_y > by + 1e-6:
        return False, 0
    def fits(nx: int, ny: int) -> bool:
        span_x = nx * size_x + max(0, nx - 1) * gap_mm
        span_y = ny * size_y + max(0, ny - 1) * gap_mm
        return span_x <= bx + 1e-6 and span_y <= by + 1e-6

    if not fits(1, 1):
        return False, 0
    nx_cap = 1
    while fits(nx_cap, 1) and nx_cap < 400:
        nx_cap += 1
    ny_cap = 1
    while fits(1, ny_cap) and ny_cap < 400:
        ny_cap += 1
    best = 0
    for nx in range(1, nx_cap + 1):
        for ny in range(1, ny_cap + 1):
            if fits(nx, ny):
                best = max(best, nx * ny)
    requested = False
    for nx in range(1, count + 1):
        ny = math.ceil(count / nx)
        if fits(nx, ny):
            requested = True
            break
    return requested, best


class _TriangleBVH:
    """Bounding-volume tree over triangles.

    The hit test is the same Möller–Trumbore rule as a direct test of every
    triangle: barycentric u, v inside the triangle and distance t > 1e-6.
    The tree only skips triangles a ray cannot reach.
    """

    _LEAF = 24

    def __init__(self, tris: np.ndarray):
        self.tris = np.ascontiguousarray(tris, dtype=np.float64)
        count = len(self.tris)
        self.tri_min = self.tris.min(axis=1)
        self.tri_max = self.tris.max(axis=1)
        centroids = (self.tri_min + self.tri_max) * 0.5
        self.bmin: list[np.ndarray] = []
        self.bmax: list[np.ndarray] = []
        self.left: list[int] = []
        self.right: list[int] = []
        self.leaf_start: list[int] = []
        self.leaf_count: list[int] = []
        self.indices = np.empty(count, dtype=np.int32)
        self._cursor = 0
        self._build(np.arange(count, dtype=np.int32), centroids)

    def _build(self, order: np.ndarray, centroids: np.ndarray) -> int:
        index = len(self.bmin)
        self.bmin.append(self.tri_min[order].min(axis=0))
        self.bmax.append(self.tri_max[order].max(axis=0))
        self.left.append(-1)
        self.right.append(-1)
        self.leaf_start.append(0)
        self.leaf_count.append(0)
        if len(order) <= self._LEAF:
            self.leaf_start[index] = self._cursor
            self.leaf_count[index] = len(order)
            self.indices[self._cursor : self._cursor + len(order)] = order
            self._cursor += len(order)
            return index
        axis = int(np.argmax(self.bmax[index] - self.bmin[index]))
        keys = centroids[order, axis]
        mid = len(order) // 2
        part = np.argpartition(keys, mid)
        self.left[index] = self._build(order[part[:mid]], centroids)
        self.right[index] = self._build(order[part[mid:]], centroids)
        return index

    def _reaches(self, index: int, origin: np.ndarray, direction: np.ndarray, best: float) -> bool:
        enter = -1e300
        leave = best
        bmin = self.bmin[index]
        bmax = self.bmax[index]
        for axis in range(3):
            if abs(direction[axis]) < 1e-15:
                if origin[axis] < bmin[axis] or origin[axis] > bmax[axis]:
                    return False
                continue
            inv = 1.0 / direction[axis]
            near = (bmin[axis] - origin[axis]) * inv
            far = (bmax[axis] - origin[axis]) * inv
            if near > far:
                near, far = far, near
            if near > enter:
                enter = near
            if far < leave:
                leave = far
            if enter > leave:
                return False
        return leave >= 1e-6

    def nearest(self, origin: np.ndarray, direction: np.ndarray) -> float:
        best = math.inf
        stack = [0]
        while stack:
            index = stack.pop()
            if not self._reaches(index, origin, direction, best):
                continue
            left = self.left[index]
            if left < 0:
                best = self._leaf_hit(index, origin, direction, best)
                continue
            stack.append(left)
            stack.append(self.right[index])
        return best

    def _leaf_hit(self, index: int, origin: np.ndarray, direction: np.ndarray, best: float) -> float:
        start = self.leaf_start[index]
        chosen = self.indices[start : start + self.leaf_count[index]]
        tri = self.tris[chosen]
        edge1 = tri[:, 1] - tri[:, 0]
        edge2 = tri[:, 2] - tri[:, 0]
        cross = np.cross(direction, edge2)
        area = np.einsum("ij,ij->i", cross, edge1)
        valid = np.abs(area) > 1e-8
        scale = np.zeros_like(area)
        scale[valid] = 1.0 / area[valid]
        offset = origin - tri[:, 0]
        bary_u = scale * np.einsum("ij,ij->i", offset, cross)
        moment = np.cross(offset, edge1)
        bary_v = scale * np.einsum("j,ij->i", direction, moment)
        distance = scale * np.einsum("ij,ij->i", edge2, moment)
        hit = valid & (bary_u >= 0) & (bary_v >= 0) & (bary_u + bary_v <= 1) & (distance > 1e-6)
        if not np.any(hit):
            return best
        return float(min(best, distance[hit].min()))


def _ray_distances(origins: np.ndarray, directions: np.ndarray, tris: np.ndarray, progress=None) -> np.ndarray:
    """First hit distance along each ray. np.inf when the ray misses."""
    distances = np.full(len(origins), np.inf)
    if len(origins) == 0 or len(tris) == 0:
        return distances
    tree = _TriangleBVH(tris)
    total = len(origins)
    for index, (origin, direction) in enumerate(zip(origins, directions)):
        distances[index] = tree.nearest(np.asarray(origin, dtype=np.float64), np.asarray(direction, dtype=np.float64))
        if progress is not None and (index % 200 == 199 or index + 1 == total):
            _report_progress(progress, 0.12 + 0.32 * (index + 1) / total, "Measuring wall thickness")
    return distances


def mesh_throat_mm(
    mesh: trimesh.Trimesh,
    pitch: float,
    body_overcure_mm: float,
    early_overcure_mm: float,
    early_height_mm: float,
) -> float | None:
    extents = mesh.extents
    if np.any(extents <= 0) or len(mesh.faces) == 0:
        return None
    try:
        if bool(mesh.is_convex):
            return None
    except Exception:
        pass
    cells = int(np.prod(np.maximum(1, np.ceil(extents / pitch))))
    if cells > MAX_VOXELS:
        pitch = float(np.cbrt(np.prod(extents) / MAX_VOXELS))
    try:
        solid = mesh.voxelized(pitch).fill().matrix
    except Exception:
        return None
    void = ~solid
    if not void.any() or void.mean() < 0.02:
        return None
    dist = ndi.distance_transform_edt(void) * pitch
    peaks = peak_local_max(dist, min_distance=1, threshold_abs=pitch * 0.5)
    if len(peaks) == 0:
        return None
    diameters = dist[peaks[:, 0], peaks[:, 1], peaks[:, 2]] * 2.0
    solid_z = np.where(solid.any(axis=(0, 1)))[0]
    if len(solid_z) == 0:
        return None
    world_z = float(mesh.bounds[0, 2]) + (peaks[:, 2] + 0.5) * pitch
    adjusted = diameters.astype(float).copy()
    for index in range(len(peaks)):
        near_bottom = peaks[index, 2] <= solid_z[0] + 2
        near_top = peaks[index, 2] >= solid_z[-1] - 2
        if early_height_mm > 0 and world_z[index] <= early_height_mm + pitch:
            over = early_overcure_mm
        elif near_bottom or near_top:
            over = body_overcure_mm
        else:
            over = 0.0
        adjusted[index] -= max(0.0, over)
    return max(0.0, float(np.min(adjusted)))


def _raster_slice(tris: np.ndarray, z: float, origin: np.ndarray, pitch_x: float, pitch_y: float, cells: int) -> np.ndarray:
    """Even-odd fill of the mesh cut at height z, on a fixed XY grid."""
    mask = np.zeros((cells, cells), dtype=bool)
    if len(tris) == 0:
        return mask
    za = tris[:, :, 2]
    crosses = (za.min(axis=1) <= z) & (za.max(axis=1) >= z)
    use = tris[crosses]
    if len(use) == 0:
        return mask
    a = use
    b = np.roll(use, -1, axis=1)
    da = a[:, :, 2] - z
    db = b[:, :, 2] - z
    hit = (da * db < 0) | ((np.abs(da) <= 1e-9) & (db > 0))
    denom = b[:, :, 2] - a[:, :, 2]
    safe = np.abs(denom) > 1e-12
    t = np.zeros_like(denom)
    t[safe] = (z - a[:, :, 2][safe]) / denom[safe]
    t = np.clip(t, 0.0, 1.0)
    points = a[:, :, :2] + t[:, :, None] * (b[:, :, :2] - a[:, :, :2])
    row_hits: list[list[float]] = [[] for _ in range(cells)]
    ys = origin[1] + (np.arange(cells) + 0.5) * pitch_y
    for tri_i in range(len(use)):
        xs = points[tri_i, hit[tri_i], 0]
        yps = points[tri_i, hit[tri_i], 1]
        if len(xs) < 2:
            continue
        y0, y1 = float(yps[0]), float(yps[-1])
        x0, x1 = float(xs[0]), float(xs[-1])
        if abs(y1 - y0) < 1e-9:
            continue
        lo, hi = (y0, y1) if y0 <= y1 else (y1, y0)
        rows = np.where((ys >= lo) & (ys <= hi))[0]
        if len(rows) == 0:
            continue
        frac = (ys[rows] - y0) / (y1 - y0)
        row_x = x0 + frac * (x1 - x0)
        for row, value in zip(rows, row_x):
            row_hits[int(row)].append(float(value))
    ox = origin[0]
    for row, values in enumerate(row_hits):
        if len(values) < 2:
            continue
        values.sort()
        for i in range(0, len(values) - 1, 2):
            c0 = int((values[i] - ox) / pitch_x)
            c1 = int((values[i + 1] - ox) / pitch_x)
            if c1 < c0:
                c0, c1 = c1, c0
            c0 = max(0, min(cells - 1, c0))
            c1 = max(0, min(cells - 1, c1))
            mask[row, c0 : c1 + 1] = True
    return mask


def _slice_layers(
    mesh: trimesh.Trimesh,
    zs: np.ndarray,
    raft: bool,
    lift: float,
    size_x: float,
    size_y: float,
    progress=None,
) -> tuple[np.ndarray, list[int]]:
    cells = 160
    empty_areas = np.zeros(len(zs))
    if len(mesh.faces) == 0 or len(zs) == 0:
        return empty_areas, [0] * len(zs)
    origin = mesh.bounds[0].copy()
    span_x = max(float(mesh.extents[0]), 1e-6)
    span_y = max(float(mesh.extents[1]), 1e-6)
    pitch_x = span_x / cells
    pitch_y = span_y / cells
    tris = mesh.vertices[mesh.faces]
    areas: list[float] = []
    islands: list[int] = []
    previous = None
    for z in zs:
        z = float(z)
        if raft and z <= lift + 1e-9:
            mask = np.ones((cells, cells), dtype=bool)
            areas.append(size_x * size_y)
        else:
            mask = _raster_slice(tris, z, origin, pitch_x, pitch_y, cells)
            areas.append(float(mask.sum()) * pitch_x * pitch_y)
        count = 0
        if previous is not None and mask.any():
            labels, n = ndi.label(mask)
            for label in range(1, n + 1):
                component = labels == label
                if not np.any(component & previous):
                    count += 1
        islands.append(count)
        previous = mask
        if progress is not None and len(zs):
            _report_progress(
                progress,
                0.72 + 0.24 * (len(areas) / len(zs)),
                f"Slicing layer {len(areas)} of {len(zs)}",
            )
    return np.array(areas), islands


def _layer_heights(z0: float, z1: float, layer_mm: float) -> tuple[np.ndarray, int]:
    height = max(0.0, z1 - z0)
    count = max(1, int(math.ceil(height / layer_mm - 1e-9)))
    stride = 1
    if count > MAX_LAYERS:
        stride = int(math.ceil(count / MAX_LAYERS))
        count = int(math.ceil(count / stride))
    zs = z0 + (np.arange(count) + 0.5) * layer_mm * stride
    zs = zs[zs < z1 + 1e-6]
    if len(zs) == 0:
        zs = np.array([z0 + 0.5 * min(layer_mm, height or layer_mm)])
    return zs, stride


def _removal_on_plate(first_area: float, next_area: float, broaden: float) -> tuple[float, str]:
    """Equal areas score 0. A broader first layer scores negative."""
    if next_area <= 1e-8:
        return 0.0, "The part meets the platform on one layer."
    ratio = first_area * (1.0 + max(0.0, broaden)) / next_area
    if ratio >= 1.0:
        score = clamp_unit(-(ratio - 1.0))
    else:
        score = clamp_unit(1.0 - ratio)
    detail = f"The first layer is {ratio:.2f} times the layer above it."
    if broaden > 0:
        detail += " The early layers are cured harder than the body, so the base is broader."
    return score, detail


def _report_progress(progress, fraction: float, status: str) -> None:
    if progress is not None:
        progress(float(fraction), status)


def score_mesh(mesh: trimesh.Trimesh, job: Job, progress=None) -> ScoreReport:
    printer = PRINTERS.get(job.printer)
    if printer is None:
        raise ValueError("Printer must be Form 4 or Form 4L.")
    if job.layer_mm <= 0:
        raise ValueError("Layer height must be positive.")
    if job.copies < 1:
        raise ValueError("Copy count must be at least 1.")
    if job.gap_mm < 0:
        raise ValueError("Gap cannot be negative.")
    if job.vat_ml <= 0:
        raise ValueError("Vat volume must be positive.")
    if job.ec <= 0 or job.dp_mm <= 0 or job.cure_ratio <= 0:
        raise ValueError("Ec, Dp, and the cure-depth ratio must be positive.")
    if job.early_layers < 0:
        raise ValueError("Early layer count cannot be negative.")
    if job.early_layers > 0 and (job.early_ratio is None or job.early_ratio <= 0):
        raise ValueError("Early layers need a cure-depth ratio.")
    if job.scale <= 0:
        raise ValueError("Scale factor must be positive.")
    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        return ScoreReport(
            print_score=-1.0,
            removal_score=None,
            print_reason="The mesh has no triangles, so nothing touches the platform.",
            removal_reason=None,
            notes=[],
            measures={"watertight": False, "copiesThatFit": 0},
        )

    notes: list[str] = []
    if job.ambient_c < AMBIENT_MIN_C or job.ambient_c > AMBIENT_MAX_C:
        notes.append(
            f"Ambient temperature is {job.ambient_c:.1f} °C. Form 4 and Form 4L are specified for "
            f"{AMBIENT_MIN_C:.0f}–{AMBIENT_MAX_C:.0f} °C. The score was not changed."
        )
    if job.resin_c < HEATER_MIN_C or job.resin_c > HEATER_MAX_C:
        notes.append(
            f"Resin temperature is {job.resin_c:.1f} °C, outside the heater band of "
            f"{HEATER_MIN_C:.0f}–{HEATER_MAX_C:.0f} °C. The score was not changed."
        )
    if job.printer == "form4l" and job.vat_ml > FORM4L_FAR_ABOVE_ML:
        notes.append(
            f"The vat volume is {job.vat_ml:.0f} mL. Formlabs recommends about 1 L to start a Form 4L "
            "tank, and no maximum fill line is published here. The score was not changed."
        )
    if job.humidity_pct is not None:
        notes.append(
            f"Relative humidity is {job.humidity_pct:.0f}%. It is recorded and does not change the score."
        )

    matched = temperatures_match(job.resin_c, job.curve_c)
    body_cure = None
    body_exposure = None
    early_cure = None
    early_exposure = None
    body_overcure = 0.0
    early_overcure = 0.0
    broaden = 0.0
    if matched:
        body_cure = cure_depth_for_ratio(job.layer_mm, job.cure_ratio)
        body_exposure = exposure_for_ratio(job.ec, job.dp_mm, job.layer_mm, job.cure_ratio)
        body_overcure = max(0.0, body_cure - job.layer_mm)
        if job.early_layers > 0 and job.early_ratio is not None:
            early_cure = cure_depth_for_ratio(job.layer_mm, job.early_ratio)
            early_exposure = exposure_for_ratio(job.ec, job.dp_mm, job.layer_mm, job.early_ratio)
            early_overcure = max(0.0, early_cure - job.layer_mm)
            broaden = max(0.0, job.early_ratio - job.cure_ratio)
    else:
        notes.append(
            f"Cure depth was left out. The resin is at {job.resin_c:.1f} °C and the working curve "
            f"was measured at {job.curve_c:.1f} °C."
        )

    lift = job.layer_mm if job.raft else 0.0
    part_early_layers = max(0, job.early_layers - (1 if job.raft else 0))
    early_height = lift + part_early_layers * job.layer_mm if part_early_layers else 0.0
    _report_progress(progress, 0.06, "Seating the part on the platform")
    scaled = mesh.copy()
    scaled.apply_scale(job.scale)
    placed = orient_mesh(scaled, job.axis, lift)
    if placed.volume < 0 and placed.is_watertight:
        placed.invert()
    extents = placed.extents
    size_x = float(extents[0])
    size_y = float(extents[1])
    size_z = float(placed.bounds[1, 2])
    fits, copies_fit = pack_copies(job.copies, size_x, size_y, size_z, job.gap_mm, printer.build_mm)

    _report_progress(progress, 0.12, "Measuring wall thickness")
    samples = _thickness_samples(placed, body_overcure, early_overcure, early_height, progress)
    _report_progress(progress, 0.46, "Measuring the narrowest channel")
    throat = mesh_throat_mm(
        placed,
        max(job.layer_mm, printer.pixel_mm),
        body_overcure,
        early_overcure if job.early_layers > 0 else body_overcure,
        early_height,
    )

    if len(samples):
        min_wall = float(np.min(samples))
        p5_wall = float(np.percentile(samples, 5))
        mean_wall = float(np.mean(samples))
    else:
        min_wall = p5_wall = mean_wall = None

    watertight = bool(placed.is_watertight)
    solid_ml = abs(float(placed.volume)) / 1000.0 * job.copies
    if job.raft:
        solid_ml += size_x * size_y * job.layer_mm / 1000.0 * job.copies

    terms: list[Term] = []
    if not watertight:
        terms.append(Term("Watertight", -1.0, "The mesh is not watertight.", pins=True))
    if not fits:
        terms.append(
            Term(
                "Fit",
                -1.0,
                f"{job.copies} copies do not fit on the {printer.label}. {copies_fit} fit at this gap.",
                pins=True,
            )
        )
    if printer.vat_max_ml is not None and job.vat_ml > printer.vat_max_ml:
        terms.append(
            Term(
                "Vat",
                -1.0,
                f"The vat volume is {job.vat_ml:.0f} mL, above the Form 4 maximum of {printer.vat_max_ml:.0f} mL.",
                pins=True,
            )
        )
    if solid_ml > job.vat_ml:
        terms.append(
            Term(
                "Resin volume",
                -1.0,
                f"The job needs about {solid_ml:.2f} mL and the vat holds {job.vat_ml:.0f} mL.",
                pins=True,
            )
        )

    if p5_wall is not None:
        terms.append(
            Term(
                "Wall vs layer",
                ease(p5_wall, job.layer_mm),
                f"The 5th-percentile wall is {p5_wall:.3f} mm against a {job.layer_mm:.3f} mm layer.",
            )
        )
        edges = placed.edges_unique_length
        if len(edges):
            two_edges = 2.0 * float(np.median(edges))
            # A box has a few long edges. This check is for a tessellated sheet
            # whose sample pitch can be coarser than the wall.
            if two_edges < 0.5 * float(np.min(placed.extents)):
                terms.append(
                    Term(
                        "Mesh pitch",
                        ease(p5_wall, two_edges),
                        f"The 5th-percentile wall is {p5_wall:.3f} mm against two median edges ({two_edges:.3f} mm).",
                    )
                )

    optimistic_viscosity = job.resin_c < VISCOSITY_AT_C - TEMP_MATCH_C and job.viscosity_cp is not None
    if optimistic_viscosity:
        notes.append(
            "The resin is below 25 °C, so the 25 °C viscosity understates how thick it is. "
            "The drain score was not rewritten."
        )
    if job.resin_c > VISCOSITY_AT_C + TEMP_MATCH_C and job.viscosity_cp is not None:
        notes.append(
            "The viscosity penalty uses the 25 °C value. At this vat temperature the resin is thinner "
            "than that measurement, and no lower viscosity was invented."
        )

    tank_area = printer.build_mm[0] * printer.build_mm[1]

    zs, stride = _layer_heights(0.0, size_z, job.layer_mm)
    if stride > 1:
        notes.append(
            f"The curve uses every {stride} layers ({len(zs)} points) so the job stays computable."
        )

    _report_progress(progress, 0.72, "Slicing layers")
    part_areas, raw_islands = _slice_layers(placed, zs, job.raft, lift, size_x, size_y, progress)
    areas = [float(area) * job.copies for area in part_areas]
    island_counts = [count * job.copies for count in raw_islands]

    peak_area = max(areas) if areas else 0.0
    coverage = peak_area / tank_area if tank_area else 0.0
    # Throat and plate area are listed. Neither has a typed limit, so viscosity
    # does not move the number. The 25 °C notes above still stand.

    if matched and early_cure is not None:
        terms.append(
            Term(
                "Early adhesion",
                ease(early_cure, job.layer_mm),
                f"The first {job.early_layers} layers cure {early_cure:.3f} mm against a {job.layer_mm:.3f} mm layer.",
            )
        )

    if matched and body_cure is not None:
        terms.append(
            Term(
                "Cure depth",
                ease(body_cure, job.layer_mm),
                f"Cure depth is {body_cure:.3f} mm against a {job.layer_mm:.3f} mm layer. "
                f"Exposure is {body_exposure:.3f}.",
            )
        )

    layer_rows: list[dict] = []
    layer_terms: list[Term] = []
    for index, z in enumerate(zs):
        local: list[Term] = []
        z_mm = float(z)
        if island_counts[index] > 0:
            local.append(
                Term(
                    "Island",
                    -1.0,
                    f"Layer {z_mm:.2f} mm has {island_counts[index]} islands.",
                    layer_z=z_mm,
                    pins=True,
                )
            )
        chosen = _worst(local)
        layer_score = 0.0 if chosen is None else chosen.score
        if chosen is not None:
            layer_terms.append(chosen)
        layer_rows.append(
            {
                "zMm": round(z_mm, 4),
                "score": show(layer_score) if chosen is not None else None,
                "term": None if chosen is None else chosen.name,
                "plateAreaMm2": round(areas[index], 3),
                "islands": island_counts[index],
            }
        )

    winner = _worst(terms + layer_terms)
    if winner is None:
        winner = Term("Score", 0.0, "No limit was entered that this mesh could be scored against.")
    print_score = show(winner.score)
    if winner.layer_z is None:
        print_reason = winner.detail
    else:
        print_reason = f"Layer {winner.layer_z:.2f} mm set the print score. {winner.detail}"

    removal_score, removal_reason = _removal(job, areas, broaden)

    down_fraction, span = _down_facing(placed)
    measures = {
        "minWallMm": None if min_wall is None else round(min_wall, 4),
        "p5WallMm": None if p5_wall is None else round(p5_wall, 4),
        "meanWallMm": None if mean_wall is None else round(mean_wall, 4),
        "throatMm": None if throat is None else round(throat, 4),
        "peakPlateAreaMm2": round(peak_area, 3),
        "copiesThatFit": copies_fit,
        "cureDepthMm": None if body_cure is None else round(body_cure, 4),
        "exposure": None if body_exposure is None else round(body_exposure, 4),
        "cureRatio": job.cure_ratio,
        "earlyLayers": job.early_layers,
        "earlyCureDepthMm": None if early_cure is None else round(early_cure, 4),
        "earlyExposure": None if early_exposure is None else round(early_exposure, 4),
        "zOvercureMm": round(body_overcure, 4) if matched else None,
        "earlyOvercureMm": round(early_overcure, 4) if matched and job.early_layers > 0 else None,
        "solidMl": round(solid_ml, 4),
        "watertight": watertight,
        "downFacingAreaFraction": round(down_fraction, 3),
        "overhangSpanMm": round(span, 3),
        "viscosityCp": job.viscosity_cp,
        "tankCoverage": round(coverage, 4),
        "layerStride": stride,
    }
    _report_progress(progress, 0.98, "Combining the score")
    if down_fraction > 0:
        notes.append(
            f"{down_fraction:.0%} of the area faces down. The longest of those spans is about {span:.2f} mm. "
            "No unsupported-angle limit was entered, so this is not in the number."
        )
    return ScoreReport(
        print_score=print_score,
        removal_score=None if removal_score is None else show(removal_score),
        print_reason=print_reason,
        removal_reason=removal_reason,
        notes=notes,
        layers=layer_rows,
        worst_layer_z=winner.layer_z,
        measures=measures,
    )


def _thickness_samples(
    mesh: trimesh.Trimesh,
    body_overcure_mm: float,
    early_overcure_mm: float,
    early_height_mm: float,
    progress=None,
) -> np.ndarray:
    faces = len(mesh.faces)
    if faces == 0:
        return np.array([])
    rng = np.random.default_rng(0)
    chosen = (
        rng.choice(faces, size=MAX_THICKNESS_SAMPLES, replace=False)
        if faces > MAX_THICKNESS_SAMPLES
        else np.arange(faces)
    )
    origins = mesh.triangles_center[chosen]
    normals = mesh.face_normals[chosen]
    edges = mesh.edges_unique_length
    epsilon = float(np.median(edges) * 0.05) if len(edges) else 1e-3
    start = origins - normals * epsilon
    distance = _ray_distances(start, -normals, mesh.vertices[mesh.faces], progress)
    keep = np.isfinite(distance)
    if not np.any(keep):
        return np.array([])
    thickness = distance[keep] + epsilon
    vertical = np.abs(normals[keep, 2]) > HORIZONTAL_COS
    height = origins[keep, 2]
    extra = np.where(vertical, body_overcure_mm, 0.0)
    if early_height_mm > 0:
        in_early = height <= early_height_mm + 1e-9
        extra = np.where(vertical & in_early, early_overcure_mm, extra)
    return thickness + extra


def _down_facing(mesh: trimesh.Trimesh) -> tuple[float, float]:
    normals = mesh.face_normals
    areas = mesh.area_faces
    total = float(areas.sum()) if len(areas) else 0.0
    if total <= 0:
        return 0.0, 0.0
    down = normals[:, 2] < -0.34
    if not np.any(down):
        return 0.0, 0.0
    fraction = float(areas[down].sum() / total)
    triangles = mesh.triangles[down]
    span = 0.0
    if len(triangles):
        flat = triangles.reshape(-1, 3)
        span = float(np.hypot(flat[:, 0].max() - flat[:, 0].min(), flat[:, 1].max() - flat[:, 1].min()))
    return fraction, span


def _removal(job: Job, areas: list[float], broaden: float):
    if not areas or areas[0] <= 1e-8:
        return None, None
    gap_term = None
    if job.copies > 1:
        gap_term = Term(
            "Scraper gap",
            ease(job.gap_mm, SCRAPER_MM),
            f"The gap is {job.gap_mm:.2f} mm against a {SCRAPER_MM:.0f} mm scraper clearance.",
        )
    if job.raft:
        terms = [Term("Raft", 1.0, "The part sits on a raft one layer thick.")]
        if gap_term is not None:
            terms.append(gap_term)
        winner = _worst(terms)
        return winner.score, winner.detail
    first = areas[0] / job.copies
    nxt = areas[1] / job.copies if len(areas) > 1 else 0.0
    score, detail = _removal_on_plate(first, nxt, broaden)
    terms = [Term("Release", score, detail)]
    if gap_term is not None:
        terms.append(gap_term)
    winner = _worst(terms)
    return winner.score, winner.detail


def report_dict(report: ScoreReport) -> dict:
    return {
        "printScore": report.print_score,
        "removalScore": report.removal_score,
        "printReason": report.print_reason,
        "removalReason": report.removal_reason,
        "notes": report.notes,
        "layers": report.layers,
        "worstLayerZ": report.worst_layer_z,
        "measures": report.measures,
    }
