/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */

#include "subd/face_value.h"
#include "util/math_intersect.h"

#include <array>
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
using namespace ccl;

void Require(const bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

void Near(const float2 value, const float2 expected, const float epsilon = 1.0e-5f)
{
  Require(fabsf(value.x - expected.x) < epsilon && fabsf(value.y - expected.y) < epsilon,
          "Actual diced primitive coordinates differ");
}

struct Grid {
  std::array<SubEdge, 4> edges;
  SubPatch sub{nullptr, 0};

  Grid(const int u, const int v)
  {
    for (int i = 0; i < 4; ++i) {
      edges[i].T = (i % 2 == 0) ? u : v;
      sub.edges[i].edge = &edges[i];
    }
  }
};

float2 Trace(const float2 point, const float2 vertices[3], const float2 values[3])
{
  float u, v, distance;
  Require(ray_triangle_intersect(make_float3(point.x, point.y, 1.0f),
                                 make_float3(0, 0, -1), 0.0f, 2.0f,
                                 make_float3(vertices[0].x, vertices[0].y, 0),
                                 make_float3(vertices[1].x, vertices[1].y, 0),
                                 make_float3(vertices[2].x, vertices[2].y, 0),
                                 &u, &v, &distance),
          "Native triangle intersection missed a witness");
  return (1.0f - u - v) * values[0] + u * values[1] + v * values[2];
}

void ActualQuadCells()
{
  Grid grid(4, 2);
  const float2 first[3] = {make_float2(.25f, .5f), make_float2(.5f, .5f),
                           make_float2(.5f, 1.0f)};
  const float2 second[3] = {first[0], first[2], make_float2(.25f, 1.0f)};
  float2 a[3], b[3];
  Require(subd_triangle_hit_uv(grid.sub, false, first, a), "Grid half lost its quad domain");
  Require(subd_triangle_hit_uv(grid.sub, false, second, b), "Other grid half lost quad domain");
  Near(a[0], zero_float2()); Near(a[1], make_float2(1, 0)); Near(a[2], one_float2());
  Near(b[0], zero_float2()); Near(b[1], one_float2()); Near(b[2], make_float2(0, 1));
  Near(Trace(make_float2(.45f, .6f), first, a), make_float2(.8f, .2f));
  Near(Trace(make_float2(.3f, .9f), second, b), make_float2(.2f, .8f));
  // Both accelerator triangles share the quad diagonal without a UV seam.
  Near(Trace(make_float2(.375f, .75f), first, a), make_float2(.5f, .5f));
  Near(Trace(make_float2(.375f, .75f), second, b), make_float2(.5f, .5f));
}

void AdaptiveTriangles()
{
  Grid grid(4, 4);
  grid.edges[0].T = 2;
  const float2 stitch[3] = {make_float2(.25f, .25f), zero_float2(), make_float2(.5f, 0)};
  float2 result[3];
  Require(!subd_triangle_hit_uv(grid.sub, false, stitch, result),
          "Unequal-edge crack stitch was mislabeled as a quad");
  Near(result[0], zero_float2()); Near(result[1], make_float2(1, 0));
  Near(result[2], make_float2(0, 1));
  Near(Trace(make_float2(.25f, .1f), stitch, result), make_float2(.3f, .3f));
  Grid unequal_strip(1, 3);
  unequal_strip.edges[3].T = 2;
  const float2 partial_cell[3] = {zero_float2(), make_float2(1, 0), make_float2(1, 1.0f / 3)};
  Require(!subd_triangle_hit_uv(unequal_strip.sub, false, partial_cell, result),
          "A missing fourth stitch vertex was invented to create a quad");
  // A regular interior cell still has a real quad despite the unequal outer edge.
  const float2 interior[3] = {make_float2(.25f, .25f), make_float2(.5f, .25f),
                              make_float2(.5f, .5f)};
  Require(subd_triangle_hit_uv(grid.sub, false, interior, result),
          "Adaptive boundary incorrectly changed an interior quad");
  grid.sub.shape = SubPatch::TRIANGLE;
  Require(!subd_triangle_hit_uv(grid.sub, false, interior, result),
          "Native triangular subpatch was mislabeled as a quad");
  Near(result[2], make_float2(0, 1));
}

void SubpatchAndWinding()
{
  Grid grid(2, 2);
  grid.sub.uvs[0] = make_float2(.25f, .5f);
  grid.sub.uvs[1] = make_float2(.75f, .5f);
  grid.sub.uvs[2] = make_float2(.75f, 1.0f);
  grid.sub.uvs[3] = make_float2(.25f, 1.0f);
  const float2 vertices[3] = {grid.sub.map_uv(make_float2(.5f, .5f)),
                              grid.sub.map_uv(make_float2(1, .5f)),
                              grid.sub.map_uv(one_float2())};
  float2 result[3];
  Require(subd_triangle_hit_uv(grid.sub, false, vertices, result),
          "Split patch did not reset to its actual diced cell");
  Near(result[0], zero_float2()); Near(result[1], make_float2(1, 0));
  Require(subd_triangle_hit_uv(grid.sub, true, vertices, result), "Reversal changed domain kind");
  Near(result[1], make_float2(0, 1)); Near(result[2], one_float2());
  grid.sub.shape = SubPatch::TRIANGLE;
  subd_triangle_hit_uv(grid.sub, true, vertices, result);
  Near(result[1], make_float2(0, 1)); Near(result[2], make_float2(1, 0));
}

void NativeKarmaDepthWitnesses()
{
  // Actual H21.0.440 Karma CPU, fixed dicing depths 0/1/2, p=1, seed=17.
  // Values are paired ray:hitP (encoded to half EXR) and ray:hituv, rather
  // than an assumed pixel-center ray. See the independent probe receipt.
  struct Witness { int depth; float2 st, uv; };
  const Witness witnesses[] = {
      {0, make_float2(.379638672f, .616699219f), make_float2(.379638672f, .616699219f)},
      {1, make_float2(.379638672f, .616699219f), make_float2(.759277344f, .233032227f)},
      {1, make_float2(.683593750f, .312011719f), make_float2(.367187500f, .624023438f)},
      {2, make_float2(.379638672f, .616699219f), make_float2(.519042969f, .466064453f)},
      {2, make_float2(.683593750f, .312011719f), make_float2(.734375000f, .248291016f)}};
  int rejected_coarse_chart = 0;
  for (const Witness &w : witnesses) {
    const int segments = 1 << w.depth;
    Grid grid(segments, segments);
    const float2 origin = make_float2(floorf(w.st.x * segments), floorf(w.st.y * segments));
    const float2 low = origin / float(segments), high = (origin + one_float2()) / float(segments);
    const float2 local = w.st * float(segments) - origin;
    float2 vertices[3] = {low, make_float2(high.x, low.y), high};
    if (local.y > local.x) {
      vertices[1] = high; vertices[2] = make_float2(low.x, high.y);
    }
    float2 values[3];
    Require(subd_triangle_hit_uv(grid.sub, false, vertices, values), "Witness is not a diced quad");
    Near(Trace(w.st, vertices, values), w.uv, .0015f);
    rejected_coarse_chart += fabsf(w.st.x - w.uv.x) > .05f || fabsf(w.st.y - w.uv.y) > .05f;
  }
  Require(rejected_coarse_chart == 4, "Native reference did not distinguish the old coarse chart");
}
} // namespace

int main()
{
  try {
    ActualQuadCells(); AdaptiveTriangles(); SubpatchAndWinding(); NativeKarmaDepthWitnesses();
    std::cout << "4 native diced FaceValue domain groups passed\n";
    return 0;
  }
  catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
  }
}
