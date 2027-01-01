/* SPDX-FileCopyrightText: 2026 Blender Foundation
 * SPDX-License-Identifier: Apache-2.0 */

#include "scene/attribute.h"
#include "scene/mesh.h"
#include "subd/dice.h"
#include "util/math_intersect.h"

#include <cmath>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <vector>

namespace {
using namespace ccl;

void Require(const bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}

void Near(const float2 actual, const float2 expected, const float epsilon = 2e-4f)
{
  if (fabsf(actual.x - expected.x) >= epsilon || fabsf(actual.y - expected.y) >= epsilon) {
    std::cerr << "actual=(" << actual.x << ',' << actual.y << ") expected=("
              << expected.x << ',' << expected.y << ")\n";
  }
  Require(fabsf(actual.x - expected.x) < epsilon && fabsf(actual.y - expected.y) < epsilon,
          "Diced Mesh corner interpolation disagrees with its actual primitive domain");
}

std::unique_ptr<Mesh> Dice(const std::vector<float3> &points, const float rate, const bool reversed)
{
  auto mesh = std::make_unique<Mesh>();
  mesh->set_subdivision_type(Mesh::SUBDIVISION_CATMULL_CLARK);
  mesh->set_subdivision_boundary_interpolation(Mesh::SUBDIVISION_BOUNDARY_EDGE_AND_CORNER);
  mesh->resize_mesh(int(points.size()), 0);
  mesh->resize_subd_faces(1, int(points.size()));
  mesh->get_subd_start_corner()[0] = 0;
  mesh->get_subd_num_corners()[0] = int(points.size());
  mesh->get_subd_shader()[0] = 0;
  mesh->get_subd_smooth()[0] = true;
  mesh->get_subd_ptex_offset()[0] = 0;
  auto *subd_position = mesh->subd_attributes.add(ATTR_STD_POSITION)->data_for_write<packed_float3>();
  for (int i = 0; i < int(points.size()); ++i) {
    mesh->get_position_for_write()[i] = points[i];
    subd_position[i] = points[i];
    mesh->get_subd_face_corners()[i] = i;
  }
  mesh->subd_corners_reversed = reversed;
  mesh->attributes.add(ustring("hdcycles:hituv"), TypeFloat2, ATTR_ELEMENT_CORNER);
  SubdParams params(mesh.get(), true);
  params.dicing_rate = rate;
  params.max_level = 8;
  // This invokes production OpenSubdiv, DiagSplit, interpolation and EdgeDice.
  mesh->tessellate(params);
  Require(mesh->num_triangles() > 0, "Production Mesh tessellation produced no triangles");
  return mesh;
}

struct Hit {
  float2 uv, barycentric;
  int triangle = -1;
};

bool TriangleBasis(const float2 *values)
{
  return len(values[0]) < 1e-6f && len(values[1] - make_float2(1, 0)) < 1e-6f &&
         len(values[2] - make_float2(0, 1)) < 1e-6f;
}

Hit Trace(const Mesh &mesh, const float2 point)
{
  const auto *positions = mesh.get_position();
  const auto &triangles = mesh.get_triangles();
  const auto *values = mesh.attributes.find(ustring("hdcycles:hituv"))->data<float2>();
  for (int t = 0; t < int(mesh.num_triangles()); ++t) {
    float u, v, distance;
    if (ray_triangle_intersect(make_float3(point.x, point.y, 1), make_float3(0, 0, -1),
                               0, 2, positions[triangles[t * 3]], positions[triangles[t * 3 + 1]],
                               positions[triangles[t * 3 + 2]], &u, &v, &distance))
    {
      return {(1 - u - v) * values[t * 3] + u * values[t * 3 + 1] + v * values[t * 3 + 2],
              make_float2(u, v), t};
    }
  }
  throw std::runtime_error("Actual diced Mesh ray missed an interior witness");
}

void ActualQuadMesh()
{
  const std::vector<float3> square = {make_float3(-1, -1, 0), make_float3(1, -1, 0),
                                    make_float3(1, 1, 0), make_float3(-1, 1, 0)};
  std::vector<int> counts;
  int quad_domains = 0, triangle_domains = 0;
  for (const float rate : {1.0f, .5f, .25f}) {
    const auto mesh = Dice(square, rate, false);
    const auto reversed = Dice(square, rate, true);
    counts.push_back(int(mesh->num_triangles()));
    int witnesses = 0;
    for (const auto point : {make_float2(-.737f, -.613f), make_float2(-.617f, .431f),
                             make_float2(.137f, -.319f), make_float2(.681f, .719f)})
    {
      const Hit hit = Trace(*mesh, point);
      const auto &triangles = mesh->get_triangles();
      const auto *positions = mesh->get_position();
      float2 low = make_float2(2, 2), high = make_float2(-2, -2);
      for (int corner = 0; corner < 3; ++corner) {
        const float3 p = positions[triangles[hit.triangle * 3 + corner]];
        low = min(low, make_float2(p.x, p.y)); high = max(high, make_float2(p.x, p.y));
      }
      const auto *values = mesh->attributes.find(ustring("hdcycles:hituv"))->data<float2>();
      // Actual adaptive stitches retain native triangle barycentrics. Only a real grid
      // quad uses its geometric cell bounds; this test does not invent a fourth vertex.
      const bool triangle = TriangleBasis(values + hit.triangle * 3);
      const float2 expected = triangle ? hit.barycentric : (point - low) / (high - low);
      Near(hit.uv, expected);
      Near(Trace(*reversed, point).uv, make_float2(expected.y, expected.x));
      const float2 coarse = (point + one_float2()) * .5f;
      Require(len(hit.uv - coarse) > .02f, "Global coarse/Ptex chart silently replaced local hit UV");
      ++witnesses;
    }
    std::cout << "actual_cc_square rate=" << rate << " triangles=" << mesh->num_triangles()
              << " ray_witnesses=" << witnesses << '\n';
    // Inspect all actual stored domains too, including fine grid cells between the ray witnesses.
    const auto *values = mesh->attributes.find(ustring("hdcycles:hituv"))->data<float2>();
    for (int t = 0; t < int(mesh->num_triangles()); ++t) {
      triangle_domains += TriangleBasis(values + t * 3);
      quad_domains += !TriangleBasis(values + t * 3);
    }
  }
  Require(counts[0] < counts[1] && counts[1] < counts[2],
          "Dicing rate did not change the actual Mesh tessellation");
  Require(quad_domains > 0 && triangle_domains > 0, "Both real grid and stitch domains must execute");
  std::cout << "actual_cc_domains noncanonical_quad_halves=" << quad_domains
            << " canonical_triangle_bases=" << triangle_domains << '\n';
}

void ActualNgonMeshes()
{
  for (const int corners : {3, 5}) {
    std::vector<float3> points;
    for (int i = 0; i < corners; ++i) {
      const float angle = -.75f * float(M_PI) + i * 2 * float(M_PI) / corners;
      points.push_back(make_float3(1.25f * cosf(angle), 1.25f * sinf(angle), 0));
    }
    const auto coarse = Dice(points, .7f, false);
    const auto fine = Dice(points, .19f, false);
    Require(fine->num_triangles() > coarse->num_triangles(), "N-gon dicing did not refine geometry");
    int changed = 0;
    for (const auto point : {make_float2(.013f, -.019f), make_float2(.171f, .083f),
                             make_float2(-.127f, .109f)})
    {
      const auto a = Trace(*coarse, point), b = Trace(*fine, point);
      Require(a.uv.x >= 0 && a.uv.y >= 0 && a.uv.x <= 1 && a.uv.y <= 1,
              "N-gon coarse primitive UV is outside its actual local domain");
      Require(b.uv.x >= 0 && b.uv.y >= 0 && b.uv.x <= 1 && b.uv.y <= 1,
              "N-gon fine primitive UV is outside its actual local domain");
      changed += len(a.uv - b.uv) > .02f;
    }
    Require(changed >= 2, "N-gon hit UV retained a coarse chart when actual dicing changed");
    std::cout << "actual_cc_ngon corners=" << corners << " coarse_triangles="
              << coarse->num_triangles() << " fine_triangles=" << fine->num_triangles()
              << " changed_witnesses=" << changed << '\n';
  }
}
} // namespace

int main()
{
  try {
    ActualQuadMesh(); ActualNgonMeshes();
    std::cout << "2 actual OpenSubdiv/DiagSplit/EdgeDice/Mesh domain groups passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
