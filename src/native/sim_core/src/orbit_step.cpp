#include "orbit_step.h"
#include "adaptive_trail.h"
#include "rk_tableau.h"

#include <array>
#include <numeric>
#include <type_traits>
#include <utility>

namespace cde2::sim {
namespace {
constexpr size_t width = 64;
constexpr int components = 6;

template<size_t N>
struct Stages {
    alignas(64) double base[components][N], y[components][N], k[16][components][N];
    double g[3][N], thrust[3][N];
    void load(size_t lane, const OrbitState& state) {
        const double values[] = {state.p.x, state.p.y, state.p.z, state.v.x, state.v.y, state.v.z};
        for (int d = 0; d < components; ++d) base[d][lane] = values[d];
    }
    OrbitState state(size_t i, double fuel) const {
        return {{y[0][i], y[1][i], y[2][i]}, {y[3][i], y[4][i], y[5][i]}, fuel};
    }
};

template<class Method, size_t Stage, size_t N, size_t... J>
inline void combine(Stages<N>& s, size_t count, double h, std::index_sequence<J...>) {
    for (int d = 0; d < components; ++d) {
        for (size_t i = 0; i < count; ++i) {
            double sum = 0;
            auto term = [&]<size_t j>() {
                if constexpr (Method::a[Stage][j] != 0) sum += Method::a[Stage][j] * s.k[j][d][i];
            };
            (term.template operator()<J>(), ...);
            s.y[d][i] = s.base[d][i] + h * sum;
        }
    }
}

template<class Method, int First, int Last, size_t N, class Eval>
SimError stages(Stages<N>& s, size_t n, double t0, double end, Eval& eval) {
    if constexpr (First == 0) {
        for (int d = 0; d < components; ++d) std::copy_n(s.base[d], n, s.y[d]);
    } else {
        combine<Method, First>(s, n, end - t0, std::make_index_sequence<First>{});
    }
    constexpr double c = Method::c[First];
    const double t = c == 1 ? end : std::lerp(t0, end, c);
    auto err = eval(First, t);
    if (err != SimError::Ok) return err;
    if constexpr (First < Last) return stages<Method, First + 1, Last>(s, n, t0, end, eval);
    return SimError::Ok;
}

template<size_t N, class Propulsion>
SimError forces(Stages<N>& s, int stage, size_t n, const GravitySourcesSoA& src, Propulsion propulsion) {
    compute_gravity_soa(src, s.y[0], s.y[1], s.y[2], s.g[0], s.g[1], s.g[2], n);
    for (size_t i = 0; i < n; ++i) {
        Vec3d a{};
        auto err = propulsion(i, a);
        if (err != SimError::Ok) return err;
        s.thrust[0][i] = a.x; s.thrust[1][i] = a.y; s.thrust[2][i] = a.z;
        for (int axis = 0; axis < 3; ++axis) {
            s.k[stage][axis][i] = s.y[axis + 3][i];
            s.k[stage][axis + 3][i] = s.g[axis][i] + s.thrust[axis][i];
        }
    }
    return SimError::Ok;
}

template<class Method, size_t N>
double step_error(const Stages<N>& s, size_t i, double h, const SimConfig& cfg) {
    double norm5 = 0, norm3 = 0;
    for (int d = 0; d < components; ++d) {
        if (!std::isfinite(s.y[d][i])) return std::numeric_limits<double>::infinity();
        const double scale = cfg.abs_tol + cfg.rel_tol * std::max(std::abs(s.base[d][i]), std::abs(s.y[d][i]));
        double e5 = 0, e3 = 0;
        for (int j = 0; j <= Method::stages; ++j) {
            e5 += Method::e5[j] * s.k[j][d][i];
            if constexpr (std::is_same_v<Method, rk::Dop853>) e3 += Method::e3[j] * s.k[j][d][i];
        }
        e5 /= scale; e3 /= scale;
        norm5 += e5 * e5; norm3 += e3 * e3;
    }
    if constexpr (std::is_same_v<Method, rk::Dop853>) {
        const double denominator = norm5 + 0.01 * norm3;
        return denominator == 0 ? 0 : h * norm5 / std::sqrt(components * denominator);
    }
    return h * std::sqrt(norm5 / components);
}

template<class Method>
double next_h(double error, double h, const SimConfig& cfg) {
    double factor = error == 0 ? 5 : std::clamp(0.9 * std::pow(error, Method::exponent), 0.1, 5.);
    return std::clamp(h * factor, cfg.min_dt_s, cfg.max_dt_s);
}

template<size_t N>
OrbitResult result(const Stages<N>& s, size_t i, double fuel, double dt) {
    return {s.state(i, fuel), dt, {s.g[0][i], s.g[1][i], s.g[2][i]},
        {s.thrust[0][i], s.thrust[1][i], s.thrust[2][i]}};
}

// Only accepted steps with interior observation times pay for the three extra stages.
template<class Eval>
SimError dense_coefficients(Stages<1>& s, Eval& eval, TrailStep& step) {
    auto err = stages<rk::Dop853, 13, 15>(s, 1, step.a.t, step.b.t, eval);
    if (err != SimError::Ok) return err;
    const double h = step.b.t - step.a.t;
    const auto& p = step.b.state.p;
    const auto& v = step.b.state.v;
    const double final[] = {p.x, p.y, p.z, v.x, v.y, v.z};
    auto& f = step.f;
    step.dop853 = true;
    for (int d = 0; d < components; ++d) {
        const double delta = final[d] - s.base[d][0];
        f[0][d] = delta;
        f[1][d] = h * s.k[0][d][0] - delta;
        f[2][d] = 2 * delta - h * (s.k[0][d][0] + s.k[12][d][0]);
        for (int j = 0; j < 4; ++j) {
            double sum = 0;
            for (int k = 0; k < 16; ++k) sum += rk::Dop853::dense[j][k] * s.k[k][d][0];
            f[j + 3][d] = h * sum;
        }
    }
    return SimError::Ok;
}

template<class Method>
SimError propagate(const SimConfig& cfg, const GravityField& field, const OrbitInput& in, double t, double end,
                   OrbitResult& out, OrbitSamples& samples, WorkerScratch* ws, OrbitEvents* events,
                   AdaptiveTrail* trail = nullptr) {
    Stages<1> s;
    GravitySourcesSoA src;
    const OrbitPlan* plan = in.active;
    double hint = in.dt;
    out = {in.state, hint, {}, {}};
    auto boundary = [&](bool arrived) {
        bool switched = in.pending && in.pending != plan && in.pending->epoch == t;
        if (switched) {
            plan = in.pending;
            if (in.check_candidate_budget && !plan->fits_fuel_budget(in.dry, out.state.fuel, in.max_thrust))
                return SimError::OutOfRange;
        }
        if (arrived || switched) {
            auto err = apply_plan_impulse(plan, in, t, out.state, field, events);
            if (err != SimError::Ok) return err;
            if (trail) trail->boundary({t, out.state});
            if (events && plan && t == plan->end())
                events->push({.time_s=t, .kind=EventKind::PlanCompleted, .entity_a=in.id});
        }
        while (samples.cursor < samples.count && samples.times[samples.cursor] == t) samples.write(out.state);
        return SimError::Ok;
    };
    auto err = boundary(in.apply_initial_events);
    if (err != SimError::Ok) return err;
    uint32_t attempts = 0;
    while (t < end) {
        const double limit = in.pending && in.pending != plan ? std::min(in.pending->epoch, end) : end;
        const auto burn = burn_interval(in, plan, t, limit, out.state.fuel);
        if (!(burn.end > t)) return SimError::StepUnderflow;
        while (t < burn.end) {
            double stop = burn.end;
            if constexpr (std::is_same_v<Method, rk::Dopri54>)
                if (samples.cursor < samples.count) stop = std::min(stop, samples.times[samples.cursor]);
            const double at = std::min(stop, t + hint);
            if (!(at > t)) return SimError::StepUnderflow;
            if (++attempts > cfg.max_substeps_per_tick) {
                if (!trail) return SimError::StepUnderflow;
                trail->finish(true);
                return SimError::Ok;
            }
            s.load(0, out.state);
            auto eval = [&](int stage, double time) {
                if (ws) ++ws->force_evaluations;
                if (!field.sample_sources(time, src)) return SimError::OutOfRange;
                return forces(s, stage, 1, src, [&](size_t, Vec3d& a) {
                    return burn.acceleration(time, s.state(0, burn.fuel(time)), in.dry, field, src, a);
                });
            };
            err = stages<Method, 0, Method::stages>(s, 1, t, at, eval);
            if (err != SimError::Ok) return err;
            const double error = step_error<Method>(s, 0, at - t, cfg);
            if (!std::isfinite(error)) return SimError::NonFiniteState;
            hint = next_h<Method>(error, at - t, cfg);
            if (error > 1) {
                if (hint >= at - t) return SimError::StepUnderflow;
                if (ws) ++ws->rejected_substeps;
                continue;
            }
            const auto accepted = result(s, 0, burn.fuel(at), hint);
            const bool interior = samples.cursor < samples.count && samples.times[samples.cursor] < at;
            if (trail || interior) {
                TrailStep step{{t, out.state}, {at, accepted.state}};
                step.mid_fuel = burn.fuel(std::midpoint(t,at));
                step.acc0 = {s.k[0][3][0], s.k[0][4][0], s.k[0][5][0]};
                step.acc1 = accepted.gravity + accepted.thrust;
                if constexpr (std::is_same_v<Method, rk::Dop853>) {
                    auto dense = [&](TrailStep& observed) { return dense_coefficients(s, eval, observed); };
                    if (interior) {
                        err = dense(step);
                        if (err != SimError::Ok) return err;
                    }
                    // Endpoint geometry can merge small steps using the FSAL
                    // quintic. An actual interior cut requests stages 13–15 once.
                    if (trail) trail->step(step,dense);
                } else if (trail) trail->step(step);
                while (samples.cursor < samples.count && samples.times[samples.cursor] < at) {
                    const double time = samples.times[samples.cursor];
                    auto state = step.at(time);
                    state.fuel = burn.fuel(time);
                    samples.write(state);
                }
            }
            out = accepted;
            t = at;
            if (ws) ++ws->total_substeps;
            if (t == burn.end && burn.depletes && events)
                events->push({.time_s=t, .kind=EventKind::FuelDepleted, .entity_a=in.id,
                              .position_m=out.state.p, .rel_velocity_m_s=out.state.v});
            if (trail && trail->done() && !trail->ended_at(t)) return SimError::Ok;
            err = boundary(t == burn.end);
            if (err != SimError::Ok) return err;
            if (trail && trail->done()) return SimError::Ok;
        }
    }
    // Report right-limit thrust after an impulse, cutoff or revision exactly at tick end.
    if (ws) {
        const auto right = burn_interval(in, plan, t, std::nextafter(t, INFINITY), out.state.fuel);
        if (!field.sample_sources(t, src)) return SimError::OutOfRange;
        return right.acceleration(t, out.state, in.dry, field, src, out.thrust);
    }
    return SimError::Ok;
}

// Each lane here covers the same smooth [start,end]. Only dynamic per-stage values
// and scalar plan metadata enter this working set; entity states stay in SoA order.
struct BurnColumns {
    const Segment* segment[width];
    const ExternalThrustParams* external[width];
    double dry[width], fuel[width], t0_force[width], t1_force[width], exhaust[width], epoch[width], area[width];
    void set(size_t i, const OrbitInput& in, const BurnInterval& b) {
        segment[i] = b.segment; external[i] = b.external; dry[i] = in.dry; fuel[i] = b.fuel_start;
        t0_force[i] = b.thrust_start; t1_force[i] = b.thrust_end;
        exhaust[i] = b.exhaust_speed; epoch[i] = b.epoch; area[i] = b.initial_area;
    }
    BurnInterval interval(size_t i, double start, double end) const {
        return {segment[i], external[i], epoch[i], start, end, fuel[i], t0_force[i], t1_force[i],
                exhaust[i], area[i], false};
    }
};

template<class Method>
SimError advance_batch(const SimConfig& cfg, const GravityField& field, const ControllerStore& cs, ThreadPool& pool,
                       const EntityTable& e, double t0, double end, const std::vector<uint8_t>& selected,
                       OrbitUpdates& results, std::vector<WorkerScratch>& workers,
                       const std::vector<size_t>& offsets, std::vector<size_t>& event_counts,
                       std::span<SimEvent> event_storage) {
    // The last RK stage and the derivative at the accepted state share the same epoch.
    std::array<GravitySourcesSoA, Method::stages> sources;
    for (int j = 0; j < Method::stages; ++j)
        if (!field.sample_sources(std::lerp(t0, end, Method::c[j]), sources[j])) return SimError::OutOfRange;
    const double h = end - t0;
    pool.parallel_for(e.count(), std::clamp<size_t>(cfg.chunk_size, 1, width), [&](uint32_t w, size_t first, size_t last) {
        auto& ws = workers[w];
        Stages<width> s;
        for (size_t block = first; block < last; block += width) {
            const size_t stop = std::min(block + width, last);
            size_t indices[width], n = 0;
            BurnColumns burns;
            auto fallback = [&](size_t i, const OrbitInput& in) {
                OrbitSamples none;
                OrbitResult out;
                OrbitEvents events{event_storage.subspan(offsets[i], offsets[i+1] - offsets[i])};
                auto err = propagate<Method>(cfg, field, in, t0, end, out, none, &ws, &events);
                if (err != SimError::Ok) ws.first_error = err;
                else { results.store(i, out); event_counts[i] = events.count; }
            };
            for (size_t i = block; i < stop; ++i) {
                if (!selected[i]) continue;
                auto in = orbit_input(e, cs, i);
                auto b = burn_interval(in, in.active, t0, end, in.state.fuel);
                // Split nonsmooth intervals per body, including right-end events.
                if (in.apply_initial_events || h > cfg.max_dt_s || in.dt < h * .5 || b.end < end || b.depletes ||
                    (in.pending && in.pending->epoch <= end) ||
                    (in.active && in.active->next(t0, in.active->epoch, INFINITY) <= end) ||
                    (in.external && in.external->end_time_s == end)) {
                    fallback(i, in);
                    continue;
                }
                burns.set(n, in, b); indices[n] = i;
                s.load(n++, in.state);
            }
            if (!n) continue;
            auto eval = [&](int j, double t) {
                ws.force_evaluations += n;
                const auto& src = sources[std::min(j, Method::stages - 1)];
                return forces(s, j, n, src, [&](size_t i, Vec3d& a) {
                    if (!burns.segment[i] && !burns.external[i]) return SimError::Ok;
                    auto b = burns.interval(i, t0, end);
                    return b.acceleration(t, s.state(i, b.fuel(t)), burns.dry[i], field, src, a);
                });
            };
            auto err = stages<Method, 0, Method::stages>(s, n, t0, end, eval);
            if (err != SimError::Ok) { ws.first_error = err; continue; }
            for (size_t lane = 0; lane < n; ++lane) {
                double error = step_error<Method>(s, lane, h, cfg);
                if (!(error <= 1)) {
                    ++ws.rejected_substeps;
                    fallback(indices[lane], orbit_input(e, cs, indices[lane]));
                } else {
                    const auto b = burns.interval(lane, t0, end);
                    results.store(indices[lane], result(s, lane, b.fuel(end), next_h<Method>(error, h, cfg)));
                    ++ws.total_substeps;
                }
            }
        }
    });
    for (const auto& ws : workers) if (ws.first_error != SimError::Ok) return ws.first_error;
    return SimError::Ok;
}

size_t plan_event_bound(const OrbitPlan* plan, double start, double end) {
    if (!plan) return 0;
    // At most one impulse per segment start and one completion per plan.
    auto first = std::lower_bound(plan->starts.begin(), plan->starts.end(), start,
        [plan](double offset, double t) { return plan->epoch + offset < t; });
    auto last = std::upper_bound(first, plan->starts.end(), end,
        [plan](double t, double offset) { return t < plan->epoch + offset; });
    return static_cast<size_t>(last - first) + (start <= plan->end() && plan->end() <= end);
}
} // namespace

void OrbitSamples::write(const OrbitState& state) {
    double* row = states + cursor * components;
    row[0] = state.p.x; row[1] = state.p.y; row[2] = state.p.z;
    row[3] = state.v.x; row[4] = state.v.y; row[5] = state.v.z;
    if (fuel) fuel[cursor] = state.fuel;
    ++cursor;
}

SimError propagate_orbit(const SimConfig& cfg, const GravityField& field, const OrbitInput& in,
                         double t0, double end, OrbitResult& out, OrbitSamples samples, AdaptiveTrail* trail) {
    double previous = t0;
    for (size_t i = 0; i < samples.count; ++i) {
        if (!std::isfinite(samples.times[i]) || samples.times[i] < previous) return SimError::InvalidArgument;
        previous = samples.times[i];
    }
    if (end < previous || !field.covers(t0, end)) return SimError::OutOfRange;
    if (cfg.integrator == IntegratorKind::Dop853)
        return propagate<rk::Dop853>(cfg, field, in, t0, end, out, samples, nullptr, nullptr, trail);
    return propagate<rk::Dopri54>(cfg, field, in, t0, end, out, samples, nullptr, nullptr, trail);
}

void OrbitUpdates::resize(size_t n) {
    for (auto* columns : {&p, &v, &g, &thrust})
        for (auto& column : *columns) column.resize(n);
    fuel.resize(n); dt.resize(n);
}

void OrbitUpdates::store(size_t i, const OrbitResult& r) {
    p[0][i] = r.state.p.x; p[1][i] = r.state.p.y; p[2][i] = r.state.p.z;
    v[0][i] = r.state.v.x; v[1][i] = r.state.v.y; v[2][i] = r.state.v.z;
    g[0][i] = r.gravity.x; g[1][i] = r.gravity.y; g[2][i] = r.gravity.z;
    thrust[0][i] = r.thrust.x; thrust[1][i] = r.thrust.y; thrust[2][i] = r.thrust.z;
    fuel[i] = r.state.fuel; dt[i] = r.dt;
}

SimError OrbitBatch::advance(const SimConfig& cfg, const GravityField& field, const ControllerStore& cs,
        ThreadPool& pool, const EntityTable& e, double t0, double end, EventStream& events, StepStats& stats,
        size_t& count) {
    selected_.resize(e.count());
    event_offsets_.resize(e.count() + 1);
    event_counts_.assign(e.count(), 0);
    size_t bound = 0;
    count = 0;
    for (size_t i = 0; i < e.count(); ++i) {
        selected_[i] = (e.flags[i] & kFlagActive) && uses_orbit_solver(e, i, cfg.integrator);
        count += selected_[i];
        event_offsets_[i] = bound;
        if (selected_[i]) {
            const auto in = orbit_input(e, cs, i);
            bound += plan_event_bound(in.active, t0, end) + plan_event_bound(in.pending, t0, end);
            // With no mid-tick refuelling there is at most one depletion per entity.
            bound += in.state.fuel > 0 && (in.active || in.pending || in.external);
        }
    }
    if (!count) return SimError::Ok;
    event_offsets_.back() = bound;
    event_storage_.resize(bound);
    results_.resize(e.count());
    workers_.resize(pool.thread_count());
    for (auto& ws : workers_) ws.reset();
    auto run = [&]<class Method>() {
        return advance_batch<Method>(cfg, field, cs, pool, e, t0, end, selected_, results_, workers_,
                                     event_offsets_, event_counts_, event_storage_);
    };
    auto err = cfg.integrator == IntegratorKind::Dop853 ? run.template operator()<rk::Dop853>()
                                                        : run.template operator()<rk::Dopri54>();
    if (err != SimError::Ok) return err;
    for (const auto& ws : workers_) {
        stats.total_substeps += ws.total_substeps;
        stats.rejected_substeps += ws.rejected_substeps;
        stats.force_evaluations += ws.force_evaluations;
    }
    for (size_t i = 0; i < e.count(); ++i)
        for (size_t j = 0; j < event_counts_[i]; ++j) events.push(event_storage_[event_offsets_[i] + j]);
    return SimError::Ok;
}

void OrbitBatch::publish(EntityTable& e) const {
    for (size_t i = 0; i < e.count(); ++i) {
        if (!(e.flags[i] & kFlagActive)) continue;
        const auto& r = results_;
        e.x[i] = r.p[0][i]; e.y[i] = r.p[1][i]; e.z[i] = r.p[2][i];
        e.vx[i] = r.v[0][i]; e.vy[i] = r.v[1][i]; e.vz[i] = r.v[2][i];
        e.fuel_mass_kg[i] = r.fuel[i]; e.dt_s[i] = r.dt[i];
        e.gx[i] = r.g[0][i]; e.gy[i] = r.g[1][i]; e.gz[i] = r.g[2][i];
        e.tx[i] = r.thrust[0][i]; e.ty[i] = r.thrust[1][i]; e.tz[i] = r.thrust[2][i];
        e.ax[i] = e.gx[i] + e.tx[i];
        e.ay[i] = e.gy[i] + e.ty[i];
        e.az[i] = e.gz[i] + e.tz[i];
    }
}
} // namespace cde2::sim
