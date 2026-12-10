#include "cde2_sim/controller.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>

#include "cde2_sim/entity_table.h"

namespace cde2::sim {

namespace {
template<class T>
uint32_t acquire(std::vector<T>& pool, std::vector<uint32_t>& free, const T& value) {
    if (!free.empty()) {
        const auto slot = free.back();
        free.pop_back();
        pool[slot] = value;
        return slot;
    }
    if (pool.size() == UINT32_MAX) throw std::length_error("Controller pool exhausted");
    // Reserve the return path before publishing a slot. Despawn never needs to allocate here.
    if (free.capacity() <= pool.size()) free.reserve(std::max<size_t>(1, 2 * pool.size()));
    pool.push_back(value);
    return static_cast<uint32_t>(pool.size() - 1);
}
} // namespace

bool TargetSnapshotView::sample_target(
    EntityId target, double t, Vec3d& pos_m, Vec3d& vel_m_s, Vec3d& acc_m_s2) const noexcept {
    if (!entities || !target.valid()) return false;
    const uint32_t slot = entities->dense_slot(target);
    if (slot == EntityTable::kInvalidSlot) return false;
    const double dt = t - t_snapshot_s;
    const double px = use_current_state ? entities->x[slot] : entities->prev_x[slot];
    const double py = use_current_state ? entities->y[slot] : entities->prev_y[slot];
    const double pz = use_current_state ? entities->z[slot] : entities->prev_z[slot];
    const double vx = use_current_state ? entities->vx[slot] : entities->prev_vx[slot];
    const double vy = use_current_state ? entities->vy[slot] : entities->prev_vy[slot];
    const double vz = use_current_state ? entities->vz[slot] : entities->prev_vz[slot];
    const double ax = use_current_state ? entities->ax[slot] : entities->prev_ax[slot];
    const double ay = use_current_state ? entities->ay[slot] : entities->prev_ay[slot];
    const double az = use_current_state ? entities->az[slot] : entities->prev_az[slot];
    // Second-order read-only extrapolation from immutable snapshot (zero data race!).
    pos_m = {
        px + vx * dt + 0.5 * ax * dt * dt,
        py + vy * dt + 0.5 * ay * dt * dt,
        pz + vz * dt + 0.5 * az * dt * dt,
    };
    vel_m_s = {vx + ax * dt, vy + ay * dt, vz + az * dt};
    acc_m_s2 = {ax, ay, az};
    return true;
}

void ControllerStore::clear() {
    external_.clear();
    guidance_.clear();
    plans_.clear();
    plan_segments_.clear();
    free_external_.clear();
    free_guidance_.clear();
    free_plans_.clear();
    dead_segments_ = 0;
}

uint32_t ControllerStore::set_external_thrust(const ExternalThrustParams& params) {
    ExternalThrustParams clean = params;
    const double n = clean.thrust_dir_inertial.norm();
    if (n > 1e-14 && std::isfinite(n)) {
        clean.thrust_dir_inertial = clean.thrust_dir_inertial * (1.0 / n);
    } else {
        clean.thrust_dir_inertial = {1.0, 0.0, 0.0};
        clean.throttle = 0.0;
    }
    clean.throttle = std::clamp(clean.throttle, 0.0, 1.0);
    return acquire(external_, free_external_, clean);
}

uint32_t ControllerStore::set_closed_loop(const ClosedLoopGuidanceParams& params) {
    ClosedLoopGuidanceParams clean = params;
    clean.max_throttle = std::clamp(clean.max_throttle, 0.0, 1.0);
    if (!std::isfinite(clean.nav_gain) || clean.nav_gain <= 0.0) clean.nav_gain = 4.0;
    return acquire(guidance_, free_guidance_, clean);
}

uint32_t ControllerStore::set_open_loop_plan(
    double epoch_s, const OpenLoopSegment* segments, uint32_t count) {
    if (count && !segments) throw std::invalid_argument("Missing plan segments");
    const size_t live = plan_segments_.size() - dead_segments_;
    if (count > UINT32_MAX - live) throw std::length_error("Plan segment pool exhausted");
    if (dead_segments_ && (count > plan_segments_.capacity() - plan_segments_.size() ||
                           count > UINT32_MAX - plan_segments_.size())) {
        std::vector<OpenLoopSegment> packed;
        packed.reserve(std::max(plan_segments_.capacity(), live + count));
        for (auto& plan : plans_) {
            if (plan.segment_count == 0) continue;
            const auto first = plan_segments_.begin() + plan.segment_offset;
            plan.segment_offset = static_cast<uint32_t>(packed.size());
            packed.insert(packed.end(), first, first + plan.segment_count);
        }
        plan_segments_.swap(packed);
        dead_segments_ = 0;
    }
    const size_t needed = plan_segments_.size() + count;
    if (needed > plan_segments_.capacity())
        plan_segments_.reserve(std::max(needed, 2 * plan_segments_.size()));
    const auto slot = acquire(plans_, free_plans_, OpenLoopPlanInstance{
        epoch_s, static_cast<uint32_t>(plan_segments_.size()), count, 0});
    if (count) plan_segments_.insert(plan_segments_.end(), segments, segments + count);
    return slot;
}

void ControllerStore::release(ControllerKind kind, uint32_t slot) noexcept {
    switch (kind) {
    case ControllerKind::ExternalThrust:
        if (slot < external_.size()) free_external_.push_back(slot);
        break;
    case ControllerKind::ClosedLoopGuidance:
        if (slot < guidance_.size()) free_guidance_.push_back(slot);
        break;
    case ControllerKind::OpenLoopPlan:
        if (slot >= plans_.size()) break;
        dead_segments_ += plans_[slot].segment_count;
        plans_[slot] = {};
        free_plans_.push_back(slot);
        if (dead_segments_ == plan_segments_.size()) {
            plan_segments_.clear();
            dead_segments_ = 0;
        }
        break;
    case ControllerKind::Coast: break;
    }
}

ThrustEval ControllerStore::evaluate(
    uint8_t kind_raw,
    uint32_t slot,
    double t,
    const Vec3d& pos_m,
    const Vec3d& vel_m_s,
    double dry_mass_kg,
    double fuel_mass_kg,
    double max_thrust_n,
    double isp_s,
    const GravityField* gravity,
    const TargetSnapshotView& targets) const noexcept {
    ThrustEval out{};
    const auto kind = static_cast<ControllerKind>(kind_raw);
    if (kind == ControllerKind::Coast || fuel_mass_kg <= 0.0 || max_thrust_n <= 0.0 || isp_s <= 0.0) {
        return out;
    }

    const double total_mass = dry_mass_kg + fuel_mass_kg;
    if (total_mass <= 0.0) return out;

    if (kind == ControllerKind::ExternalThrust) {
        if (slot >= external_.size()) return out;
        const auto& p = external_[slot];
        if (p.throttle <= 0.0 || (p.end_time_s > 0.0 && t >= p.end_time_s)) return out;
        const double thrust = max_thrust_n * p.throttle;
        out.accel_m_s2 = p.thrust_dir_inertial * (thrust / total_mass);
        out.mass_flow_kg_s = thrust / (isp_s * kStandardGravity);
        out.active = true;
        return out;
    }

    if (kind == ControllerKind::ClosedLoopGuidance) {
        if (slot >= guidance_.size()) return out;
        const auto& g = guidance_[slot];
        if (g.max_throttle <= 0.0) return out;
        if (g.max_burn_time_s > 0.0 && (t - g.start_time_s) >= g.max_burn_time_s) return out;

        Vec3d t_pos{}, t_vel{}, t_acc{};
        if (!targets.sample_target(g.target, t, t_pos, t_vel, t_acc)) return out;

        const Vec3d r = t_pos - pos_m;
        const double dist_sq = r.norm_sq();
        if (dist_sq <= 1e-12) return out;
        const double dist = std::sqrt(dist_sq);
        if (g.cutoff_range_m > 0.0 && dist <= g.cutoff_range_m) return out;

        const Vec3d r_hat = r * (1.0 / dist);
        const Vec3d v_rel = t_vel - vel_m_s;

        Vec3d cmd_dir = r_hat;
        if (g.law == GuidanceLaw::ProportionalNav || g.law == GuidanceLaw::AugmentedProNav) {
            // 3D True Proportional Navigation: a_lat = N * V_c * (omega_los x r_hat)
            // Combined with axial closing bias so orbital interceptors accelerate toward target.
            const double closing_speed = -v_rel.dot(r_hat);
            const Vec3d omega_los = r.cross(v_rel) * (1.0 / dist_sq);
            const Vec3d a_pn = omega_los.cross(r_hat) * (g.nav_gain * std::max(closing_speed, 100.0));
            const double max_a = (max_thrust_n * g.max_throttle) / total_mass;
            Vec3d desired = a_pn + r_hat * (0.35 * max_a);
            if (g.law == GuidanceLaw::AugmentedProNav) {
                desired = desired + t_acc * (0.5 * g.nav_gain);
            }
            const double dn = desired.norm();
            if (dn > 1e-12) cmd_dir = desired * (1.0 / dn);
        } else if (g.law == GuidanceLaw::BrakeToTarget) {
            const double vn = v_rel.norm();
            if (vn > 1e-6) cmd_dir = v_rel * (1.0 / vn);
        }

        const double thrust = max_thrust_n * g.max_throttle;
        out.accel_m_s2 = cmd_dir * (thrust / total_mass);
        out.mass_flow_kg_s = thrust / (isp_s * kStandardGravity);
        out.active = true;
        return out;
    }

    if (kind == ControllerKind::OpenLoopPlan) {
        if (slot >= plans_.size()) return out;
        const auto& plan = plans_[slot];
        const double rel_t = t - plan.epoch_s;
        if (rel_t < 0.0) return out;
        for (uint32_t i = 0; i < plan.segment_count; ++i) {
            const auto& seg = plan_segments_[plan.segment_offset + i];
            if (seg.is_impulse) continue;
            if (rel_t >= seg.start_s && rel_t < seg.start_s + seg.duration_s) {
                Vec3d dir = seg.direction;
                if (seg.frame_mode != 0 && gravity) {
                    Vec3d ref_p{}, ref_v{};
                    if (gravity->sample_body(t, seg.reference_body, ref_p, ref_v)) {
                        const Vec3d dr = pos_m - ref_p;
                        const Vec3d dv = vel_m_s - ref_v;
                        const double rn = dr.norm();
                        const Vec3d h = dr.cross(dv);
                        const double hn = h.norm();
                        if (rn > 1e-12 && hn > 1e-12) {
                            const Vec3d r_hat = dr * (1.0 / rn);
                            const Vec3d n_hat = h * (1.0 / hn);
                            if (seg.frame_mode == 1) { // RTN
                                const Vec3d t_hat = n_hat.cross(r_hat);
                                dir = r_hat * seg.direction.x + t_hat * seg.direction.y + n_hat * seg.direction.z;
                            } else { // VNB
                                const double vn = dv.norm();
                                if (vn > 1e-12) {
                                    const Vec3d v_hat = dv * (1.0 / vn);
                                    const Vec3d b_hat = v_hat.cross(n_hat);
                                    dir = v_hat * seg.direction.x + n_hat * seg.direction.y + b_hat * seg.direction.z;
                                }
                            }
                        }
                    }
                }
                const double dn = dir.norm();
                if (dn <= 1e-14) return out;
                const double thrust = std::min(seg.thrust_n, max_thrust_n > 0.0 ? max_thrust_n : seg.thrust_n);
                const double seg_isp = seg.isp_s > 0.0 ? seg.isp_s : isp_s;
                out.accel_m_s2 = dir * (thrust / (dn * total_mass));
                out.mass_flow_kg_s = thrust / (seg_isp * kStandardGravity);
                out.active = true;
                return out;
            }
        }
    }

    return out;
}

double ControllerStore::next_event_time(
    uint8_t kind_raw, uint32_t slot, double t_now, double t_limit) const noexcept {
    const auto kind = static_cast<ControllerKind>(kind_raw);
    if (kind == ControllerKind::ExternalThrust && slot < external_.size()) {
        const double end_t = external_[slot].end_time_s;
        if (end_t > t_now && end_t < t_limit) return end_t;
    } else if (kind == ControllerKind::OpenLoopPlan && slot < plans_.size()) {
        const auto& plan = plans_[slot];
        double best = t_limit;
        for (uint32_t i = 0; i < plan.segment_count; ++i) {
            const auto& seg = plan_segments_[plan.segment_offset + i];
            const double t0 = plan.epoch_s + seg.start_s;
            const double t1 = t0 + seg.duration_s;
            if (t0 > t_now && t0 < best) best = t0;
            if (t1 > t_now && t1 < best) best = t1;
        }
        return best;
    }
    return t_limit;
}

} // namespace cde2::sim
