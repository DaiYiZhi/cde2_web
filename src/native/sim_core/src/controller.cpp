#include "cde2_sim/controller.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>

#include "cde2_sim/entity_table.h"
#include "orbit_plan.h"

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
    free_external_.clear();
    free_guidance_.clear();
    free_plans_.clear();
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

uint32_t ControllerStore::set_open_loop_plan(double epoch, const OpenLoopSegment* segments, uint32_t count) {
    if (count && !segments) throw std::invalid_argument("Missing plan segments");
    return install_plan(OrbitPlan::compile({segments, count}, epoch));
}

uint32_t ControllerStore::install_plan(std::shared_ptr<const OrbitPlan> plan) {
    return acquire(plans_, free_plans_, plan);
}

std::array<size_t, 4> ControllerStore::capacities() const noexcept {
    size_t segments = 0;
    for (const auto& plan : plans_) if (plan) segments += plan->segments.capacity();
    return {external_.capacity(), guidance_.capacity(), plans_.capacity(), segments};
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
        plans_[slot].reset();
        free_plans_.push_back(slot);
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
    const TargetSnapshotView& targets,
    const GravitySourcesSoA* gravity_sources,
    const Vec3d* self_gravity_m_s2) const noexcept {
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
        const double max_a = (max_thrust_n * g.max_throttle) / total_mass;

        auto sample_grav_pair = [&](Vec3d& g_self, Vec3d& g_target) noexcept -> bool {
            GravitySourcesSoA local_src{};
            const GravitySourcesSoA* src = gravity_sources;
            if (!src) {
                if (!gravity || !gravity->sample_sources(t, local_src)) return false;
                src = &local_src;
            }
            auto eval_pt = [&](const Vec3d& p) noexcept -> Vec3d {
                double gx = 0.0, gy = 0.0, gz = 0.0;
                compute_gravity_soa(*src, &p.x, &p.y, &p.z, &gx, &gy, &gz, 1);
                return {gx, gy, gz};
            };
            g_self = self_gravity_m_s2 ? *self_gravity_m_s2 : eval_pt(pos_m);
            g_target = eval_pt(t_pos);
            return g_self.is_finite() && g_target.is_finite();
        };

        Vec3d cmd_dir = r_hat;
        double applied_a = max_a;
        if (g.law == GuidanceLaw::ProportionalNav || g.law == GuidanceLaw::AugmentedProNav) {
            // 3D True Proportional Navigation: a_lat = N * V_c * (omega_los x r_hat)
            // Combined with axial closing bias so orbital interceptors accelerate toward target.
            const double closing_speed = -v_rel.dot(r_hat);
            const Vec3d omega_los = r.cross(v_rel) * (1.0 / dist_sq);
            const Vec3d a_pn = omega_los.cross(r_hat) * (g.nav_gain * std::max(closing_speed, 100.0));
            Vec3d desired = a_pn + r_hat * (0.35 * max_a);
            if (g.law == GuidanceLaw::AugmentedProNav) {
                desired = desired + t_acc * (0.5 * g.nav_gain);
            }
            const double dn = desired.norm();
            if (dn > 1e-12) cmd_dir = desired * (1.0 / dn);
        } else if (g.law == GuidanceLaw::ZeroEffortMiss) {
            // Optimal orbital ZEM guidance: ZEM = r + v_rel * t_go + 0.5 * a_rel * t_go^2,
            // where a_rel includes differential N-body gravity (g_target - g_self) and target thrust.
            // Use ballistic t_go = d / V_c once closing briskly (zero radial bias => exact lateral nulling),
            // and fall back to brachistochrone t_go when starting slow or receding.
            Vec3d g_self{}, g_target{};
            Vec3d a_rel = t_acc;
            if (sample_grav_pair(g_self, g_target)) {
                a_rel = (t_acc.norm_sq() > 0.0) ? (t_acc - g_self) : (g_target - g_self);
            }
            const double closing = -v_rel.dot(r_hat);
            const double safe_a = std::max(max_a, 1e-6);
            const double v_switch = std::sqrt(0.25 * safe_a * dist);
            const double t_go = (closing >= v_switch)
                ? std::max(0.1, dist / closing)
                : std::max(0.1, (-closing + std::sqrt(std::max(0.0, closing * closing + safe_a * dist))) / (0.5 * safe_a));
            const Vec3d zem = r + v_rel * t_go + a_rel * (0.5 * t_go * t_go);
            const Vec3d a_cmd = zem * (g.nav_gain / (t_go * t_go));
            const double a_mag = a_cmd.norm();
            if (a_mag <= 1e-12 || !std::isfinite(a_mag)) return out;
            cmd_dir = a_cmd * (1.0 / a_mag);
            applied_a = std::min(a_mag, max_a);
        } else if (g.law == GuidanceLaw::BrakeToTarget) {
            // Relative-velocity nulling with orbital gravity-gradient compensation (g_target - g_self).
            Vec3d g_self{}, g_target{}, g_diff{};
            if (sample_grav_pair(g_self, g_target)) {
                g_diff = g_target - g_self;
            }
            const double vn = v_rel.norm();
            const double tau = std::max(vn / std::max(max_a, 1e-6), 1.0);
            const Vec3d a_cmd = v_rel * (1.0 / tau) + g_diff;
            const double a_mag = a_cmd.norm();
            if (a_mag <= 1e-12 || !std::isfinite(a_mag)) return out;
            cmd_dir = a_cmd * (1.0 / a_mag);
            applied_a = std::min(a_mag, max_a);
        }

        const double thrust = applied_a * total_mass;
        out.accel_m_s2 = cmd_dir * applied_a;
        out.mass_flow_kg_s = thrust / (isp_s * kStandardGravity);
        out.active = thrust > 0.0;
        return out;
    }

    if (kind == ControllerKind::OpenLoopPlan) {
        const auto* plan = plan_at(slot);
        if (plan) return plan->evaluate(t, pos_m, vel_m_s, dry_mass_kg, fuel_mass_kg, max_thrust_n, gravity);
    }

    return out;
}

double ControllerStore::next_event_time(
    uint8_t kind_raw, uint32_t slot, double t_now, double t_limit) const noexcept {
    const auto kind = static_cast<ControllerKind>(kind_raw);
    if (kind == ControllerKind::ExternalThrust && slot < external_.size()) {
        const double end_t = external_[slot].end_time_s;
        if (end_t > t_now && end_t < t_limit) return end_t;
    } else if (kind == ControllerKind::OpenLoopPlan) {
        if (const auto* plan = plan_at(slot)) return plan->next(t_now, plan->epoch, t_limit);
    }
    return t_limit;
}

} // namespace cde2::sim
