#include "spatial_tree.h"

#include <atomic>
#include <bit>
#include <cmath>
#include <numeric>

namespace cde2::sim {
namespace {

uint32_t interleave(uint32_t bits) noexcept {
    bits = (bits | (bits << 16)) & 0x030000ffu;
    bits = (bits | (bits << 8))  & 0x0300f00fu;
    bits = (bits | (bits << 4))  & 0x030c30c3u;
    bits = (bits | (bits << 2))  & 0x09249249u;
    return bits;
}

uint32_t coordinate(double lo, double hi, double origin, double scale) noexcept {
    const double x = (std::midpoint(lo, hi) - origin) * scale;
    return x > 0.0 ? static_cast<uint32_t>(std::min(x, 1023.0)) : 0;
}

} // namespace

void SpatialBoundsColumns::set_sweeps(const EntityTable& e, size_t begin, size_t end) noexcept {
    auto axis = [&](const double* __restrict start, const double* __restrict finish,
                    double* __restrict lo, double* __restrict hi) {
        const double* __restrict radius = e.radius_m.data();
        for (size_t i = begin; i < end; ++i) {
            lo[i] = std::min(start[i], finish[i]) - radius[i];
            hi[i] = std::max(start[i], finish[i]) + radius[i];
        }
    };
    axis(e.prev_x.data(), e.x.data(), x0.data(), x1.data());
    axis(e.prev_y.data(), e.y.data(), y0.data(), y1.data());
    axis(e.prev_z.data(), e.z.data(), z0.data(), z1.data());
}

void SpatialTree::rebuild(const EntityTable& entities, ThreadPool& pool) {
    const size_t n = entities.count();
    const bool resized = active_.size() != n;
    active_.resize(n);
    slots.resize(n);
    covers_.resize(n);
    blocks_.resize((n + block_size - 1) / block_size);
    pool.parallel_for(n, block_size, [&](uint32_t, size_t begin, size_t end) {
        slots.set_sweeps(entities, begin, end);
        bool changed = false;
        bool escaped = false;
        for (size_t i = begin; i < end; ++i) {
            const bool active = (entities.flags[i] & kFlagActive) != 0;
            changed |= active != active_[i];
            active_[i] = active;
            const bool outside = (slots.x0[i] < covers_.x0[i]) | (slots.x1[i] > covers_.x1[i])
                               | (slots.y0[i] < covers_.y0[i]) | (slots.y1[i] > covers_.y1[i])
                               | (slots.z0[i] < covers_.z0[i]) | (slots.z1[i] > covers_.z1[i]);
            escaped |= active & outside;
        }
        blocks_[begin / block_size].changed = changed;
        blocks_[begin / block_size].escaped = escaped;
    });
    const bool unchanged = !resized && std::none_of(blocks_.begin(), blocks_.end(),
                                                     [](const Block& b) { return b.changed; });
    if (unchanged) {
        const bool covered = std::none_of(blocks_.begin(), blocks_.end(), [](const Block& b) { return b.escaped; });
        if (covered || refit(pool, false)) return;
    }

    pool.parallel_for(n, block_size, [&](uint32_t, size_t begin, size_t end) {
        Block& b = blocks_[begin / block_size];
        b.extent = SpatialBounds::empty();
        b.count = 0;
        for (size_t i = begin; i < end; ++i) {
            if (active_[i]) {
                b.extent.include(slots.get(i));
                ++b.count;
            }
        }
    });
    uint32_t count = 0;
    SpatialBounds scene = SpatialBounds::empty();
    for (auto& b : blocks_) {
        b.offset = count;
        count += b.count;
        scene.include(b.extent);
    }
    keys_.resize(count);
    if (!count) return;

    const Vec3d extent = scene.hi - scene.lo;
    auto scale = [](double d) { return d > 0.0 ? 1024.0 / d : 0.0; };
    const Vec3d inv{scale(extent.x), scale(extent.y), scale(extent.z)};
    pool.parallel_for(n, block_size, [&](uint32_t, size_t begin, size_t end) {
        size_t k = blocks_[begin / block_size].offset;
        for (size_t i = begin; i < end; ++i) {
            if (!active_[i]) continue;
            const auto b = slots.get(i);
            const uint32_t x = coordinate(b.lo.x, b.hi.x, scene.lo.x, inv.x);
            const uint32_t y = coordinate(b.lo.y, b.hi.y, scene.lo.y, inv.y);
            const uint32_t z = coordinate(b.lo.z, b.hi.z, scene.lo.z, inv.z);
            const uint32_t morton = interleave(x) | (interleave(y) << 1) | (interleave(z) << 2);
            keys_[k++] = (uint64_t{morton} << 32) | static_cast<uint32_t>(i);
        }
    });
    sort_morton(pool);
    build_topology(pool);
    refit_slack_ = extent * (0.25 / std::cbrt(double(count)));
    refit(pool, true);
}

void SpatialTree::sort_morton(ThreadPool& pool) {
    const size_t n = count();
    if (n < 2) return;
    scratch_.resize(n);
    hist_.resize((n + block_size - 1) / block_size);
    // Compaction already orders the four low (dense slot) bytes. Stable LSD passes
    // on the remaining bytes order the entire 64-bit key, including identical Morton codes.
    for (unsigned shift = 32; shift < 64; shift += 8) {
        pool.parallel_for(n, block_size, [&](uint32_t, size_t begin, size_t end) {
            auto& h = hist_[begin / block_size].digit;
            h.fill(0);
            for (size_t i = begin; i < end; ++i) ++h[(keys_[i] >> shift) & 255];
        });
        std::array<uint32_t,256> totals{}, offset{};
        for (const auto& h : hist_)
            for (unsigned d = 0; d < 256; ++d) totals[d] += h.digit[d];
        std::exclusive_scan(totals.begin(), totals.end(), offset.begin(), uint32_t{0});
        for (auto& h : hist_) {
            for (unsigned d = 0; d < 256; ++d) {
                const uint32_t size = h.digit[d];
                h.digit[d] = offset[d];
                offset[d] += size;
            }
        }
        pool.parallel_for(n, block_size, [&](uint32_t, size_t begin, size_t end) {
            auto& next = hist_[begin / block_size].digit;
            for (size_t i = begin; i < end; ++i) {
                const uint64_t key = keys_[i];
                scratch_[next[(key >> shift) & 255]++] = key;
            }
        });
        keys_.swap(scratch_);
    }
}

void SpatialTree::build_topology(ThreadPool& pool) {
    const int64_t leaves = (count() + leaf_size - 1) / leaf_size;
    internal_count_ = static_cast<uint32_t>(leaves - 1);
    const size_t total = internal_count_ + leaves;
    nodes_.resize(total);
    refit_limits_.resize(leaves);
    left_.resize(internal_count_);
    right_.resize(internal_count_);
    arrivals_.resize(internal_count_);
    parent_.resize(total);
    end_rank_.resize(total);
    auto prefix = [&](int64_t a, int64_t b) {
        if (b < 0 || b >= leaves) return -1;
        return std::countl_zero(keys_[a*leaf_size] ^ keys_[b*leaf_size]);
    };
    // Each Karras radix node independently finds its range, then its two children.
    pool.parallel_for(internal_count_, 64, [&](uint32_t, size_t begin, size_t end) {
        for (int64_t i = begin; i < static_cast<int64_t>(end); ++i) {
            const int dir = prefix(i, i+1) > prefix(i, i-1) ? 1 : -1;
            const int boundary = prefix(i, i-dir);
            int64_t bound = 2, length = 0;
            while (prefix(i, i+dir*bound) > boundary) bound *= 2;
            for (int64_t bit = bound/2; bit; bit /= 2) {
                if (prefix(i, i+dir*(length+bit)) > boundary) length += bit;
            }
            const int64_t other = i + dir*length;
            const int64_t first = std::min(i, other), last = std::max(i, other);
            const int shared = prefix(first, last);
            int64_t split = first;
            for (int64_t bit = std::bit_floor(static_cast<uint64_t>(length)); bit; bit /= 2) {
                if (split+bit < last && prefix(first, split+bit) > shared) split += bit;
            }
            const uint32_t left = split == first ? internal_count_ + split : split;
            const uint32_t right = split+1 == last ? internal_count_ + last : split+1;
            left_[i] = left;
            right_[i] = right;
            parent_[left] = parent_[right] = static_cast<uint32_t>(i);
            end_rank_[i] = static_cast<uint32_t>(std::min<size_t>((last+1)*leaf_size, count()));
        }
    });
}

bool SpatialTree::refit(ThreadPool& pool, bool new_topology) {
    std::fill(arrivals_.begin(), arrivals_.end(), 0);
    std::atomic<bool> escaped{false};
    pool.parallel_for(size_t(internal_count_) + 1, 32, [&](uint32_t, size_t begin, size_t end) {
        bool outside = false;
        for (size_t group = begin; group < end; ++group) {
            uint32_t node = internal_count_ + group;
            const size_t first = group * leaf_size, last = std::min(first + leaf_size, count());
            auto box = slots.get(slot(first));
            Vec3d span = box.hi - box.lo;
            for (size_t i = first+1; i < last; ++i) {
                const auto member = slots.get(slot(i));
                const auto width = member.hi - member.lo;
                span = {std::max(span.x, width.x), std::max(span.y, width.y), std::max(span.z, width.z)};
                box.include(member);
            }
            if (new_topology) {
                refit_limits_.set(group, {box.lo - refit_slack_, box.hi + refit_slack_});
                end_rank_[node] = static_cast<uint32_t>(last);
            } else {
                const auto limit = refit_limits_.get(group);
                outside |= box.lo.x < limit.lo.x || box.lo.y < limit.lo.y || box.lo.z < limit.lo.z
                        || box.hi.x > limit.hi.x || box.hi.y > limit.hi.y || box.hi.z > limit.hi.z;
            }
            // Cache a conservative leaf for coherent frames. Limit padding both by local
            // sweep widths and by scene spacing so a distant outlier cannot inflate every leaf.
            const Vec3d pad{std::min(4*span.x, refit_slack_.x/8),
                            std::min(4*span.y, refit_slack_.y/8),
                            std::min(4*span.z, refit_slack_.z/8)};
            box = {box.lo - pad, box.hi + pad};
            for (size_t i = first; i < last; ++i) covers_.set(slot(i), box);
            nodes_.set(node, box);
            while (node) {
                node = parent_[node];
                // Publish the child's six columns. Only the second sibling reads them.
                if (std::atomic_ref(arrivals_[node]).fetch_add(1, std::memory_order_acq_rel) == 0) break;
                box = nodes_.get(left_[node]);
                box.include(nodes_.get(right_[node]));
                nodes_.set(node, box);
            }
        }
        if (outside) escaped.store(true, std::memory_order_relaxed);
    });
    return !escaped.load(std::memory_order_relaxed);
}

} // namespace cde2::sim
