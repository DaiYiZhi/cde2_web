#include "cde2_sim/spatial_query.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>

namespace cde2::sim {

SweptCpaResult swept_sphere_cpa_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    double combined_radius_m) noexcept {
    SweptCpaResult res{};
    const Vec3d d = rel_end_m - rel_start_m;
    const double d2 = d.norm_sq();
    const double r = std::max(0.0, combined_radius_m);
    const double r2 = r * r;

    if (d2 <= 1e-30) {
        res.fraction = 0.0;
        res.min_dist_sq = rel_start_m.norm_sq();
        res.entry_fraction = (res.min_dist_sq <= r2) ? 0.0 : -1.0;
        return res;
    }

    const double b = rel_start_m.dot(d);
    const double u_cpa = std::clamp(-b / d2, 0.0, 1.0);
    const Vec3d p_cpa = rel_start_m + d * u_cpa;
    res.fraction = u_cpa;
    res.min_dist_sq = p_cpa.norm_sq();

    const double c = rel_start_m.norm_sq() - r2;
    if (c <= 0.0) {
        res.entry_fraction = 0.0;
        return res;
    }
    if (res.min_dist_sq > r2) {
        res.entry_fraction = -1.0;
        return res;
    }

    // Exact FP64 quadratic root for first entry: d2*u^2 + 2*b*u + c = 0.
    const double disc = std::max(0.0, b * b - d2 * c);
    const double u_entry = (-b - std::sqrt(disc)) / d2;
    res.entry_fraction = std::clamp(u_entry, 0.0, 1.0);
    return res;
}

void SpatialIndex::rebuild(const EntityTable& entities, ThreadPool& pool) {
    const size_t n = entities.count();
    boxes_.resize(n);
    sorted_order_.resize(n);
    if (n == 0) return;

    pool.parallel_for(n, 256, [&](uint32_t /*w*/, size_t begin, size_t end) {
        for (size_t i = begin; i < end; ++i) {
            const double r = entities.radius_m[i];
            const double x0 = entities.prev_x[i], x1 = entities.x[i];
            const double y0 = entities.prev_y[i], y1 = entities.y[i];
            const double z0 = entities.prev_z[i], z1 = entities.z[i];
            boxes_[i] = SweptBox{
                std::min(x0, x1) - r,
                std::min(y0, y1) - r,
                std::min(z0, z1) - r,
                std::max(x0, x1) + r,
                std::max(y0, y1) + r,
                std::max(z0, z1) + r,
                static_cast<uint32_t>(i),
            };
            sorted_order_[i] = static_cast<uint32_t>(i);
        }
    });

    // Pick axis with largest center spread for skeleton SAP; Phase 3 upgrades to velocity-clustered LBVH.
    double min_p[3] = {boxes_[0].lo_x, boxes_[0].lo_y, boxes_[0].lo_z};
    double max_p[3] = {boxes_[0].hi_x, boxes_[0].hi_y, boxes_[0].hi_z};
    for (size_t i = 1; i < n; ++i) {
        min_p[0] = std::min(min_p[0], boxes_[i].lo_x);
        min_p[1] = std::min(min_p[1], boxes_[i].lo_y);
        min_p[2] = std::min(min_p[2], boxes_[i].lo_z);
        max_p[0] = std::max(max_p[0], boxes_[i].hi_x);
        max_p[1] = std::max(max_p[1], boxes_[i].hi_y);
        max_p[2] = std::max(max_p[2], boxes_[i].hi_z);
    }
    const double sp[3] = {max_p[0] - min_p[0], max_p[1] - min_p[1], max_p[2] - min_p[2]};
    sweep_axis_ = (sp[1] > sp[0]) ? 1u : 0u;
    if (sp[2] > sp[sweep_axis_]) sweep_axis_ = 2u;

    auto lo_axis = [&](const SweptBox& b) noexcept {
        return sweep_axis_ == 0 ? b.lo_x : (sweep_axis_ == 1 ? b.lo_y : b.lo_z);
    };
    std::sort(sorted_order_.begin(), sorted_order_.end(), [&](uint32_t a, uint32_t b) {
        return lo_axis(boxes_[a]) < lo_axis(boxes_[b]);
    });
}

void SpatialIndex::query_salvos(
    const EntityTable& entities,
    const SalvoArcQuery* salvos,
    size_t salvo_count,
    double t_start,
    double t_end,
    ThreadPool& pool,
    std::vector<SalvoEncounter>& out) const {
    out.clear();
    if (!salvos || salvo_count == 0 || boxes_.empty()) return;

    const double dt = t_end - t_start;
    const uint32_t lanes = pool.thread_count();
    std::vector<std::vector<SalvoEncounter>> local(lanes);

    auto axis_lo = [&](const SweptBox& b) noexcept {
        return sweep_axis_ == 0 ? b.lo_x : (sweep_axis_ == 1 ? b.lo_y : b.lo_z);
    };

    pool.parallel_for(salvo_count, 8, [&](uint32_t worker_idx, size_t begin, size_t end) {
        auto& hits = local[worker_idx];
        for (size_t s = begin; s < end; ++s) {
            const auto& q = salvos[s];
            const double max_r = std::max(q.start_dispersion_radius_m, q.end_dispersion_radius_m);
            const double q_lo[3] = {
                std::min(q.start_pos_m.x, q.end_pos_m.x) - max_r,
                std::min(q.start_pos_m.y, q.end_pos_m.y) - max_r,
                std::min(q.start_pos_m.z, q.end_pos_m.z) - max_r,
            };
            const double q_hi[3] = {
                std::max(q.start_pos_m.x, q.end_pos_m.x) + max_r,
                std::max(q.start_pos_m.y, q.end_pos_m.y) + max_r,
                std::max(q.start_pos_m.z, q.end_pos_m.z) + max_r,
            };
            const Vec3d salvo_vel = dt > 0.0 ? (q.end_pos_m - q.start_pos_m) * (1.0 / dt) : Vec3d{};

            // Upper bound along sweep axis prunes entities strictly beyond salvo hi.
            const double limit_hi = q_hi[sweep_axis_];
            for (size_t k = 0; k < sorted_order_.size(); ++k) {
                const auto& b = boxes_[sorted_order_[k]];
                if (axis_lo(b) > limit_hi) break;
                if (b.hi_x < q_lo[0] || b.lo_x > q_hi[0] ||
                    b.hi_y < q_lo[1] || b.lo_y > q_hi[1] ||
                    b.hi_z < q_lo[2] || b.lo_z > q_hi[2]) {
                    continue;
                }
                const uint32_t idx = b.dense_slot;
                if ((entities.flags[idx] & (kFlagActive | kFlagTargetable)) != (kFlagActive | kFlagTargetable)) {
                    continue;
                }
                if (q.target_faction_mask != 0u && q.target_faction_mask != 0xFFFFFFFFu) {
                    const uint32_t fbit = 1u << (entities.faction_id[idx] & 31u);
                    if ((q.target_faction_mask & fbit) == 0u) continue;
                }

                const Vec3d p0{entities.prev_x[idx], entities.prev_y[idx], entities.prev_z[idx]};
                const Vec3d p1{entities.x[idx], entities.y[idx], entities.z[idx]};
                const Vec3d rel0 = p0 - q.start_pos_m;
                const Vec3d rel1 = p1 - q.end_pos_m;
                const double combined_max = max_r + entities.radius_m[idx];
                const SweptCpaResult cpa = swept_sphere_cpa_fp64(rel0, rel1, combined_max);
                const double cone_at_cpa =
                    q.start_dispersion_radius_m + (q.end_dispersion_radius_m - q.start_dispersion_radius_m) * cpa.fraction;
                const double miss_m = std::sqrt(cpa.min_dist_sq);
                if (miss_m <= cone_at_cpa + entities.radius_m[idx]) {
                    const Vec3d rel_at_cpa = rel0 + (rel1 - rel0) * cpa.fraction;
                    const Vec3d target_vel{entities.vx[idx], entities.vy[idx], entities.vz[idx]};
                    hits.push_back(SalvoEncounter{
                        .salvo_id = q.salvo_id,
                        .target = entities.dense_entity[idx],
                        .t_cpa_s = t_start + cpa.fraction * dt,
                        .fraction = cpa.fraction,
                        .miss_distance_m = miss_m,
                        .cone_radius_m = cone_at_cpa,
                        .target_radius_m = entities.radius_m[idx],
                        .rel_pos_m = rel_at_cpa,
                        .rel_vel_m_s = salvo_vel - target_vel,
                        .target_accel_m_s2 = {entities.ax[idx], entities.ay[idx], entities.az[idx]},
                    });
                }
            }
        }
    });

    for (auto& batch : local) {
        out.insert(out.end(), batch.begin(), batch.end());
    }
    std::sort(out.begin(), out.end(), [](const SalvoEncounter& a, const SalvoEncounter& b) {
        if (a.t_cpa_s != b.t_cpa_s) return a.t_cpa_s < b.t_cpa_s;
        if (a.salvo_id != b.salvo_id) return a.salvo_id < b.salvo_id;
        return a.target < b.target;
    });
}

void SpatialIndex::query_entity_contacts(
    const EntityTable& entities,
    double extra_proximity_margin_m,
    double t_start,
    double t_end,
    ThreadPool& pool,
    std::vector<ProximityHit>& out) const {
    out.clear();
    const size_t n = sorted_order_.size();
    if (n < 2) return;

    const double margin = std::max(0.0, extra_proximity_margin_m);
    const double dt = t_end - t_start;
    const uint32_t lanes = pool.thread_count();
    std::vector<std::vector<ProximityHit>> local(lanes);

    auto axis_lo = [&](const SweptBox& b) noexcept {
        return sweep_axis_ == 0 ? b.lo_x : (sweep_axis_ == 1 ? b.lo_y : b.lo_z);
    };
    auto axis_hi = [&](const SweptBox& b) noexcept {
        return sweep_axis_ == 0 ? b.hi_x : (sweep_axis_ == 1 ? b.hi_y : b.hi_z);
    };

    pool.parallel_for(n, 64, [&](uint32_t worker_idx, size_t begin, size_t end) {
        auto& hits = local[worker_idx];
        for (size_t i = begin; i < end; ++i) {
            const auto& ba = boxes_[sorted_order_[i]];
            const uint32_t ia = ba.dense_slot;
            if ((entities.flags[ia] & (kFlagActive | kFlagCollidable)) != (kFlagActive | kFlagCollidable)) continue;
            const double hi_a = axis_hi(ba) + margin;

            for (size_t j = i + 1; j < n; ++j) {
                const auto& bb = boxes_[sorted_order_[j]];
                if (axis_lo(bb) > hi_a) break;
                if (ba.hi_x + margin < bb.lo_x || bb.hi_x + margin < ba.lo_x ||
                    ba.hi_y + margin < bb.lo_y || bb.hi_y + margin < ba.lo_y ||
                    ba.hi_z + margin < bb.lo_z || bb.hi_z + margin < ba.lo_z) {
                    continue;
                }
                const uint32_t ib = bb.dense_slot;
                if ((entities.flags[ib] & (kFlagActive | kFlagCollidable)) != (kFlagActive | kFlagCollidable)) continue;

                const Vec3d pa0{entities.prev_x[ia], entities.prev_y[ia], entities.prev_z[ia]};
                const Vec3d pa1{entities.x[ia], entities.y[ia], entities.z[ia]};
                const Vec3d pb0{entities.prev_x[ib], entities.prev_y[ib], entities.prev_z[ib]};
                const Vec3d pb1{entities.x[ib], entities.y[ib], entities.z[ib]};
                const double combined = entities.radius_m[ia] + entities.radius_m[ib] + margin;
                const SweptCpaResult cpa = swept_sphere_cpa_fp64(pa0 - pb0, pa1 - pb1, combined);
                if (cpa.entry_fraction >= 0.0) {
                    EntityId ea = entities.dense_entity[ia];
                    EntityId eb = entities.dense_entity[ib];
                    if (eb < ea) std::swap(ea, eb);
                    const Vec3d pos_a = pa0 + (pa1 - pa0) * cpa.entry_fraction;
                    const Vec3d pos_b = pb0 + (pb1 - pb0) * cpa.entry_fraction;
                    const Vec3d va{entities.vx[ia], entities.vy[ia], entities.vz[ia]};
                    const Vec3d vb{entities.vx[ib], entities.vy[ib], entities.vz[ib]};
                    hits.push_back(ProximityHit{
                        .entity_a = ea,
                        .entity_b = eb,
                        .planet_index = -1,
                        .t_contact_s = t_start + cpa.entry_fraction * dt,
                        .fraction = cpa.entry_fraction,
                        .min_distance_m = std::sqrt(cpa.min_dist_sq),
                        .contact_pos_m = (pos_a + pos_b) * 0.5,
                        .rel_vel_m_s = entities.dense_entity[ia] == ea ? va - vb : vb - va,
                    });
                }
            }
        }
    });

    for (auto& batch : local) {
        out.insert(out.end(), batch.begin(), batch.end());
    }
    std::sort(out.begin(), out.end(), [](const ProximityHit& a, const ProximityHit& b) {
        if (a.t_contact_s != b.t_contact_s) return a.t_contact_s < b.t_contact_s;
        if (a.entity_a != b.entity_a) return a.entity_a < b.entity_a;
        return a.entity_b < b.entity_b;
    });
}

void SpatialIndex::query_planet_impacts(
    const EntityTable& entities,
    const GravitySourcesSoA& sources_start,
    const GravitySourcesSoA& sources_end,
    double t_start,
    double t_end,
    ThreadPool& pool,
    std::vector<ProximityHit>& out) const {
    const size_t n = entities.count();
    if (n == 0 || sources_start.count == 0) return;

    const double dt = t_end - t_start;
    const uint32_t lanes = pool.thread_count();
    std::vector<std::vector<ProximityHit>> local(lanes);

    pool.parallel_for(n, 128, [&](uint32_t worker_idx, size_t begin, size_t end) {
        auto& hits = local[worker_idx];
        for (size_t i = begin; i < end; ++i) {
            if ((entities.flags[i] & (kFlagActive | kFlagCollidable)) != (kFlagActive | kFlagCollidable)) continue;
            const Vec3d p0{entities.prev_x[i], entities.prev_y[i], entities.prev_z[i]};
            const Vec3d p1{entities.x[i], entities.y[i], entities.z[i]};
            for (uint32_t s = 0; s < sources_start.count; ++s) {
                const double pr = sources_start.radius_m[s];
                if (pr <= 0.0) continue;
                const Vec3d s0{sources_start.x[s], sources_start.y[s], sources_start.z[s]};
                const Vec3d s1{sources_end.x[s], sources_end.y[s], sources_end.z[s]};
                const SweptCpaResult cpa = swept_sphere_cpa_fp64(p0 - s0, p1 - s1, pr + entities.radius_m[i]);
                if (cpa.entry_fraction >= 0.0) {
                    const Vec3d pos_hit = p0 + (p1 - p0) * cpa.entry_fraction;
                    const Vec3d vel_e{entities.vx[i], entities.vy[i], entities.vz[i]};
                    const Vec3d vel_s{sources_end.vx[s], sources_end.vy[s], sources_end.vz[s]};
                    hits.push_back(ProximityHit{
                        .entity_a = entities.dense_entity[i],
                        .entity_b = kInvalidEntity,
                        .planet_index = static_cast<int32_t>(sources_start.body_index[s]),
                        .t_contact_s = t_start + cpa.entry_fraction * dt,
                        .fraction = cpa.entry_fraction,
                        .min_distance_m = std::sqrt(cpa.min_dist_sq),
                        .contact_pos_m = pos_hit,
                        .rel_vel_m_s = vel_e - vel_s,
                    });
                }
            }
        }
    });

    for (auto& batch : local) {
        out.insert(out.end(), batch.begin(), batch.end());
    }
}

} // namespace cde2::sim
