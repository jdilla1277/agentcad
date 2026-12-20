# Locating plate

A flat plate with two through-bores and a clipped corner to show orientation.
Use it to check two different requirements. Each bore must be close to its
nominal center, and the distance between centers must also meet its own limit.

![Isometric render of the plate with two bores and a single clipped corner](preview.png)

## Copy and build

Copy this whole directory into a fresh project. Run these commands from the
copy with agentcad installed (Python 3.10–3.12, default build123d runtime).

```sh
agentcad init --name locator --runtime build123d --no-agent-setup
agentcad run example.py --label plate --render iso --export stl --no-view --no-daemon
```

Read `outputs.step` and `outputs.stl` in the run JSON. The paths below assume
the first run in an empty build directory. Always use the paths from the
same successful run, especially after changing the model.

```sh
agentcad check-spec build/v1_plate/output.step checks.json --no-daemon
```

Look for `"passed": true` in the JSON. A valid check can exit 0 even when
the design fails. The spec expects one solid, two z-axis cylinders at the
specified positions and two small test volumes. The clipped corner must be
empty and the other end of that edge must contain material. Those probes
sample orientation. They do not measure the exact length of the clip.

## Optional pitch check on the delivered STL

The STEP checks above work with agentcad alone. To independently check the
triangulated file before handing it off, run this with [uv](https://docs.astral.sh/uv/).
First use downloads the checker into an isolated environment.

```sh
uvx --from mesh-repair-mcp==0.4.0 mesh-repair auto build/v1_plate/output.stl --contract drawing.json --inspect-only
```

This reads the STL without editing it and writes HTML and JSON reports in a
new directory beside it. Use the reported paths. Expect 40 mm center spacing
and exit 0. Exit 1 indicates a failed check, 2 an execution error and 3 an
inconclusive result. The mesh check fits the two circular rims and measures
their spacing. It also checks the envelope and topology. It does not check
the clipped corner or prove hardware fit.

Try setting `left_x, right_x = -20.04, 20.04` in `example.py` and leave both
check files unchanged. Rerun the build and both checks. On the second run,
replace `v1_plate` with `v2_plate` in both file paths if those are the paths
the run reports.

| X coordinates (mm) | STEP positions (±0.05 mm) | STL pitch (40 ± 0.05 mm) |
| --- | --- | --- |
| -20, 20 | Pass | 40.00 mm, pass |
| -20.04, 20.04 | Pass | 40.08 mm, fail |
| -20, 20.5 | Fail | 40.50 mm, fail |

The middle case moves each bore only 0.04 mm. Moving them in opposite
directions adds the two errors. Restore the nominal centers and re-export
to get a passing pair.

## Adapt the design

All measurements are example values in millimeters. The 64 × 24 mm envelope
is centered on XY. The bottom is at Z = 0 and the top at Z = 6. The 8 mm clip
cuts both edges at the −X, +Y corner. Both Ø5 mm bores lie on Y = 0.

Edit the dimensions at the top of `example.py`. Keep the clip smaller than
both sides and the bores clear of each other and every edge. If the drawing
changes, update the corner probes and cylinder targets in `checks.json`,
then the envelope, bore targets and independent pitch in `drawing.json`.
Choose tolerances from the mating part. No machining allowance, press fit
or print shrinkage is assumed.
