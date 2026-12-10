#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <numeric>
#include <vector>

namespace cde2_encounter {

using std::size_t;
using Point = std::array<double, 3>;

struct SpherePath {
    double radius;
    Point start, end;
};

// Scratch is private to the query process and its capacity is reused across frames.
class BroadPhase {
    struct Box {
        Point low, high;
    };
    struct Sweep {
        std::vector<Box> boxes;
        std::vector<uint32_t> order;
        unsigned axis = 0;
        uint64_t overlaps = 0;
    };

    Sweep world, moving;
    std::vector<uint32_t> starts;
    std::vector<double> values;

    void prepare(Sweep &sweep, const std::vector<SpherePath> &bodies, const Point *drift) {
        const double inf = std::numeric_limits<double>::infinity();
        sweep.boxes.resize(bodies.size());
        for (size_t i = 0; i < bodies.size(); ++i) {
            const auto &body = bodies[i];
            // Allow for rounding in the relative-position subtraction and the
            // sum of radii, including cancellation at the world-box boundary.
            const double ulp = std::nextafter(body.radius, inf) - body.radius;
            const double margin = body.radius + 4 * ulp;
            for (unsigned d = 0; d < 3; ++d) {
                double lo = body.end[d], hi = lo;
                if (drift) {
                    const double shifted = body.end[d] - (*drift)[d];
                    lo = std::nextafter(shifted, -inf);
                    hi = std::nextafter(shifted, inf);
                }
                sweep.boxes[i].low[d] = std::nextafter(std::min(body.start[d], lo) - margin, -inf);
                sweep.boxes[i].high[d] = std::nextafter(std::max(body.start[d], hi) + margin, inf);
            }
        }

        sweep.overlaps = std::numeric_limits<uint64_t>::max();
        starts.resize(bodies.size());
        values.resize(bodies.size());
        std::iota(starts.begin(), starts.end(), uint32_t(0));
        for (unsigned d = 0; d < 3; ++d) {
            std::sort(starts.begin(), starts.end(), [&](uint32_t a, uint32_t b) {
                return sweep.boxes[a].low[d] < sweep.boxes[b].low[d];
            });
            for (size_t i = 0; i < bodies.size(); ++i)
                values[i] = sweep.boxes[i].high[d];
            std::sort(values.begin(), values.end());
            size_t expired = 0;
            uint64_t overlaps = 0;
            for (size_t i = 0; i < starts.size(); ++i) {
                // An endpoint equal to the next start is still a candidate.
                while (expired < i && values[expired] < sweep.boxes[starts[i]].low[d])
                    ++expired;
                overlaps += i - expired;
                if (overlaps >= sweep.overlaps) break;
            }
            if (overlaps < sweep.overlaps) {
                sweep.axis = d;
                sweep.overlaps = overlaps;
                if (overlaps == 0) return;
                sweep.order = starts;
            }
        }
    }

public:
    template<class Visit, class Progress>
    uint64_t visit_candidates(const std::vector<SpherePath> &bodies, Visit visit, Progress progress) {
        const size_t count = bodies.size();
        if (count < 2) return 0;
        const uint64_t pairs = uint64_t(count) * (count - 1) / 2;
        prepare(world, bodies, nullptr);
        const Sweep *best = &world;
        if (world.overlaps > pairs / 2) {
            // A translation shared by every linear sweep preserves every
            // relative path. Median displacement follows a convoy despite outliers.
            Point drift{};
            for (unsigned d = 0; d < 3; ++d) {
                for (size_t i = 0; i < count; ++i)
                    values[i] = bodies[i].end[d] - bodies[i].start[d];
                auto median = values.begin() + (count - 1) / 2;
                std::nth_element(values.begin(), median, values.end());
                drift[d] = *median;
            }
            if ((drift[0] != 0 || drift[1] != 0 || drift[2] != 0) &&
                std::all_of(drift.begin(), drift.end(), [](double x) { return std::isfinite(x); })) {
                prepare(moving, bodies, &drift);
                if (moving.overlaps < world.overlaps) best = &moving;
            }
        }
        if (best->overlaps == 0) return 0;
        uint32_t comparisons = 0;
        auto poll_progress = [&] { if ((++comparisons & 4095u) == 0) progress(); };
        if (best->overlaps == pairs) {
            for (uint32_t a = 0; a < count; ++a)
                for (uint32_t b = a + 1; b < count; ++b) {
                    poll_progress();
                    visit(a, b);
                }
            return pairs;
        }
        const unsigned axis = best->axis, u = (axis + 1) % 3, v = (axis + 2) % 3;
        uint64_t candidates = 0;
        for (size_t i = 0; i < count; ++i) {
            const auto first = best->order[i];
            const auto &a = best->boxes[first];
            for (size_t j = i + 1; j < count; ++j) {
                poll_progress();
                const auto second = best->order[j];
                const auto &b = best->boxes[second];
                if (b.low[axis] > a.high[axis]) break;
                if (a.high[u] < b.low[u] || b.high[u] < a.low[u] ||
                    a.high[v] < b.low[v] || b.high[v] < a.low[v]) continue;
                // Jolt casts A relative to B. Preserve original roster orientation.
                visit(std::min(first, second), std::max(first, second));
                ++candidates;
            }
        }
        return candidates;
    }
};

} // namespace cde2_encounter
