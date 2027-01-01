/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <memory>
#include <mutex>
#include <set>
#include <span>
#include <utility>
#include <vector>

namespace HdCycles {

// Polygon boundaries, including boundary edges shared by two faces, exactly once.
// Invalid topology fails closed; subdivision diagonals are never invented.
inline bool BuildMeshCageEdges(std::span<const int> counts, std::span<const int> indices,
                               std::span<const int> holes, size_t pointCount,
                               std::vector<std::pair<int, int>> &edges)
{
  edges.clear();
  std::set<int> holeSet(holes.begin(), holes.end());
  for (int hole : holeSet) if (hole < 0 || size_t(hole) >= counts.size()) return false;
  std::set<std::pair<int, int>> unique;
  size_t offset = 0;
  for (size_t face = 0; face < counts.size(); ++face) {
    const int count = counts[face];
    if (count < 0 || size_t(count) > indices.size() - offset) return false;
    for (int corner = 0; corner < count; ++corner) {
      const int a = indices[offset + corner];
      if (a < 0 || size_t(a) >= pointCount) return false;
    }
    if (count >= 2 && !holeSet.count(int(face))) {
      for (int corner = 0; corner < count; ++corner) {
        const int a = indices[offset + corner];
        const int b = indices[offset + (corner + 1) % count];
        if (a != b) unique.emplace(std::min(a, b), std::max(a, b));
      }
    }
    offset += size_t(count);
  }
  if (offset != indices.size()) return false;
  edges.assign(unique.begin(), unique.end());
  return true;
}

struct ViewportWireframeKey {
  std::array<double, 32> camera{};
  uint64_t scene_version = 0;
  double meters_per_unit = 1.0;
  bool enabled = false;
  bool operator==(const ViewportWireframeKey &) const = default;
};

struct ViewportWireframeSnapshot {
  uint64_t revision = 0;
  bool enabled = false;
  // Homogeneous OpenGL clip coordinates. GL clips crossing/behind-camera edges.
  std::vector<std::array<float, 4>> vertices;
};

class ViewportWireframeStore {
 public:
  bool NeedsUpdate(const ViewportWireframeKey &key) const
  {
    std::lock_guard lock(mutex_);
    return !initialized_ || !(key == key_);
  }
  void Publish(const ViewportWireframeKey &key, std::vector<std::array<float, 4>> vertices)
  {
    std::lock_guard lock(mutex_);
    auto snapshot = std::make_shared<ViewportWireframeSnapshot>();
    snapshot->revision = ++revision_;
    snapshot->enabled = key.enabled;
    snapshot->vertices = std::move(vertices);
    key_ = key;
    initialized_ = true;
    snapshot_ = std::move(snapshot);
  }
  std::shared_ptr<const ViewportWireframeSnapshot> Get() const
  {
    std::lock_guard lock(mutex_);
    return snapshot_;
  }
 private:
  mutable std::mutex mutex_;
  ViewportWireframeKey key_;
  bool initialized_ = false;
  uint64_t revision_ = 0;
  std::shared_ptr<const ViewportWireframeSnapshot> snapshot_;
};

}  // namespace HdCycles
