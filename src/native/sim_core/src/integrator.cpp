#include "cde2_sim/integrator.h"
#include "orbit_step.h"
#include "adaptive_trail.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <limits>
#include <numeric>

namespace cde2::sim {

namespace {

// Standard Dormand-Prince 5(4) Butcher tableau (strict IEEE FP64).
constexpr double c2 = 1.0 / 5.0;
constexpr double c3 = 3.0 / 10.0;
constexpr double c4 = 4.0 / 5.0;
constexpr double c5 = 8.0 / 9.0;

constexpr double a21 = 1.0 / 5.0;
constexpr double a31 = 3.0 / 40.0;
constexpr double a32 = 9.0 / 40.0;
constexpr double a41 = 44.0 / 45.0;
constexpr double a42 = -56.0 / 15.0;
constexpr double a43 = 32.0 / 9.0;
constexpr double a51 = 19372.0 / 6561.0;
constexpr double a52 = -25360.0 / 2187.0;
constexpr double a53 = 64448.0 / 6561.0;
constexpr double a54 = -212.0 / 729.0;
constexpr double a61 = 9017.0 / 3168.0;
constexpr double a62 = -355.0 / 33.0;
constexpr double a63 = 46732.0 / 5247.0;
constexpr double a64 = 49.0 / 176.0;
constexpr double a65 = -5103.0 / 18656.0;

constexpr double b1 = 35.0 / 384.0;
constexpr double b3 = 500.0 / 1113.0;
constexpr double b4 = 125.0 / 192.0;
constexpr double b5 = -2187.0 / 6784.0;
constexpr double b6 = 11.0 / 84.0;

// Error difference e_i = b_i - b_hat_i (4th-order embedded error estimator).
constexpr double e1 = 71.0 / 57600.0;
constexpr double e3 = -71.0 / 16695.0;
constexpr double e4 = 71.0 / 1920.0;
constexpr double e5 = -17253.0 / 339200.0;
constexpr double e6 = 22.0 / 525.0;
constexpr double e7 = -1.0 / 40.0;

constexpr size_t kChunkMax = 64;

inline Vec3d single_gravity_accel(const GravitySourcesSoA& src, const Vec3d& pos) noexcept {
    double gx = 0.0, gy = 0.0, gz = 0.0;
    const double eps2 = src.softening_sq;
    for (uint32_t s = 0; s < src.count; ++s) {
        const double mu = src.mu[s];
        if (mu <= 0.0) continue;
        const double dx = src.x[s] - pos.x;
        const double dy = src.y[s] - pos.y;
        const double dz = src.z[s] - pos.z;
        const double r2 = dx * dx + dy * dy + dz * dz + eps2;
        const double inv_r = 1.0 / std::sqrt(r2);
        const double f = mu * inv_r * inv_r * inv_r;
        gx += dx * f;
        gy += dy * f;
        gz += dz * f;
    }
    return {gx, gy, gz};
}

using State7 = OrbitState;

struct Deriv7 {
    Vec3d dp{};
    Vec3d dv{};
    double dfuel = 0.0;
    Vec3d grav{};
    Vec3d thrust{};
};

inline bool is_finite_state(const State7& s) noexcept {
    return s.p.is_finite() && s.v.is_finite() && std::isfinite(s.fuel);
}

inline double error_norm(
    const State7& y0,
    const State7& y1,
    const State7& err,
    double abs_tol,
    double rel_tol) noexcept {
    auto scaled = [&](double e, double a, double b) noexcept {
        const double sc = abs_tol + rel_tol * std::max(std::abs(a), std::abs(b));
        const double r = e / sc;
        return r * r;
    };
    double sum = 0.0;
    sum += scaled(err.p.x, y0.p.x, y1.p.x);
    sum += scaled(err.p.y, y0.p.y, y1.p.y);
    sum += scaled(err.p.z, y0.p.z, y1.p.z);
    sum += scaled(err.v.x, y0.v.x, y1.v.x);
    sum += scaled(err.v.y, y0.v.y, y1.v.y);
    sum += scaled(err.v.z, y0.v.z, y1.v.z);
    return std::sqrt(sum / 6.0);
}

inline State7 combine2(const State7& y, double h, double c1, const Deriv7& k1) noexcept {
    return {
        y.p + k1.dp * (h * c1),
        y.v + k1.dv * (h * c1),
        std::max(0.0, y.fuel + h * c1 * k1.dfuel),
    };
}

SimError integrate_entity_adaptive(
    EntityId id,
    State7& state,
    double& dt_hint,
    double dry_mass_kg,
    double max_thrust_n,
    double isp_s,
    uint8_t ctrl_kind,
    uint32_t ctrl_slot,
    const GravityField& gravity,
    const ControllerStore& controllers,
    const TargetSnapshotView& targets,
    const SimConfig& cfg,
    double t_start,
    double t_end,
    GravitySourcesSoA& grav_cache,
    double& grav_cache_t,
    Vec3d& out_grav,
    Vec3d& out_thrust,
    WorkerScratch* scratch,
    AdaptiveTrail* trail = nullptr) {
    auto sample_grav_at = [&](double t) noexcept -> bool {
        if (t == grav_cache_t) return true;
        if (!gravity.sample_sources(t, grav_cache)) return false;
        grav_cache_t = t;
        return true;
    };

    auto eval_deriv = [&](double t, const State7& y, Deriv7& out) noexcept -> bool {
        if (!sample_grav_at(t)) return false;
        const Vec3d g = single_gravity_accel(grav_cache, y.p);
        const ThrustEval th = controllers.evaluate(
            ctrl_kind, ctrl_slot, t, y.p, y.v, dry_mass_kg, y.fuel,
            max_thrust_n, isp_s, &gravity, targets, &grav_cache, &g);
        out.dp = y.v;
        out.dv = g + th.accel_m_s2;
        out.dfuel = th.active ? -th.mass_flow_kg_s : 0.0;
        out.grav = g;
        out.thrust = th.accel_m_s2;
        if (scratch) ++scratch->force_evaluations;
        return out.dp.is_finite() && out.dv.is_finite() && std::isfinite(out.dfuel);
    };

    double t = t_start;
    double h = std::clamp(dt_hint > 0.0 ? dt_hint : (t_end - t_start), cfg.min_dt_s, cfg.max_dt_s);
    Deriv7 k1{}, k2{}, k3{}, k4{}, k5{}, k6{}, k7{};
    bool have_k1 = false;
    uint32_t steps = 0;

    while (t < t_end) {
        if (steps >= cfg.max_substeps_per_tick) {
            if (trail) {
                trail->finish(true);
                return SimError::Ok;
            }
            if (scratch) {
                scratch->events.push_back(SimEvent{
                    .time_s = t,
                    .kind = EventKind::StepWarning,
                    .entity_a = id,
                    .position_m = state.p,
                    .rel_velocity_m_s = state.v,
                    .scalar_a = h,
                });
            }
            return SimError::StepUnderflow;
        }

        const double event_limit = controllers.next_event_time(ctrl_kind, ctrl_slot, t, t_end);
        const double remaining = event_limit - t;
        if (remaining <= 0.0) break;
        const double step_h = std::min(h, remaining);

        if (!have_k1) {
            if (!eval_deriv(t, state, k1)) return SimError::NonFiniteState;
            have_k1 = true;
        }

        const State7 y2 = combine2(state, step_h, a21, k1);
        if (!eval_deriv(t + c2 * step_h, y2, k2)) return SimError::NonFiniteState;

        const State7 y3{
            state.p + (k1.dp * a31 + k2.dp * a32) * step_h,
            state.v + (k1.dv * a31 + k2.dv * a32) * step_h,
            std::max(0.0, state.fuel + step_h * (a31 * k1.dfuel + a32 * k2.dfuel)),
        };
        if (!eval_deriv(t + c3 * step_h, y3, k3)) return SimError::NonFiniteState;

        const State7 y4{
            state.p + (k1.dp * a41 + k2.dp * a42 + k3.dp * a43) * step_h,
            state.v + (k1.dv * a41 + k2.dv * a42 + k3.dv * a43) * step_h,
            std::max(0.0, state.fuel + step_h * (a41 * k1.dfuel + a42 * k2.dfuel + a43 * k3.dfuel)),
        };
        if (!eval_deriv(t + c4 * step_h, y4, k4)) return SimError::NonFiniteState;

        const State7 y5{
            state.p + (k1.dp * a51 + k2.dp * a52 + k3.dp * a53 + k4.dp * a54) * step_h,
            state.v + (k1.dv * a51 + k2.dv * a52 + k3.dv * a53 + k4.dv * a54) * step_h,
            std::max(0.0, state.fuel + step_h * (a51 * k1.dfuel + a52 * k2.dfuel + a53 * k3.dfuel + a54 * k4.dfuel)),
        };
        if (!eval_deriv(t + c5 * step_h, y5, k5)) return SimError::NonFiniteState;

        const State7 y6{
            state.p + (k1.dp * a61 + k2.dp * a62 + k3.dp * a63 + k4.dp * a64 + k5.dp * a65) * step_h,
            state.v + (k1.dv * a61 + k2.dv * a62 + k3.dv * a63 + k4.dv * a64 + k5.dv * a65) * step_h,
            std::max(0.0, state.fuel + step_h * (a61 * k1.dfuel + a62 * k2.dfuel + a63 * k3.dfuel + a64 * k4.dfuel + a65 * k5.dfuel)),
        };
        if (!eval_deriv(t + step_h, y6, k6)) return SimError::NonFiniteState;

        const double raw_next_fuel =
            state.fuel + step_h * (b1 * k1.dfuel + b3 * k3.dfuel + b4 * k4.dfuel + b5 * k5.dfuel + b6 * k6.dfuel);
        const State7 y_next{
            state.p + (k1.dp * b1 + k3.dp * b3 + k4.dp * b4 + k5.dp * b5 + k6.dp * b6) * step_h,
            state.v + (k1.dv * b1 + k3.dv * b3 + k4.dv * b4 + k5.dv * b5 + k6.dv * b6) * step_h,
            std::max(0.0, raw_next_fuel),
        };
        if (!is_finite_state(y_next)) return SimError::NonFiniteState;

        // If fuel ran dry strictly inside the step, shrink to hit exact fuel exhaustion cleanly.
        if (state.fuel > 0.0 && raw_next_fuel < -1e-9 && step_h > cfg.min_dt_s) {
            const double burn_rate = (state.fuel - raw_next_fuel) / step_h;
            const double fuel_h = std::max(cfg.min_dt_s, 0.95 * state.fuel / std::max(burn_rate, 1e-12));
            h = std::min(step_h * 0.5, fuel_h);
            if (scratch) ++scratch->rejected_substeps;
            ++steps;
            continue;
        }

        if (!eval_deriv(t + step_h, y_next, k7)) return SimError::NonFiniteState;

        const State7 err{
            (k1.dp * e1 + k3.dp * e3 + k4.dp * e4 + k5.dp * e5 + k6.dp * e6 + k7.dp * e7) * step_h,
            (k1.dv * e1 + k3.dv * e3 + k4.dv * e4 + k5.dv * e5 + k6.dv * e6 + k7.dv * e7) * step_h,
            0.0,
        };
        const double err_n = error_norm(state, y_next, err, cfg.abs_tol, cfg.rel_tol);

        if (err_n <= 1.0 || step_h <= cfg.min_dt_s) {
            const bool depleted = (state.fuel > 0.0 && y_next.fuel <= 0.0);
            const double at = (step_h == remaining) ? event_limit : (t + step_h);
            if (trail) {
                if (!(at > t)) return SimError::StepUnderflow;
                const double mid_fuel = std::midpoint(state.fuel, y_next.fuel) +
                    step_h * (k1.dfuel-k7.dfuel)/8;
                trail->step({{t,state}, {at,y_next}, k1.dv, k7.dv, mid_fuel});
                if (trail->done()) return SimError::Ok;
                if (depleted || at == event_limit) trail->boundary({at,y_next});
            }
            state = y_next;
            t = at;
            out_grav = k7.grav;
            out_thrust = k7.thrust;
            if (scratch) {
                ++scratch->total_substeps;
                if (depleted) {
                    scratch->events.push_back(SimEvent{
                        .time_s = t,
                        .kind = EventKind::FuelDepleted,
                        .entity_a = id,
                        .position_m = state.p,
                        .rel_velocity_m_s = state.v,
                    });
                }
            }
            // FSAL reuse unless hitting a discontinuity boundary or fuel exhaustion.
            if (t == event_limit || depleted) {
                have_k1 = false;
            } else {
                k1 = k7;
                have_k1 = true;
            }
            const double factor = err_n > 0.0
                ? std::clamp(0.9 * std::pow(err_n, -0.2), 0.2, 5.0)
                : 5.0;
            h = std::clamp(step_h * factor, cfg.min_dt_s, cfg.max_dt_s);
        } else {
            const double factor = std::clamp(0.9 * std::pow(err_n, -0.25), 0.1, 0.5);
            h = std::max(cfg.min_dt_s, step_h * factor);
            if (scratch) ++scratch->rejected_substeps;
        }
        ++steps;
    }

    dt_hint = h;
    return SimError::Ok;
}

} // namespace

SimError propagate_feedback_trail(const SimConfig& cfg, const GravityField& field, const ControllerStore& controllers,
    const TargetSnapshotView& snapshot, const OrbitInput& in, uint32_t slot, double start, double end,
    AdaptiveTrail& trail) {
    if (!field.covers(start,end)) return SimError::OutOfRange;
    auto state = in.state;
    double dt = in.dt, cached_time = std::numeric_limits<double>::quiet_NaN();
    GravitySourcesSoA sources;
    Vec3d gravity, thrust;
    return integrate_entity_adaptive(in.id, state, dt, in.dry, in.max_thrust, in.isp,
        static_cast<uint8_t>(ControllerKind::ClosedLoopGuidance), slot, field, controllers, snapshot, cfg,
        start, end, sources, cached_time, gravity, thrust, nullptr, &trail);
}

ParallelIntegrator::ParallelIntegrator(const SimConfig& config) : config_(config) {}
ParallelIntegrator::~ParallelIntegrator() = default;

SimError ParallelIntegrator::advance(EntityTable& entities, const GravityField& gravity,
    const ControllerStore& controllers, ThreadPool& pool, double start, double end,
    EventStream& events, StepStats& stats, bool may_have_plans) {
    stats.active_entities = entities.count();
    if (!entities.count() || end <= start) return SimError::Ok;
    size_t selected = 0;
    const size_t previous_events = events.size();
    if (may_have_plans || config_.integrator == IntegratorKind::Dop853) {
        if (!orbit_batch_) orbit_batch_ = std::make_unique<OrbitBatch>();
        auto err = orbit_batch_->advance(config_, gravity, controllers, pool, entities,
                                         start, end, events, stats, selected);
        if (err != SimError::Ok) return err;
    }
    if (selected < entities.count()) {
        auto err = advance_dopri54(entities, gravity, controllers, pool, start, end, events, stats,
                                   selected ? orbit_batch_->selected() : nullptr,
                                   selected ? &orbit_batch_->updates() : nullptr);
        if (err != SimError::Ok) {
            events.discard_after(previous_events);
            return err;
        }
    }
    if (selected) orbit_batch_->publish(entities);
    return SimError::Ok;
}

SimError ParallelIntegrator::advance_dopri54(
    EntityTable& entities,
    const GravityField& gravity,
    const ControllerStore& controllers,
    ThreadPool& pool,
    double t_start,
    double t_end,
    EventStream& events_out,
    StepStats& stats_out, const uint8_t* excluded, OrbitUpdates* staged) {
    const size_t n = entities.count();
    stats_out.active_entities = n;
    if (n == 0 || t_end <= t_start) return SimError::Ok;

    const uint32_t lanes = pool.thread_count();
    if (scratch_.size() < lanes) scratch_.resize(lanes);
    for (uint32_t w = 0; w < lanes; ++w) scratch_[w].reset();

    const TargetSnapshotView targets{&entities, t_start};
    const double tick_h = t_end - t_start;
    const size_t chunk = std::clamp<size_t>(config_.chunk_size, 1, kChunkMax);

    // Pre-sample the 6 synchronized DOPRI54 stage gravity snapshots ONCE for the whole tick!
    // Every chunk fast-path shares these exact read-only L1-sized GravitySourcesSoA structs,
    // eliminating redundant Rail/ephemeris evaluations across all 10,000+ entities!
    GravitySourcesSoA stage_grav[6]{};
    const double stage_t[6] = {
        t_start,
        t_start + c2 * tick_h,
        t_start + c3 * tick_h,
        t_start + c4 * tick_h,
        t_start + c5 * tick_h,
        t_end,
    };
    for (int s = 0; s < 6; ++s) {
        if (!gravity.sample_sources(stage_t[s], stage_grav[s])) {
            return SimError::NonFiniteState;
        }
    }

    auto accept_state = [&](size_t i, const State7& state, Vec3d g, Vec3d thrust, double dt) {
        if (staged) {
            staged->store(i, {{state.p, state.v, state.fuel}, dt, g, thrust});
            return;
        }
        entities.x[i] = state.p.x; entities.y[i] = state.p.y; entities.z[i] = state.p.z;
        entities.vx[i] = state.v.x; entities.vy[i] = state.v.y; entities.vz[i] = state.v.z;
        entities.fuel_mass_kg[i] = state.fuel; entities.dt_s[i] = dt;
        entities.gx[i] = g.x; entities.gy[i] = g.y; entities.gz[i] = g.z;
        entities.tx[i] = thrust.x; entities.ty[i] = thrust.y; entities.tz[i] = thrust.z;
        entities.ax[i] = g.x + thrust.x; entities.ay[i] = g.y + thrust.y; entities.az[i] = g.z + thrust.z;
    };

    pool.parallel_for(n, chunk, [&](uint32_t worker_idx, size_t range_begin, size_t range_end) {
        auto& ws = scratch_[worker_idx];
        for (size_t begin = range_begin; begin < range_end; begin += kChunkMax) {
        const size_t end = std::min(begin + kChunkMax, range_end);
        const size_t len = end - begin;

        // Stack-resident SoA staging buffers (<= 64 entities * 6 stages = tiny L1 footprint).
        alignas(kCacheLineBytes) double sx[kChunkMax], sy[kChunkMax], sz[kChunkMax];
        alignas(kCacheLineBytes) double svx[kChunkMax], svy[kChunkMax], svz[kChunkMax];
        alignas(kCacheLineBytes) double sfuel[kChunkMax];

        alignas(kCacheLineBytes) double kpx[7][kChunkMax], kpy[7][kChunkMax], kpz[7][kChunkMax];
        alignas(kCacheLineBytes) double kvx[7][kChunkMax], kvy[7][kChunkMax], kvz[7][kChunkMax];
        alignas(kCacheLineBytes) double kfl[7][kChunkMax];
        alignas(kCacheLineBytes) double g6x[kChunkMax], g6y[kChunkMax], g6z[kChunkMax];
        alignas(kCacheLineBytes) double t6x[kChunkMax], t6y[kChunkMax], t6z[kChunkMax];

        bool needs_fallback[kChunkMax]{};
        double dt_hint[kChunkMax];
        bool any_fast = false;

        for (size_t i = 0; i < len; ++i) {
            const size_t idx = begin + i;
            dt_hint[i] = entities.dt_s[idx];
            if ((entities.flags[idx] & kFlagActive) == 0 || (excluded && excluded[idx])) {
                needs_fallback[i] = false;
                continue;
            }
            const double ev_t = controllers.next_event_time(
                entities.controller_kind[idx], entities.controller_slot[idx], t_start, t_end);
            // Only try the 1-step vectorized chunk pass if entity has no mid-tick boundary
            // and its adaptive dt estimate is compatible with tick_h.
            if (ev_t < t_end || tick_h > config_.max_dt_s || entities.dt_s[idx] < 0.5 * tick_h) {
                needs_fallback[i] = true;
            } else {
                needs_fallback[i] = false;
                any_fast = true;
            }
        }

        if (any_fast) {
            auto eval_chunk_stage = [&](int s_idx, int grav_idx, double t_val, bool save_diag) noexcept {
                alignas(kCacheLineBytes) double gx[kChunkMax], gy[kChunkMax], gz[kChunkMax];
                compute_gravity_soa(stage_grav[grav_idx], sx, sy, sz, gx, gy, gz, len);
                for (size_t i = 0; i < len; ++i) {
                    const size_t idx = begin + i;
                    if ((entities.flags[idx] & kFlagActive) == 0 || (excluded && excluded[idx])) {
                        kpx[s_idx][i] = kpy[s_idx][i] = kpz[s_idx][i] = 0.0;
                        kvx[s_idx][i] = kvy[s_idx][i] = kvz[s_idx][i] = 0.0;
                        kfl[s_idx][i] = 0.0;
                        continue;
                    }
                    const Vec3d self_g{gx[i], gy[i], gz[i]};
                    const ThrustEval th = controllers.evaluate(
                        entities.controller_kind[idx], entities.controller_slot[idx],
                        t_val, {sx[i], sy[i], sz[i]}, {svx[i], svy[i], svz[i]},
                        entities.dry_mass_kg[idx], sfuel[i],
                        entities.max_thrust_n[idx], entities.isp_s[idx], &gravity, targets,
                        &stage_grav[grav_idx], &self_g);
                    kpx[s_idx][i] = svx[i];
                    kpy[s_idx][i] = svy[i];
                    kpz[s_idx][i] = svz[i];
                    kvx[s_idx][i] = gx[i] + th.accel_m_s2.x;
                    kvy[s_idx][i] = gy[i] + th.accel_m_s2.y;
                    kvz[s_idx][i] = gz[i] + th.accel_m_s2.z;
                    kfl[s_idx][i] = th.active ? -th.mass_flow_kg_s : 0.0;
                    if (save_diag) {
                        g6x[i] = gx[i];
                        g6y[i] = gy[i];
                        g6z[i] = gz[i];
                        t6x[i] = th.accel_m_s2.x;
                        t6y[i] = th.accel_m_s2.y;
                        t6z[i] = th.accel_m_s2.z;
                    }
                }
                ws.force_evaluations += len;
            };

            // Stage 1
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx];
                sy[i] = entities.y[idx];
                sz[i] = entities.z[idx];
                svx[i] = entities.vx[idx];
                svy[i] = entities.vy[idx];
                svz[i] = entities.vz[idx];
                sfuel[i] = entities.fuel_mass_kg[idx];
            }
            eval_chunk_stage(0, 0, stage_t[0], false);

            // Stage 2
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * a21 * kpx[0][i];
                sy[i] = entities.y[idx] + tick_h * a21 * kpy[0][i];
                sz[i] = entities.z[idx] + tick_h * a21 * kpz[0][i];
                svx[i] = entities.vx[idx] + tick_h * a21 * kvx[0][i];
                svy[i] = entities.vy[idx] + tick_h * a21 * kvy[0][i];
                svz[i] = entities.vz[idx] + tick_h * a21 * kvz[0][i];
                sfuel[i] = std::max(0.0, entities.fuel_mass_kg[idx] + tick_h * a21 * kfl[0][i]);
            }
            eval_chunk_stage(1, 1, stage_t[1], false);

            // Stage 3
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * (a31 * kpx[0][i] + a32 * kpx[1][i]);
                sy[i] = entities.y[idx] + tick_h * (a31 * kpy[0][i] + a32 * kpy[1][i]);
                sz[i] = entities.z[idx] + tick_h * (a31 * kpz[0][i] + a32 * kpz[1][i]);
                svx[i] = entities.vx[idx] + tick_h * (a31 * kvx[0][i] + a32 * kvx[1][i]);
                svy[i] = entities.vy[idx] + tick_h * (a31 * kvy[0][i] + a32 * kvy[1][i]);
                svz[i] = entities.vz[idx] + tick_h * (a31 * kvz[0][i] + a32 * kvz[1][i]);
                sfuel[i] = std::max(0.0, entities.fuel_mass_kg[idx] + tick_h * (a31 * kfl[0][i] + a32 * kfl[1][i]));
            }
            eval_chunk_stage(2, 2, stage_t[2], false);

            // Stage 4
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * (a41 * kpx[0][i] + a42 * kpx[1][i] + a43 * kpx[2][i]);
                sy[i] = entities.y[idx] + tick_h * (a41 * kpy[0][i] + a42 * kpy[1][i] + a43 * kpy[2][i]);
                sz[i] = entities.z[idx] + tick_h * (a41 * kpz[0][i] + a42 * kpz[1][i] + a43 * kpz[2][i]);
                svx[i] = entities.vx[idx] + tick_h * (a41 * kvx[0][i] + a42 * kvx[1][i] + a43 * kvx[2][i]);
                svy[i] = entities.vy[idx] + tick_h * (a41 * kvy[0][i] + a42 * kvy[1][i] + a43 * kvy[2][i]);
                svz[i] = entities.vz[idx] + tick_h * (a41 * kvz[0][i] + a42 * kvz[1][i] + a43 * kvz[2][i]);
                sfuel[i] = std::max(0.0, entities.fuel_mass_kg[idx] + tick_h * (a41 * kfl[0][i] + a42 * kfl[1][i] + a43 * kfl[2][i]));
            }
            eval_chunk_stage(3, 3, stage_t[3], false);

            // Stage 5
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * (a51 * kpx[0][i] + a52 * kpx[1][i] + a53 * kpx[2][i] + a54 * kpx[3][i]);
                sy[i] = entities.y[idx] + tick_h * (a51 * kpy[0][i] + a52 * kpy[1][i] + a53 * kpy[2][i] + a54 * kpy[3][i]);
                sz[i] = entities.z[idx] + tick_h * (a51 * kpz[0][i] + a52 * kpz[1][i] + a53 * kpz[2][i] + a54 * kpz[3][i]);
                svx[i] = entities.vx[idx] + tick_h * (a51 * kvx[0][i] + a52 * kvx[1][i] + a53 * kvx[2][i] + a54 * kvx[3][i]);
                svy[i] = entities.vy[idx] + tick_h * (a51 * kvy[0][i] + a52 * kvy[1][i] + a53 * kvy[2][i] + a54 * kvy[3][i]);
                svz[i] = entities.vz[idx] + tick_h * (a51 * kvz[0][i] + a52 * kvz[1][i] + a53 * kvz[2][i] + a54 * kvz[3][i]);
                sfuel[i] = std::max(0.0, entities.fuel_mass_kg[idx] + tick_h * (a51 * kfl[0][i] + a52 * kfl[1][i] + a53 * kfl[2][i] + a54 * kfl[3][i]));
            }
            eval_chunk_stage(4, 4, stage_t[4], false);

            // Stage 6
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * (a61 * kpx[0][i] + a62 * kpx[1][i] + a63 * kpx[2][i] + a64 * kpx[3][i] + a65 * kpx[4][i]);
                sy[i] = entities.y[idx] + tick_h * (a61 * kpy[0][i] + a62 * kpy[1][i] + a63 * kpy[2][i] + a64 * kpy[3][i] + a65 * kpy[4][i]);
                sz[i] = entities.z[idx] + tick_h * (a61 * kpz[0][i] + a62 * kpz[1][i] + a63 * kpz[2][i] + a64 * kpz[3][i] + a65 * kpz[4][i]);
                svx[i] = entities.vx[idx] + tick_h * (a61 * kvx[0][i] + a62 * kvx[1][i] + a63 * kvx[2][i] + a64 * kvx[3][i] + a65 * kvx[4][i]);
                svy[i] = entities.vy[idx] + tick_h * (a61 * kvy[0][i] + a62 * kvy[1][i] + a63 * kvy[2][i] + a64 * kvy[3][i] + a65 * kvy[4][i]);
                svz[i] = entities.vz[idx] + tick_h * (a61 * kvz[0][i] + a62 * kvz[1][i] + a63 * kvz[2][i] + a64 * kvz[3][i] + a65 * kvz[4][i]);
                sfuel[i] = std::max(0.0, entities.fuel_mass_kg[idx] + tick_h * (a61 * kfl[0][i] + a62 * kfl[1][i] + a63 * kfl[2][i] + a64 * kfl[3][i] + a65 * kfl[4][i]));
            }
            eval_chunk_stage(5, 5, stage_t[5], false);

            // 5th-order candidate state + Stage 7 (FSAL error estimator & endpoint diagnostics)
            alignas(kCacheLineBytes) double raw_fuel[kChunkMax];
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                sx[i] = entities.x[idx] + tick_h * (b1 * kpx[0][i] + b3 * kpx[2][i] + b4 * kpx[3][i] + b5 * kpx[4][i] + b6 * kpx[5][i]);
                sy[i] = entities.y[idx] + tick_h * (b1 * kpy[0][i] + b3 * kpy[2][i] + b4 * kpy[3][i] + b5 * kpy[4][i] + b6 * kpy[5][i]);
                sz[i] = entities.z[idx] + tick_h * (b1 * kpz[0][i] + b3 * kpz[2][i] + b4 * kpz[3][i] + b5 * kpz[4][i] + b6 * kpz[5][i]);
                svx[i] = entities.vx[idx] + tick_h * (b1 * kvx[0][i] + b3 * kvx[2][i] + b4 * kvx[3][i] + b5 * kvx[4][i] + b6 * kvx[5][i]);
                svy[i] = entities.vy[idx] + tick_h * (b1 * kvy[0][i] + b3 * kvy[2][i] + b4 * kvy[3][i] + b5 * kvy[4][i] + b6 * kvy[5][i]);
                svz[i] = entities.vz[idx] + tick_h * (b1 * kvz[0][i] + b3 * kvz[2][i] + b4 * kvz[3][i] + b5 * kvz[4][i] + b6 * kvz[5][i]);
                raw_fuel[i] = entities.fuel_mass_kg[idx] + tick_h * (b1 * kfl[0][i] + b3 * kfl[2][i] + b4 * kfl[3][i] + b5 * kfl[4][i] + b6 * kfl[5][i]);
                sfuel[i] = std::max(0.0, raw_fuel[i]);
            }
            eval_chunk_stage(6, 5, stage_t[5], true);

            // Per-entity acceptance check
            for (size_t i = 0; i < len; ++i) {
                const size_t idx = begin + i;
                if (needs_fallback[i] || (entities.flags[idx] & kFlagActive) == 0 || (excluded && excluded[idx])) continue;
                const State7 y0{{entities.x[idx], entities.y[idx], entities.z[idx]},
                                {entities.vx[idx], entities.vy[idx], entities.vz[idx]},
                                entities.fuel_mass_kg[idx]};
                const State7 y1{{sx[i], sy[i], sz[i]}, {svx[i], svy[i], svz[i]}, sfuel[i]};
                if (!is_finite_state(y1) || (y0.fuel > 0.0 && raw_fuel[i] < -1e-9)) {
                    needs_fallback[i] = true;
                    ++ws.rejected_substeps;
                    continue;
                }
                const State7 err{
                    {tick_h * (e1 * kpx[0][i] + e3 * kpx[2][i] + e4 * kpx[3][i] + e5 * kpx[4][i] + e6 * kpx[5][i] + e7 * kpx[6][i]),
                     tick_h * (e1 * kpy[0][i] + e3 * kpy[2][i] + e4 * kpy[3][i] + e5 * kpy[4][i] + e6 * kpy[5][i] + e7 * kpy[6][i]),
                     tick_h * (e1 * kpz[0][i] + e3 * kpz[2][i] + e4 * kpz[3][i] + e5 * kpz[4][i] + e6 * kpz[5][i] + e7 * kpz[6][i])},
                    {tick_h * (e1 * kvx[0][i] + e3 * kvx[2][i] + e4 * kvx[3][i] + e5 * kvx[4][i] + e6 * kvx[5][i] + e7 * kvx[6][i]),
                     tick_h * (e1 * kvy[0][i] + e3 * kvy[2][i] + e4 * kvy[3][i] + e5 * kvy[4][i] + e6 * kvy[5][i] + e7 * kvy[6][i]),
                     tick_h * (e1 * kvz[0][i] + e3 * kvz[2][i] + e4 * kvz[3][i] + e5 * kvz[4][i] + e6 * kvz[5][i] + e7 * kvz[6][i])},
                    0.0,
                };
                const double err_n = error_norm(y0, y1, err, config_.abs_tol, config_.rel_tol);
                if (err_n <= 1.0) {
                    const bool depleted = (y0.fuel > 0.0 && y1.fuel <= 0.0);
                    const double factor = err_n > 0.0
                        ? std::clamp(0.9 * std::pow(err_n, -0.2), 0.2, 5.0)
                        : 5.0;
                    accept_state(idx, y1, {g6x[i], g6y[i], g6z[i]}, {t6x[i], t6y[i], t6z[i]},
                                 std::clamp(tick_h * factor, config_.min_dt_s, config_.max_dt_s));
                    ++ws.total_substeps;
                    if (depleted) {
                        ws.events.push_back(SimEvent{
                            .time_s = t_end,
                            .kind = EventKind::FuelDepleted,
                            .entity_a = entities.dense_entity[idx],
                            .position_m = y1.p,
                            .rel_velocity_m_s = y1.v,
                        });
                    }
                } else {
                    const double factor = std::clamp(0.9 * std::pow(err_n, -0.25), 0.1, 0.5);
                    dt_hint[i] = std::max(config_.min_dt_s, tick_h * factor);
                    needs_fallback[i] = true;
                    ++ws.rejected_substeps;
                }
            }
        }

        // Per-entity adaptive multi-substep fallback ONLY for entities that needed it!
        double grav_cache_t = std::numeric_limits<double>::quiet_NaN();
        for (size_t i = 0; i < len; ++i) {
            if (!needs_fallback[i]) continue;
            const size_t idx = begin + i;
            if ((entities.flags[idx] & kFlagActive) == 0) continue;
            State7 st{
                {entities.x[idx], entities.y[idx], entities.z[idx]},
                {entities.vx[idx], entities.vy[idx], entities.vz[idx]},
                entities.fuel_mass_kg[idx],
            };
            Vec3d g_end{}, th_end{};
            const SimError err = integrate_entity_adaptive(
                entities.dense_entity[idx], st, dt_hint[i],
                entities.dry_mass_kg[idx], entities.max_thrust_n[idx], entities.isp_s[idx],
                entities.controller_kind[idx], entities.controller_slot[idx],
                gravity, controllers, targets, config_, t_start, t_end,
                ws.sources, grav_cache_t, g_end, th_end, &ws);
            if (err != SimError::Ok && ws.first_error == SimError::Ok) {
                ws.first_error = err;
                ws.failed_entity = entities.dense_entity[idx];
            } else if (err == SimError::Ok) {
                accept_state(idx, st, g_end, th_end, dt_hint[i]);
            }
        }
        }
    });

    SimError result = SimError::Ok;
    for (uint32_t w = 0; w < lanes; ++w) {
        stats_out.total_substeps += scratch_[w].total_substeps;
        stats_out.rejected_substeps += scratch_[w].rejected_substeps;
        stats_out.force_evaluations += scratch_[w].force_evaluations;
        events_out.append(scratch_[w].events);
        if (result == SimError::Ok && scratch_[w].first_error != SimError::Ok) {
            result = scratch_[w].first_error;
        }
    }
    return result;
}

SimError ParallelIntegrator::propagate_single_trajectory(
    const EntitySpawnDesc& initial_state,
    uint8_t controller_kind,
    uint32_t controller_slot,
    const GravityField& gravity,
    const ControllerStore& controllers,
    const TargetSnapshotView& targets,
    double t_start,
    const double* sample_times_s,
    size_t sample_count,
    double* out_states_xyz_vxyz,
    double* out_fuel_kg) const {
    if (sample_count == 0) return SimError::Ok;
    if (!sample_times_s || !out_states_xyz_vxyz) return SimError::InvalidArgument;
    double previous = t_start;
    for (size_t i = 0; i < sample_count; ++i) {
        if (!std::isfinite(sample_times_s[i]) || sample_times_s[i] < previous) return SimError::InvalidArgument;
        previous = sample_times_s[i];
    }
    if (!gravity.covers(t_start, previous)) return SimError::OutOfRange;

    const auto kind = static_cast<ControllerKind>(controller_kind);
    if (kind == ControllerKind::OpenLoopPlan ||
        (config_.integrator == IntegratorKind::Dop853 && kind != ControllerKind::ClosedLoopGuidance)) {
        const auto& external = controllers.external_thrusts();
        if (kind == ControllerKind::ExternalThrust && controller_slot >= external.size()) return SimError::NotFound;
        OrbitInput input{{initial_state.position_m, initial_state.velocity_m_s, initial_state.fuel_mass_kg},
            initial_state.dry_mass_kg, initial_state.max_thrust_n, initial_state.isp_s,
            std::min(config_.max_dt_s, 1.), kInvalidEntity,
            kind == ControllerKind::ExternalThrust ? &external[controller_slot] : nullptr,
            kind == ControllerKind::OpenLoopPlan ? controllers.plan_at(controller_slot) : nullptr, nullptr, true};
        OrbitResult out;
        return propagate_orbit(config_, gravity, input, t_start, previous, out,
                               {sample_times_s, sample_count, 0, out_states_xyz_vxyz, out_fuel_kg});
    }

    State7 st{initial_state.position_m, initial_state.velocity_m_s, initial_state.fuel_mass_kg};
    double dt_hint = std::min(config_.max_dt_s, 1.0);
    double t_cur = t_start;
    GravitySourcesSoA grav_cache{};
    double grav_cache_t = std::numeric_limits<double>::quiet_NaN();
    Vec3d g_end{}, th_end{};

    for (size_t i = 0; i < sample_count; ++i) {
        const double target_t = sample_times_s[i];
        if (target_t > t_cur) {
            const SimError err = integrate_entity_adaptive(
                kInvalidEntity, st, dt_hint,
                initial_state.dry_mass_kg, initial_state.max_thrust_n, initial_state.isp_s,
                controller_kind, controller_slot,
                gravity, controllers, targets, config_, t_cur, target_t,
                grav_cache, grav_cache_t, g_end, th_end, nullptr);
            if (err != SimError::Ok) return err;
            t_cur = target_t;
        }
        double* row = out_states_xyz_vxyz + i * 6;
        row[0] = st.p.x;
        row[1] = st.p.y;
        row[2] = st.p.z;
        row[3] = st.v.x;
        row[4] = st.v.y;
        row[5] = st.v.z;
        if (out_fuel_kg) out_fuel_kg[i] = st.fuel;
    }
    return SimError::Ok;
}

} // namespace cde2::sim
