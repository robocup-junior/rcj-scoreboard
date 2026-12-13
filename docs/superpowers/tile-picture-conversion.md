# Tile pictures converted to drawings (D78)

`scripts/convert_tile_pictures.py` traced each shipped tile picture, fitted lines and arcs, drew the shapes
again and compared them with the picture. A conversion is kept when the black pixels overlap with IoU of at
least 0.9, the edge points are exactly the side middles the committee's `paths` name, the routes are the
committee's `paths`, and the drawing has no problem. Other tiles stay pictures.

**79 of 87 tiles became drawings; 8 stay pictures.**

## Stay pictures

| Tile | IoU | Why |
|---|---|---|
| tile-41 | 1.00 | its edge points [('north', 151.9), ('east', 150), ('west', 150)] are not the side middles [('east', 150), ('west', 150)] the committee's paths join |
| tile-55 | 0.95 | its edge points [('south', 150)] are not the side middles [('north', 150), ('south', 150)] the committee's paths join |
| tile-58 |  | the picture draws the line as a hollow outline: no solid line has its pixels |
| seesaw |  | it carries the word 'Seesaw' in orange and a tilted ramp outline: a label, not shapes |
| exit | 0.94 | its edge points [('south', 150)] are not the side middles [('north', 150), ('south', 150)] the committee's paths join |
| ev1 |  | an evacuation zone picture: the palette knows the zone tile by its picture name (D80 drops zone tiles) |
| ev2 |  | an evacuation zone picture: the palette knows the zone tile by its picture name (D80 drops zone tiles) |
| ev3 |  | an evacuation zone picture: the palette knows the zone tile by its picture name (D80 drops zone tiles) |

## Notes

- **tile-41**: the picture is a T whose stem reaches the top edge, but the committee's `paths` list only left and
  right. One of the two is wrong; the picture stays until the committee says which.
- **tile-55**: the picture is a T whose line starts inside the tile and reaches only the bottom edge; its `paths`
  also join the top. As a drawing it would be a start tile with one connection.
- **exit**: the finish tile. Its `paths` join top and bottom, but an end tile has one connection, and the palette
  finds the goal by the picture name (`exit.png`). It could become a drawing with role end and one connection.
- **ev1 to ev3**: the zone pictures (D80 takes zone tiles out); the palette finds a zone tile by its picture name.
- Markers are drawn at the rules' 25 mm; the pictures draw them from 25 to 64 mm. A green blob that sits beside two
  branches (a corner of an intersection) becomes one marker per branch, so the drawing's routes are the
  committee's `paths`.
- The gap rule of `connections.py` changed with this conversion: the committee's gaps are up to 22 cm, so the
  limit went from 10 to 25 cm; ends are paired when they face each other (not nearest first); a dash between two
  gaps and a loop with a gap in it are gaps too.
- Lines are drawn with round ends; a few tiles with square ends (the dashes of tile-11) lose a corner of IoU.

## Converted

| Tile | IoU | Shapes |
|---|---|---|
| tile-0 | 1.000 | 1 shapes, width 19 mm, fit 1.8 mm |
| tile-1 | 0.957 | 7 shapes, width 20 mm, fit 1.8 mm |
| tile-2 | 0.969 | 7 shapes, width 19.8 mm, fit 1.8 mm |
| tile-3 | 0.984 | 4 shapes, width 20 mm, fit 1.8 mm |
| tile-4 | 0.947 | 4 shapes, width 20 mm, fit 1.8 mm |
| tile-5 | 0.974 | 4 shapes, width 20 mm, fit 1.8 mm |
| tile-6 | 0.993 | 4 shapes, width 20 mm, fit 1.8 mm |
| tile-7 | 0.974 | 5 shapes, width 20 mm, fit 1.8 mm |
| tile-8 | 0.939 | 10 shapes, width 19.2 mm, fit 1.8 mm |
| tile-9 | 0.975 | 6 shapes, width 19.3 mm, fit 1.8 mm |
| tile-10 | 0.942 | 11 shapes, width 19.7 mm, fit 1.4 mm |
| tile-11 | 0.930 | 3 shapes, width 20.5 mm, fit 1.8 mm |
| tile-11_2 | 0.981 | 2 shapes, width 20 mm, fit 1.8 mm |
| tile-12 | 0.962 | 5 shapes, width 19.7 mm, fit 1.8 mm |
| tile-13 | 0.937 | 9 shapes, width 20.3 mm, fit 1.8 mm |
| tile-14 | 0.939 | 12 shapes, width 20.3 mm, fit 1.4 mm |
| tile-15 | 1.000 | 4 shapes, width 19.5 mm, fit 1.8 mm |
| tile-16 | 1.000 | 4 shapes, width 19.5 mm, fit 1.8 mm |
| tile-16_2 | 1.000 | 6 shapes, width 19.5 mm, fit 1.8 mm |
| tile-17 | 0.971 | 5 shapes, width 19.8 mm, fit 1.8 mm |
| tile-18 | 0.943 | 13 shapes, width 19.3 mm, fit 1 mm |
| tile-19 | 0.952 | 4 shapes, width 20 mm, fit 1.8 mm |
| tile-20 | 0.952 | 2 shapes, width 20 mm, fit 1.8 mm |
| tile-21 | 0.997 | 2 shapes, width 20 mm, fit 1.8 mm |
| tile-22 | 0.961 | 4 shapes, width 19.3 mm, fit 0.5 mm |
| tile-23 | 0.941 | 4 shapes, width 19.3 mm, fit 1.8 mm |
| tile-24 | 0.982 | 6 shapes, width 20 mm, fit 1.8 mm |
| tile-25 | 0.961 | 8 shapes, width 19.8 mm, fit 0.5 mm |
| tile-26 | 0.969 | 6 shapes, width 19.7 mm, fit 1.8 mm |
| tile-27 | 0.961 | 9 shapes, width 19.7 mm, fit 1.8 mm |
| tile-28 | 0.944 | 15 shapes, width 20.5 mm, fit 1.8 mm |
| tile-29 | 0.951 | 11 shapes, width 20.5 mm, fit 1.8 mm |
| tile-30 | 1.000 | 4 shapes, width 19.5 mm, fit 1.8 mm |
| tile-31 | 1.000 | 6 shapes, width 19.5 mm, fit 1.8 mm |
| tile-32 | 1.000 | 6 shapes, width 19.5 mm, fit 1.8 mm |
| tile-33 | 1.000 | 8 shapes, width 19.5 mm, fit 1.8 mm |
| tile-34 | 1.000 | 10 shapes, width 19.5 mm, fit 1.8 mm |
| tile-35 | 0.978 | 2 shapes, width 17.5 mm, fit 0.7 mm |
| tile-46 | 0.940 | 4 shapes, width 17.9 mm, fit 1.8 mm |
| tile-49 | 0.975 | 2 shapes, width 20 mm, fit 1.8 mm |
| tile-50 | 0.955 | 5 shapes, width 19.5 mm, fit 1.8 mm |
| tile-51 | 0.963 | 3 shapes, width 19.8 mm, fit 1.8 mm |
| tile-52 | 0.967 | 5 shapes, width 20.3 mm, fit 1.8 mm |
| tile-53 | 0.975 | 5 shapes, width 20.6 mm, fit 1.8 mm |
| tile-56 | 0.944 | 8 shapes, width 20 mm, fit 1.8 mm |
| tile-57 | 0.946 | 8 shapes, width 19.7 mm, fit 1.8 mm |
| tile-59 | 0.939 | 7 shapes, width 20 mm, fit 1.4 mm |
| tile-60 | 0.951 | 5 shapes, width 19.3 mm, fit 1.8 mm |
| tile-61 | 0.976 | 6 shapes, width 19.7 mm, fit 1.8 mm |
| tile-62 | 0.941 | 11 shapes, width 19 mm, fit 1.8 mm |
| tile-63 | 0.947 | 11 shapes, width 19.7 mm, fit 1.8 mm |
| tile-64 | 0.973 | 5 shapes, width 19.5 mm, fit 1.8 mm |
| tile-65 | 0.946 | 8 shapes, width 19.7 mm, fit 1.8 mm |
| tile-66 | 0.984 | 5 shapes, width 19.5 mm, fit 1.8 mm |
| tile-67 | 0.939 | 7 shapes, width 20 mm, fit 1.4 mm |
| tile-68 | 0.941 | 10 shapes, width 19.7 mm, fit 1.8 mm |
| tile-69 | 0.958 | 11 shapes, width 19.7 mm, fit 1.4 mm |
| tile-70 | 0.957 | 7 shapes, width 19.7 mm, fit 1.8 mm |
| tile-71 | 0.972 | 3 shapes, width 19.7 mm, fit 1.8 mm |
| 007 | 0.985 | 4 shapes, width 18 mm, fit 1.8 mm |
| 009 | 0.978 | 5 shapes, width 18.9 mm, fit 1.8 mm |
| 010 | 0.970 | 7 shapes, width 18 mm, fit 1.8 mm |
| 011 | 0.963 | 7 shapes, width 18.7 mm, fit 1.8 mm |
| 021 | 0.936 | 9 shapes, width 18.9 mm, fit 1.8 mm |
| 022 | 0.943 | 17 shapes, width 19.1 mm, fit 1 mm |
| 025 | 0.963 | 5 shapes, width 18.8 mm, fit 1.8 mm |
| tile-72 | 0.952 | 6 shapes, width 20 mm, fit 1.8 mm |
| tile-73 | 0.953 | 6 shapes, width 20 mm, fit 1.8 mm |
| tile-74 | 0.950 | 9 shapes, width 20 mm, fit 1.8 mm |
| tile-75 | 0.938 | 13 shapes, width 20.3 mm, fit 1.8 mm |
| tile-76 | 0.950 | 9 shapes, width 20 mm, fit 1.8 mm |
| tile-77 | 0.948 | 5 shapes, width 20.5 mm, fit 1.8 mm |
| tile-78 | 0.969 | 9 shapes, width 21 mm, fit 1.8 mm |
| tile-79 | 0.961 | 9 shapes, width 21 mm, fit 1.8 mm |
| tile-80 | 0.987 | 3 shapes, width 20.5 mm, fit 1.8 mm |
| tile-81-1 | 0.966 | 13 shapes, width 20 mm, fit 1.8 mm |
| tile-81-2 | 0.966 | 13 shapes, width 20 mm, fit 1.8 mm |
| tile-82 | 0.987 | 6 shapes, width 20.5 mm, fit 1.8 mm |
| tile-83 | 0.986 | 4 shapes, width 20.6 mm, fit 1.8 mm |
