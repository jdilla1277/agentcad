"""Two-bore locating plate with one clipped corner. All sizes in mm."""

from build123d import Cylinder, Polygon, Pos, extrude
from agentcad.api import show_object

length, width, thickness = 64, 24, 6
clip = 8
bore_diameter = 5
left_x, right_x = -20, 20

# Keep the envelope centered on XY. Clip only the -X, +Y corner.
x, y = length / 2, width / 2
outline = Polygon(
    (-x, -y), (x, -y), (x, y), (-x + clip, y), (-x, y - clip), align=None
)
plate = extrude(outline, amount=thickness)
for cx in (left_x, right_x):
    # Extend each cutter past both faces to avoid coincident end caps.
    plate -= Pos(cx, 0, thickness / 2) * Cylinder(bore_diameter / 2, thickness + 2)

show_object(plate, name="locator", options={"expect_solids": 1})
