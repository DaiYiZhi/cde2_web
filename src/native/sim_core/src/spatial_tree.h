#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <vector>

#include "cde2_sim/entity_table.h"
#include "cde2_sim/thread_pool.h"

namespace cde2::sim {

struct SpatialBounds {
    Vec3d lo, hi;
    static SpatialBounds empty() noexcept {
        constexpr double inf = std::numeric_limits<double>::infinity();
        return {{inf, inf, inf}, {-inf, -inf, -inf}};
    }
    void include(SpatialBounds b) noexcept {
        lo = {std::min(lo.x, b.lo.x), std::min(lo.y, b.lo.y), std::min(lo.z, b.lo.z)};
        hi = {std::max(hi.x, b.hi.x), std::max(hi.y, b.hi.y), std::max(hi.z, b.hi.z)};
    }
    static SpatialBounds swept(Vec3d a, Vec3d b, double r) noexcept {
        return {{std::min(a.x,b.x)-r, std::min(a.y,b.y)-r, std::min(a.z,b.z)-r},
                {std::max(a.x,b.x)+r, std::max(a.y,b.y)+r, std::max(a.z,b.z)+r}};
    }
    bool overlaps(SpatialBounds b) const noexcept {
        return lo.x <= b.hi.x && hi.x >= b.lo.x && lo.y <= b.hi.y && hi.y >= b.lo.y
            && lo.z <= b.hi.z && hi.z >= b.lo.z;
    }
};

struct SpatialBoundsColumns {
    std::vector<double> x0, y0, z0, x1, y1, z1;
    void resize(size_t n) {
        x0.resize(n); y0.resize(n); z0.resize(n);
        x1.resize(n); y1.resize(n); z1.resize(n);
    }
    void set_sweeps(const EntityTable& e, size_t begin, size_t end) noexcept;
    SpatialBounds get(size_t i) const noexcept {
        return {{x0[i],y0[i],z0[i]}, {x1[i],y1[i],z1[i]}};
    }
    void set(size_t i, SpatialBounds b) noexcept {
        x0[i] = b.lo.x; y0[i] = b.lo.y; z0[i] = b.lo.z;
        x1[i] = b.hi.x; y1[i] = b.hi.y; z1[i] = b.hi.z;
    }
};

class SpatialTree {
public:
    void rebuild(const EntityTable& entities, ThreadPool& pool);
    size_t count() const noexcept { return keys_.size(); }
    uint32_t slot(size_t rank) const noexcept { return static_cast<uint32_t>(keys_[rank]); }
    SpatialBoundsColumns slots;

    // Each edge consumes a bit of the strictly ordered 62-bit (Morton, dense slot) key.
    // Grouping adjacent keys into leaves can only reduce that depth.
    template<class Intersects, class Visit>
    void traverse(uint32_t first_rank, const Intersects& intersects, const Visit& visit) const {
        if (first_rank >= count()) return;
        uint32_t stack[96];
        unsigned top = 0;
        stack[top++] = 0;
        while (top) {
            const uint32_t n = stack[--top];
            if (end_rank_[n] <= first_rank || !intersects(nodes_.get(n))) continue;
            if (n >= internal_count_) {
                const uint32_t begin = std::max(first_rank, (n - internal_count_) * leaf_size);
                for (uint32_t i = begin; i < end_rank_[n]; ++i) visit(slot(i));
            } else {
                stack[top++] = right_[n];
                stack[top++] = left_[n];
            }
        }
    }

private:
    static constexpr uint32_t leaf_size = 16;
    static constexpr size_t block_size = 256;
    struct Block {
        SpatialBounds extent;
        uint32_t count, offset;
        bool changed, escaped;
    };
    struct alignas(kCacheLineBytes) Histogram { std::array<uint32_t,256> digit; };
    std::vector<Block> blocks_;
    std::vector<Histogram> hist_;
    std::vector<uint64_t> keys_, scratch_;
    std::vector<uint8_t> active_;
    SpatialBoundsColumns nodes_;
    // Each dense slot caches the leaf covering it, for a contiguous containment test.
    // Queries test exact current slot bounds before the continuous intersection.
    SpatialBoundsColumns covers_;
    // Crossing these larger limits triggers a new Morton sort.
    SpatialBoundsColumns refit_limits_;
    Vec3d refit_slack_{};
    std::vector<uint32_t> left_, right_, parent_, end_rank_, arrivals_;
    uint32_t internal_count_ = 0;

    void sort_morton(ThreadPool& pool);
    void build_topology(ThreadPool& pool);
    bool refit(ThreadPool& pool, bool new_topology);
};

} // namespace cde2::sim
