#include "cde2_sim/spatial_query.h"
#include "spatial_tree.h"

#include <algorithm>
#include <cmath>
#include <tuple>

namespace cde2::sim {
namespace {

Vec3d start_position(const EntityTable& e, size_t i) noexcept {
    return {e.prev_x[i], e.prev_y[i], e.prev_z[i]};
}

Vec3d end_position(const EntityTable& e, size_t i) noexcept {
    return {e.x[i], e.y[i], e.z[i]};
}

Vec3d along(Vec3d p, Vec3d d, double u) noexcept {
    return {std::fma(d.x,u,p.x), std::fma(d.y,u,p.y), std::fma(d.z,u,p.z)};
}

SweptSphere motion(const EntityTable& e, size_t i) noexcept {
    return {start_position(e,i), end_position(e,i),
            {e.prev_vx[i],e.prev_vy[i],e.prev_vz[i]}, {e.vx[i],e.vy[i],e.vz[i]}, e.radius_m[i]};
}

Vec3d velocity_at(const SweptSphere& sphere, double u) noexcept {
    const auto& a = sphere.start_velocity_m_s;
    const auto& b = sphere.end_velocity_m_s;
    return {std::lerp(a.x,b.x,u), std::lerp(a.y,b.y,u), std::lerp(a.z,b.z,u)};
}

// Clip the center segment against the node enlarged by the moving sphere's radius.
// A small outward allowance in parameter space keeps boundary tangencies in the narrow phase.
struct SphereSweep {
    Vec3d p, d, inverse;
    double radius;
    SpatialBounds bounds;
    bool long_sweep;

    SphereSweep(Vec3d start, Vec3d end, double r)
        : p(start), d(end-start),
          inverse{d.x ? 1/d.x : 0, d.y ? 1/d.y : 0, d.z ? 1/d.z : 0},
          radius(r), bounds(SpatialBounds::swept(start,end,r)),
          long_sweep(std::max({std::abs(d.x),std::abs(d.y),std::abs(d.z)}) > 4*r) {}

    bool operator()(SpatialBounds box) const noexcept {
        if (!bounds.overlaps(box)) return false;
        if (!long_sweep) return true;
        double enter = 0.0, exit = 1.0;
        auto clip = [&](double start, double delta, double inv, double lo, double hi) {
            if (delta == 0) return; // Already checked by the axis overlap above.
            lo = (lo - start) - radius;
            hi = (hi - start) + radius;
            double a = std::isfinite(inv) ? lo * inv : lo / delta;
            double b = std::isfinite(inv) ? hi * inv : hi / delta;
            if (delta < 0) std::swap(a,b);
            enter = std::max(enter,a);
            exit = std::min(exit,b);
        };
        clip(p.x,d.x,inverse.x,box.lo.x,box.hi.x);
        clip(p.y,d.y,inverse.y,box.lo.y,box.hi.y);
        clip(p.z,d.z,inverse.z,box.lo.z,box.hi.z);
        return enter <= exit + 8 * std::numeric_limits<double>::epsilon();
    }
};
} // namespace

bool swept_sphere_cpa_fp64(const SweptSphere& a, const SweptSphere& b, double margin,
                           double t_start, double t_end, ProximityHit& hit) noexcept {
    const Vec3d p = a.start_m-b.start_m, end = a.end_m-b.end_m, d = end-p;
    const auto cpa = swept_sphere_cpa_fp64(p, end, a.radius_m+b.radius_m+margin);
    if (cpa.entry_fraction < 0) return false;
    const double u = cpa.entry_fraction;
    Vec3d normal = along(p,d,u);
    if (normal.norm_sq() == 0) normal = d * -1.0;
    const double length = normal.norm();
    normal = length > 0 ? Vec3d{normal.x/length, normal.y/length, normal.z/length} : Vec3d{1,0,0};
    hit.fraction = u;
    hit.exit_fraction = cpa.exit_fraction;
    hit.t_contact_s = std::lerp(t_start,t_end,u);
    hit.min_distance_m = std::sqrt(cpa.min_dist_sq);
    hit.normal = normal;
    hit.contact_pos_m = along(b.start_m,b.end_m-b.start_m,u) + normal*b.radius_m;
    hit.rel_vel_m_s = velocity_at(a,u) - velocity_at(b,u);
    return true;
}

bool ProximityHit::earlier(const ProximityHit& a, const ProximityHit& b) noexcept {
    return std::tie(a.t_contact_s,a.entity_a,a.entity_b,a.planet_index)
         < std::tie(b.t_contact_s,b.entity_a,b.entity_b,b.planet_index);
}

SweptCpaResult swept_sphere_cpa_fp64(const Vec3d& start, const Vec3d& end, double radius) noexcept {
    SweptCpaResult result{};
    const Vec3d d = end-start;
    const double speed_sq = d.norm_sq();
    const double r = std::max(0.0, radius);
    if (speed_sq == 0) {
        result.min_dist_sq = start.norm_sq();
        if (result.min_dist_sq <= r*r) {
            result.entry_fraction = 0;
            result.exit_fraction = 1;
        }
        return result;
    }

    const double middle = -start.dot(d) / speed_sq;
    result.fraction = std::clamp(middle,0.0,1.0);
    // A rounded projection parameter can leave a residual even when a segment passes
    // exactly through the origin. The line distance does not depend on that parameter.
    auto difference_of_products = [](double a, double b, double c, double e) {
        const double ce = c * e;
        return std::fma(a, b, -ce) + std::fma(-c, e, ce);
    };
    const Vec3d cross{difference_of_products(start.y,d.z,start.z,d.y),
                      difference_of_products(start.z,d.x,start.x,d.z),
                      difference_of_products(start.x,d.y,start.y,d.x)};
    const double line_distance_sq = cross.norm_sq() / speed_sq;
    if (middle <= 0) result.min_dist_sq = start.norm_sq();
    else if (middle >= 1) result.min_dist_sq = end.norm_sq();
    else result.min_dist_sq = line_distance_sq;
    if (result.min_dist_sq > r*r) return result;

    // Measure the half chord at the perpendicular projection. Subtracting the
    // two large terms of the textbook discriminant loses small grazing chords.
    const double perpendicular = std::sqrt(line_distance_sq);
    const double half = std::sqrt(std::max(0.0, (r-perpendicular)*(r+perpendicular)) / speed_sq);
    if (half == 0) {
        result.entry_fraction = result.exit_fraction = result.fraction;
        return result;
    }
    // The product of roots gives the near root without cancellation when entry is near u=0.
    const double far = middle + std::copysign(half,middle);
    const double distance = start.norm();
    const double near = far != 0 ? ((distance-r)*(distance+r)/speed_sq)/far : middle;
    result.entry_fraction = distance <= r ? 0.0 : std::clamp(std::min(near,far),0.0,1.0);
    result.exit_fraction = end.norm_sq() <= r*r ? 1.0 : std::clamp(std::max(near,far),result.entry_fraction,1.0);
    return result;
}

namespace {
constexpr double kPi = 3.141592653589793238462643383279502884;

/// Solve a*u^2 + 2*b*u + c <= 0 intersected with u in [0, 1].
bool solve_quadratic_leq_unit(double a, double b, double c, double& u0, double& u1) noexcept {
    constexpr double kTiny = 1e-30;
    if (a > kTiny) {
        const double disc = b * b - a * c;
        if (disc < 0.0) return false;
        const double root = std::sqrt(disc);
        const double r0 = (-b - root) / a;
        const double r1 = (-b + root) / a;
        u0 = std::max(0.0, r0);
        u1 = std::min(1.0, r1);
        return u0 <= u1;
    }
    if (a < -kTiny) {
        const double f0 = c;
        const double f1 = a + 2.0 * b + c;
        if (f0 <= 0.0 && f1 <= 0.0) { u0 = 0.0; u1 = 1.0; return true; }
        if (f0 > 0.0 && f1 > 0.0) return false;
        const double disc = std::max(0.0, b * b - a * c);
        const double root = std::sqrt(disc);
        if (f0 > 0.0) {
            // Concave down, positive at 0, <= 0 at 1: falling root is (-b - root) / a.
            u0 = std::clamp((-b - root) / a, 0.0, 1.0);
            u1 = 1.0;
        } else {
            // Concave down, <= 0 at 0, positive at 1: rising root is (-b + root) / a.
            u0 = 0.0;
            u1 = std::clamp((-b + root) / a, 0.0, 1.0);
        }
        return u0 <= u1;
    }
    // Linear: 2*b*u + c <= 0 on [0, 1].
    if (std::abs(b) <= kTiny) {
        if (c > 0.0) return false;
        u0 = 0.0; u1 = 1.0;
        return true;
    }
    const double root = -c / (2.0 * b);
    if (b > 0.0) {
        if (root < 0.0) return false;
        u0 = 0.0; u1 = std::min(1.0, root);
    } else {
        if (root > 1.0) return false;
        u0 = std::max(0.0, root); u1 = 1.0;
    }
    return u0 <= u1;
}

/// Clip [u0, u1] by linear inequality coeff * u <= rhs.
bool clip_linear_leq(double coeff, double rhs, double& u0, double& u1) noexcept {
    constexpr double kTiny = 1e-30;
    if (std::abs(coeff) <= kTiny) return rhs >= 0.0;
    const double bound = rhs / coeff;
    if (coeff > 0.0) u1 = std::min(u1, bound);
    else u0 = std::max(u0, bound);
    return u0 <= u1;
}
} // namespace

SweptVolumeOverlap swept_expanding_sphere_overlap_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    double volume_r0_m,
    double volume_r1_m,
    double target_radius_m) noexcept {
    SweptVolumeOverlap out{};
    const double r0 = std::max(0.0, volume_r0_m);
    const double r1 = std::max(0.0, volume_r1_m);
    const double tr = std::max(0.0, target_radius_m);
    const Vec3d d = rel_end_m - rel_start_m;
    const double reff0 = r0 + tr;
    const double dr = r1 - r0;

    const double a = d.norm_sq() - dr * dr;
    const double b = rel_start_m.dot(d) - reff0 * dr;
    const double c = rel_start_m.norm_sq() - reff0 * reff0;
    double u0 = 0.0, u1 = 0.0;
    if (!solve_quadratic_leq_unit(a, b, c, u0, u1)) return out;

    const double d2 = d.norm_sq();
    const double u_cpa = (d2 > 1e-30) ? std::clamp(-rel_start_m.dot(d) / d2, u0, u1) : 0.5 * (u0 + u1);
    const Vec3d p_cpa = along(rel_start_m, d, u_cpa);
    const double r_cpa = std::lerp(r0, r1, u_cpa);

    out.hit = true;
    out.entry_fraction = u0;
    out.exit_fraction = u1;
    out.cpa_fraction = u_cpa;
    out.path_length_m = (u1 - u0) * std::sqrt(d2);
    out.min_radial_offset_m = p_cpa.norm();
    out.axial_offset_m = 0.0;
    out.volume_radius_m = r_cpa;
    out.volume_half_length_m = 0.0;
    out.volume_m3 = (4.0 / 3.0) * kPi * r_cpa * r_cpa * r_cpa;
    return out;
}

SweptVolumeOverlap swept_expanding_capsule_overlap_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    const Vec3d& axis,
    double volume_r0_m,
    double volume_r1_m,
    double volume_h0_m,
    double volume_h1_m,
    double target_radius_m) noexcept {
    const double h0 = std::max(0.0, volume_h0_m);
    const double h1 = std::max(0.0, volume_h1_m);
    const double an = axis.norm();
    if ((h0 == 0.0 && h1 == 0.0) || !(an > 1e-14) || !std::isfinite(an)) {
        return swept_expanding_sphere_overlap_fp64(rel_start_m, rel_end_m, volume_r0_m, volume_r1_m, target_radius_m);
    }

    SweptVolumeOverlap out{};
    const Vec3d u_hat = axis * (1.0 / an);
    const double r0 = std::max(0.0, volume_r0_m);
    const double r1 = std::max(0.0, volume_r1_m);
    const double tr = std::max(0.0, target_radius_m);
    const double reff0 = r0 + tr;
    const double dr = r1 - r0;
    const double dh = h1 - h0;
    const Vec3d d = rel_end_m - rel_start_m;

    bool any = false;
    double best_u0 = 1.0, best_u1 = 0.0;
    auto merge_interval = [&](double a0, double a1) noexcept {
        if (a0 <= a1) {
            if (!any) { best_u0 = a0; best_u1 = a1; any = true; }
            else { best_u0 = std::min(best_u0, a0); best_u1 = std::max(best_u1, a1); }
        }
    };

    // 1. Cylinder body: |z(u)| <= H(u) AND ||w(u)||^2 <= (R(u) + target_radius)^2.
    const double z0 = rel_start_m.dot(u_hat);
    const double dz = d.dot(u_hat);
    const Vec3d w0 = rel_start_m - u_hat * z0;
    const Vec3d dw = d - u_hat * dz;
    double cyl0 = 0.0, cyl1 = 1.0;
    if (solve_quadratic_leq_unit(dw.norm_sq() - dr * dr, w0.dot(dw) - reff0 * dr,
                                 w0.norm_sq() - reff0 * reff0, cyl0, cyl1)) {
        // z0 + dz*u <= h0 + dh*u  => (dz - dh)*u <= h0 - z0
        // -(h0 + dh*u) <= z0 + dz*u => -(dz + dh)*u <= h0 + z0
        if (clip_linear_leq(dz - dh, h0 - z0, cyl0, cyl1) &&
            clip_linear_leq(-(dz + dh), h0 + z0, cyl0, cyl1)) {
            merge_interval(cyl0, cyl1);
        }
    }

    // 2. End-cap spheres centered at +H(u)*u_hat and -H(u)*u_hat.
    for (double sign : {1.0, -1.0}) {
        const Vec3d c0 = rel_start_m - u_hat * (sign * h0);
        const Vec3d cd = d - u_hat * (sign * dh);
        double cap0 = 0.0, cap1 = 0.0;
        if (solve_quadratic_leq_unit(cd.norm_sq() - dr * dr, c0.dot(cd) - reff0 * dr,
                                     c0.norm_sq() - reff0 * reff0, cap0, cap1)) {
            merge_interval(cap0, cap1);
        }
    }
    if (!any) return out;

    // Evaluate closest distance from q(u) to spine segment [-H(u)*u_hat, +H(u)*u_hat] over [best_u0, best_u1].
    auto spine_dist_sq = [&](double u) noexcept -> double {
        const Vec3d q = along(rel_start_m, d, u);
        const double z = q.dot(u_hat);
        const double h = std::lerp(h0, h1, u);
        const double z_clamped = std::clamp(z, -h, h);
        return (q - u_hat * z_clamped).norm_sq();
    };
    double u_cpa = best_u0;
    double min_d2 = spine_dist_sq(best_u0);
    auto consider = [&](double u) noexcept {
        u = std::clamp(u, best_u0, best_u1);
        const double d2_val = spine_dist_sq(u);
        if (d2_val < min_d2) { min_d2 = d2_val; u_cpa = u; }
    };
    consider(best_u1);
    consider(0.5 * (best_u0 + best_u1));
    const double dw2 = dw.norm_sq();
    if (dw2 > 1e-30) consider(-w0.dot(dw) / dw2);
    for (double sign : {1.0, -1.0}) {
        const Vec3d c0 = rel_start_m - u_hat * (sign * h0);
        const Vec3d cd = d - u_hat * (sign * dh);
        const double cd2 = cd.norm_sq();
        if (cd2 > 1e-30) consider(-c0.dot(cd) / cd2);
    }

    const Vec3d q_cpa = along(rel_start_m, d, u_cpa);
    const double r_cpa = std::lerp(r0, r1, u_cpa);
    const double h_cpa = std::lerp(h0, h1, u_cpa);

    out.hit = true;
    out.entry_fraction = best_u0;
    out.exit_fraction = best_u1;
    out.cpa_fraction = u_cpa;
    out.path_length_m = (best_u1 - best_u0) * d.norm();
    out.min_radial_offset_m = std::sqrt(min_d2);
    out.axial_offset_m = q_cpa.dot(u_hat);
    out.volume_radius_m = r_cpa;
    out.volume_half_length_m = h_cpa;
    out.volume_m3 = kPi * r_cpa * r_cpa * (2.0 * h_cpa) + (4.0 / 3.0) * kPi * r_cpa * r_cpa * r_cpa;
    return out;
}

SpatialIndex::SpatialIndex() : tree_(std::make_unique<SpatialTree>()) {}
SpatialIndex::~SpatialIndex() = default;
size_t SpatialIndex::indexed_count() const noexcept { return tree_->count(); }

void SpatialIndex::rebuild(const EntityTable& entities, ThreadPool& pool) {
    tree_->rebuild(entities,pool);
}

void ProximityScratch::reset(uint32_t workers) {
    hits.resize(workers);
    for (auto& batch : hits) batch.clear();
}

void ProximityScratch::append_to(std::vector<ProximityHit>& out) const {
    size_t total = out.size();
    for (const auto& batch : hits) total += batch.size();
    out.reserve(total);
    for (const auto& batch : hits) out.insert(out.end(),batch.begin(),batch.end());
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
    if (!salvos || salvo_count == 0 || !tree_->count() || tree_->slots.x0.size() != entities.count()) return;

    const double dt = t_end - t_start;
    const uint32_t lanes = pool.thread_count();
    std::vector<std::vector<SalvoEncounter>> local(lanes);

    pool.parallel_for(salvo_count, 8, [&](uint32_t worker_idx, size_t begin, size_t end) {
        auto& hits = local[worker_idx];
        for (size_t s = begin; s < end; ++s) {
            const auto& q = salvos[s];
            const double max_r = std::max(q.start_dispersion_radius_m, q.end_dispersion_radius_m);
            const Vec3d salvo_vel = dt > 0.0 ? (q.end_pos_m - q.start_pos_m) * (1.0 / dt) : Vec3d{};
            const SphereSweep sweep(q.start_pos_m, q.end_pos_m, max_r);

            tree_->traverse(0, sweep, [&](uint32_t idx) {
                if ((entities.flags[idx] & (kFlagActive | kFlagTargetable)) != (kFlagActive | kFlagTargetable)) {
                    return;
                }
                if (q.target_faction_mask != 0u && q.target_faction_mask != 0xFFFFFFFFu) {
                    const uint32_t fbit = 1u << (entities.faction_id[idx] & 31u);
                    if ((q.target_faction_mask & fbit) == 0u) return;
                }
                if (!sweep.bounds.overlaps(tree_->slots.get(idx))) return;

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
            });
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
    const EntityTable& e, double extra_margin_m, double start, double end,
    ThreadPool& pool, std::vector<ProximityHit>& out, ProximityScratch* scratch) const {
    out.clear();
    if (tree_->count() < 2) return;
    const double margin = std::max(0.0,extra_margin_m);
    ProximityScratch local;
    auto& buffers = scratch ? *scratch : local;
    buffers.reset(pool.thread_count());
    pool.parallel_for(tree_->count(), 64, [&](uint32_t worker, size_t begin, size_t last) {
        auto& hits = buffers.hits[worker];
        for (size_t rank = begin; rank < last; ++rank) {
            const uint32_t i = tree_->slot(rank);
            if (!(e.flags[i] & kFlagCollidable)) continue;
            const auto first = motion(e,i);
            const SphereSweep sweep(first.start_m,first.end_m,first.radius_m+margin);
            tree_->traverse(static_cast<uint32_t>(rank+1), sweep, [&](uint32_t j) {
                if (!(e.flags[j] & kFlagCollidable) || !sweep.bounds.overlaps(tree_->slots.get(j))) return;
                const auto second = motion(e,j);
                const bool swap = e.dense_entity[j] < e.dense_entity[i];
                ProximityHit hit;
                hit.entity_a = e.dense_entity[swap ? j : i];
                hit.entity_b = e.dense_entity[swap ? i : j];
                if (swept_sphere_cpa_fp64(swap ? second : first, swap ? first : second, margin, start, end, hit))
                    hits.push_back(hit);
            });
        }
    });
    buffers.append_to(out);
    std::sort(out.begin(),out.end(),ProximityHit::earlier);
}

void SpatialIndex::query_planet_impacts(
    const EntityTable& e, const GravitySourcesSoA& left, const GravitySourcesSoA& right,
    double start, double end, ThreadPool& pool, std::vector<ProximityHit>& out, ProximityScratch* scratch) const {
    if (!tree_->count() || !left.count) return;
    ProximityScratch local;
    auto& buffers = scratch ? *scratch : local;
    buffers.reset(pool.thread_count());
    pool.parallel_tasks(std::min(left.count,right.count), 1, [&](uint32_t worker, size_t s) {
        const double radius = left.radius_m[s];
        if (radius <= 0) return;
        const Vec3d p{left.x[s],left.y[s],left.z[s]}, q{right.x[s],right.y[s],right.z[s]};
        const SweptSphere planet{p, q, {left.vx[s],left.vy[s],left.vz[s]},
                                  {right.vx[s],right.vy[s],right.vz[s]}, radius};
        const SphereSweep sweep(p,q,radius);
        tree_->traverse(0,sweep,[&](uint32_t i) {
            if (!(e.flags[i] & kFlagCollidable) || !sweep.bounds.overlaps(tree_->slots.get(i))) return;
            ProximityHit hit;
            hit.entity_a = e.dense_entity[i];
            hit.planet_index = static_cast<int32_t>(left.body_index[s]);
            if (swept_sphere_cpa_fp64(motion(e,i), planet, 0, start, end, hit))
                buffers.hits[worker].push_back(hit);
        });
    });
    buffers.append_to(out);
    std::sort(out.begin(),out.end(),ProximityHit::earlier);
}

void SpatialIndex::query_radius(const EntityTable& e, Vec3d center, double radius,
                                std::vector<EntityId>& out) const {
    out.clear();
    if (!(radius >= 0) || !std::isfinite(radius) || !center.is_finite()) return;
    const auto bounds = SpatialBounds::swept(center,center,radius);
    tree_->traverse(0,[&](SpatialBounds b) { return bounds.overlaps(b); },[&](uint32_t i) {
        const double r = radius + e.radius_m[i];
        if ((end_position(e,i)-center).norm_sq() <= r*r) out.push_back(e.dense_entity[i]);
    });
    std::sort(out.begin(),out.end());
}

} // namespace cde2::sim
