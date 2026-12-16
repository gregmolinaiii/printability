# Gyroid printability score

A score for a gyroid sheet STL on a Form 4 or Form 4L. Two numbers, each from −1 to +1, shown to two decimal places. Negative is difficult. Positive is easy. Zero is a limit, not a reference model. No STL is the zero.

The print score and the removal score are separate. Removal does not change the print score. A part can print and still be hard to take off the platform.

The part score is the worst term, not the average. A gyroid repeats a bad half-cell, so a bad layer is not diluted by the easy ones. If two terms tie, a hard failure wins over a graded term.

## Scale

For a larger-is-easier limit:

```
score = clamp((value − limit) / limit, −1, +1)
```

Zero is the limit. +1 is twice the limit. Half the limit is −0.5.

For a larger-is-harder limit the sign flips:

```
score = clamp((limit − value) / limit, −1, +1)
```

## What is typed

Required:

- STL, millimeters
- Layer height, millimeters. Never assumed.
- Ec, Dp in millimeters, and the temperature of that working curve
- Cure-depth ratio, defined below
- Vat volume, milliliters
- Ambient temperature and resin temperature, °C

Already filled, and still part of the job:

- Printer: Form 4 or Form 4L
- Which model axis becomes build +Z. The part is not tilted.
- Copy count. One means a single part.
- Gap between copies, millimeters

Optional, and blank stays blank:

- Viscosity at 25 °C, centipoise
- Relative humidity, percent

Early layers default to 0, which means every layer uses the body exposure. When the count is above 0, an early cure-depth ratio is required.

A raft is optional and off by default. It is one layer thick. There are no supports and no touch tips.

These are not inputs. The mesh is measured instead, or the value is calculated:

- Cell size, generator wall thickness, sheet-versus-network, and shift. An STL does not store the cell size.
- Exposure. It is calculated from Ec, Dp, layer height, and the cure-depth ratio.
- Minimum wall and minimum hole.
- Sideways cure width. Working-curve experiments do not measure it.
- Maximum plate area. The layer area is calculated from the STL.
- A cartridge refill. The vat is the whole resin supply.
- Tilt. With nothing to hold the part up, it sits flat.

## Exposure

Ec and Dp are what the working-curve experiment measures. The cure-depth ratio is the cure depth divided by the layer height.

```
Cd = ratio × layer height
E  = Ec × exp(Cd / Dp)
```

A ratio of 1 means the cure depth equals the layer. That term scores 0, and Z overcure is 0. A ratio of 2 scores +1. A ratio of 0.5 scores −0.5. E is shown in the same energy units as Ec.

Z overcure is the cure depth past the layer:

```
Z overcure = max(0, Cd − layer height) = max(0, (ratio − 1) × layer height)
```

It thickens walls whose normal is nearly parallel to Z, and it narrows channels that open along Z. It does not add a sideways cure width.

Early layers use the same formulas with their own ratio. That dose is only for the first N layers, so more of the resin at the platform converts and the part holds the plate. Ec and Dp do not give a conversion percentage.

```
Cd_early = early ratio × layer height
E_early  = Ec × exp(Cd_early / Dp)
```

The body ratio still scores the rest of the part. The early ratio scores adhesion. Below 1, it can pull the print score down. Above 1, it does not lift the print score, because the score is the worst term. The extra depth on those layers, `(early ratio − body ratio)` when that difference is positive, is treated as a broader first layer, so removal gets harder.

If a raft is on, the raft is the first of those layers. The extra cure on the part itself starts on the layers after the raft.

Cure depth, Z overcure, and both exposures are used only when the resin temperature is within 0.5 °C of the working-curve temperature. Otherwise those terms are left out of the number and a note says so. One curve does not predict Ec or Dp at another temperature. Do not invent an activation energy. The direction of Ec with temperature is not safe to assume.

## Print score

Each term below is clamped to −1…+1. The print score is the worst one.

Hard failures, pinned at −1:

- The mesh is not watertight, or it has no triangles.
- The requested copies do not fit on the build platform at the typed gap. Wall, throat, and overhang are per part. Fit, peel area, and islands use the whole plate.
- Form 4 vat volume is above 500 mL.
- The solid volume of the copies, plus one raft layer per copy when a raft is on, is greater than the typed vat volume.

Graded terms:

- Wall against the layer height. The limit is the layer height the user entered. The value is the 5th-percentile local wall, measured by casting a ray through sampled faces. A coarse mesh lowers the score when twice the median edge is shorter than half the smallest extent of the part: the wall is then also compared with two median edges.
- Cure depth against the layer height, from the body ratio, and only when the temperatures match.
- Early-layer adhesion, from the early ratio, and only when early layers are used and the temperatures match.

Measured and listed, and not in the number, because there is no typed limit:

- Minimum, 5th-percentile, and mean wall
- Narrowest channel (throat)
- Peak solid area on a layer, across all copies
- How many copies fit
- Down-facing area and the span of that area. A face counts as down-facing when its normal’s Z component is less than −0.34. No unsupported-angle limit is entered, so this stays a note.

A channel that closes after Z overcure is still only listed. There is no minimum hole.

Islands are the per-layer term. A solid region with nothing solid under it on the previous layer is an island and pins that layer at −1. The layer curve plots those scores. Layers with nothing wrong are left blank. The print score follows the worst layer, not the average.

## Removal score

Blank when nothing touches the platform.

On the platform, with no raft, compare the first-layer area with the layer above it. Equal areas score 0. A broader first layer scores negative. A narrower first layer scores positive:

```
ratio = first area × (1 + broaden) / next area
broaden = max(0, early ratio − body ratio)   # only when temperatures match and early layers are used
score = −(ratio − 1)    when ratio ≥ 1
score = 1 − ratio        when ratio < 1
```

On a raft, one copy scores +1. The raft is the release layer. More than one copy also scores the gap against a 10 mm scraper clearance, and the worse of the two is the removal score. The 10 mm clearance is an assumption, not a Formlabs specification.

```
gap score = clamp((gap − 10 mm) / 10 mm, −1, +1)
```

Falling off during the print stays in the print score: islands, and a base that does not cure. Removal assumes the part is still on the plate.

## Copies and the vat

Copies are identical, in the same orientation, at the same Z. Pack them on the platform rectangle with the typed gap. The part height, including the raft layer when one is on, must fit the build height.

The raft adds `footprint area × layer height` of resin per copy. That volume is compared with the vat. There is no cartridge refill.

## Printer figures this score uses

Lengths are millimeters. Volumes are milliliters.

| | Form 4 | Form 4L |
| --- | --- | --- |
| Build volume | 200 × 125 × 210 | 353 × 196 × 350 |
| Pixel used here | 0.050 | 0.050 |
| Vat maximum that pins the score | 500 | none in this score |
| Fill used only as a viscosity reference | 300 | 1000 |

Published points these figures follow: Form 4 tank maximum 500 mL, with a recommended fill of 300–500 mL. Form 4L has no maximum fill line in that same note; the recommended start is about 1 L. Ambient specification for both printers is 18–28 °C. The printers heat the resin somewhere in 25–45 °C depending on the material. Manuals say “low ambient humidity” and do not give a percent. Do not borrow another product’s humidity limit.

A Form 4L vat above 1500 mL is a note only. It does not change the score. Build-volume liters are not vat capacity.

Outside 18–28 °C ambient, or outside 25–45 °C resin, the score is not zeroed. A note is added.

The 0.050 mm pixel and the 350 mm Form 4L build height are the figures this score uses. A Form 4L manual states a 46 μm pixel and a 355 mm build height. Those were not substituted here.

## Viscosity and humidity

Viscosity is the value measured at 25 °C. It does not change Ec, Dp, or the drawn wall.

At 25 °C or above, a bound exists for drain and refill. The weight reaches 1 near 10,000 cP per millimeter of throat:

```
weight = min(1, log10(1 + cP / throat_mm) / 4)
scale  = 1 + (weight + low fill) × (0.5 + coverage)
```

`low fill` is how far the typed vat sits below the reference fill in the table. `coverage` is the peak plate area divided by the platform area. Positive scores would be divided by `scale`, and negative scores multiplied. This is a bound, not a measured viscosity law.

Throat and plate area have no typed limit, so that bound does not move the number in this score. Below 25 °C the 25 °C viscosity understates the thickness, and the result is not rewritten harsher. Above 25 °C the resin is thinner than the 25 °C measurement, and no lower viscosity is invented.

Humidity is recorded and does not move the number.

## What the mesh measurement does

Seat the chosen model axis on the platform, at Z = 0, or one layer up when a raft is on.

Wall thickness is the distance from a face center back through the solid. Up to 2500 faces are sampled. The 5th percentile of those distances is the wall term.

The throat is the narrowest channel from a distance transform of the void. Convex meshes have no channel and the throat is left blank. Z overcure is subtracted from channels that open toward the platform or out the top. Early-layer overcure is used only inside the early-layer height.

Each layer is the even-odd fill of the mesh cut at that height. A raft layer is the part’s footprint. Islands are solid components that do not overlap the previous layer.

If the part is taller than 400 layers, the curve keeps every Nth layer and says so. That stride is an engineering limit so the job stays computable. It is not a print setting.
