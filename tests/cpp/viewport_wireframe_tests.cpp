/* SPDX-License-Identifier: Apache-2.0 */
#include "viewport_wireframe.h"
#include <iostream>
#include <stdexcept>

namespace {
void Require(bool condition, const char *message)
{
  if (!condition) throw std::runtime_error(message);
}
void TestAuthoredEdges()
{
  std::vector<std::pair<int, int>> edges;
  const int quad[] = {4};
  const int corners[] = {0, 1, 2, 3};
  Require(HdCycles::BuildMeshCageEdges(quad, corners, {}, 4, edges), "quad valid");
  Require(edges.size() == 4, "quad has four cage edges, no tessellation diagonal");
  const int triangles[] = {3, 3};
  const int shared[] = {0, 1, 2, 2, 1, 3};
  Require(HdCycles::BuildMeshCageEdges(triangles, shared, {}, 4, edges) && edges.size() == 5,
          "shared edge emitted once");
  const int hole[] = {1};
  Require(HdCycles::BuildMeshCageEdges(triangles, shared, hole, 4, edges) && edges.size() == 3,
          "hole face excluded");
  Require(!HdCycles::BuildMeshCageEdges(quad, corners, {}, 3, edges) && edges.empty(),
          "invalid point index fails closed");
  Require(!HdCycles::BuildMeshCageEdges(triangles, corners, {}, 4, edges) && edges.empty(),
          "truncated topology fails closed");
  const int negative[] = {-1};
  Require(!HdCycles::BuildMeshCageEdges(negative, {}, {}, 4, edges), "negative count rejected");
  Require(!HdCycles::BuildMeshCageEdges(quad, corners, negative, 4, edges), "invalid hole rejected");
}
void TestPublication()
{
  HdCycles::ViewportWireframeStore store;
  HdCycles::ViewportWireframeKey key;
  key.enabled = true;
  Require(store.NeedsUpdate(key) && !store.Get(), "initial publication required");
  store.Publish(key, {{0, 0, 0, 1}, {1, 0, 0, 1}});
  const auto first = store.Get();
  Require(first->enabled && first->vertices.size() == 2 && !store.NeedsUpdate(key), "immutable snapshot");
  ++key.scene_version;
  Require(store.NeedsUpdate(key), "geometry edits invalidate");
  store.Publish(key, {});
  key.camera[12] = 3;
  Require(store.NeedsUpdate(key), "camera edits invalidate");
  key.enabled = false;
  store.Publish(key, {});
  Require(!store.Get()->enabled && store.Get()->revision > first->revision,
          "disable publishes new revision to erase old overlay");
  Require(first->enabled && first->vertices.size() == 2, "readers retain stable old snapshot");
}
}
int main()
{
  try {
    TestAuthoredEdges();
    TestPublication();
    std::cout << "Viewport wireframe topology/publication tests passed\n";
    return 0;
  }
  catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}
