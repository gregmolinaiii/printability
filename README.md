# Gyroid printability

A separate local page that scores a gyroid STL for a Form 4 or Form 4L job.

The print score and the removal score are each a decimal from −1 to +1. Negative is difficult, positive is easy, and zero is a limit. For the wall, zero is the layer height you enter. For cure, zero is a cure depth equal to that layer. No STL is the zero.

Removal is its own number. It does not change the print score. A broad first layer can print and still be hard to scrape off.

## Run

```bash
./run.sh
```

On Windows, double-click `run.bat`. The page opens at `http://127.0.0.1:4731/`. Leave the window open.

Lengths in the STL are millimeters. The generator that writes those files is a separate app.

## What you type

Required: the STL, the layer height, Ec, Dp, the working-curve temperature, the cure-depth ratio, the vat volume, the ambient temperature, and the resin temperature.

The cure-depth ratio is cure depth divided by layer height. The page calculates the exposure:

`Cd = ratio × layer height`

`E = Ec × exp(Cd / Dp)`

A ratio of 1 scores 0. A ratio of 2 scores +1. Early layers default to 0. When the count is above 0, a second ratio is required and sets the dose on those layers only. An early ratio below 1 can pull the print score down. An early ratio above 1 does not lift it. The extra depth on those layers makes the base broader, so removal gets harder.

Cure depth is used only when the resin temperature matches the working-curve temperature.

Printer, build axis, copies, and gap start filled in. Build axis chooses which face sits on the platform. The part is not tilted.

Optional: viscosity at 25 °C, and humidity. Blank stays blank.

## What the number uses

The part score is the worst term, not the average. A mesh that is not watertight, a copy count that does not fit, a Form 4 vat above 500 mL, an island, or a job whose solid volume is greater than the vat, is −1. The vat is the whole resin supply.

The wall term is the measured 5th-percentile wall against the layer height. The throat and the peak plate area are measured and listed. They do not move the number, because there is no hole minimum and no plate-area maximum.

Humidity is recorded and does not move the number. Viscosity does not change the wall or the cure depth. Below 25 °C the 25 °C value is not rewritten harsher. Above 25 °C it is not replaced with a thinner one. Down-facing area is listed and left out, because no unsupported-angle limit is entered.

A raft is optional and one layer thick. It is included in the early layer area and in the resin volume. One copy on a raft scores positive for removal. More than one copy scores the gap against a 10 mm scraper clearance. With no raft, removal compares the first-layer area with the layer above it. Equal areas score 0. A broader first layer scores negative.
