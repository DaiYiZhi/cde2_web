#include "orbit_plan.h"

#include <bit>
#include <numeric>

namespace cde2::sim {

namespace {
template<class T, class U>
std::vector<T> copy_records(const U* data, size_t count, size_t limit) {
    static_assert(std::is_layout_compatible_v<T, U>);
    if (count > limit || (count && !data)) throw std::invalid_argument("invalid maneuver buffer");
    std::vector<T> copy;
    copy.reserve(count);
    for (size_t i = 0; i < count; ++i) copy.push_back(std::bit_cast<T>(data[i]));
    return copy;
}

SimError direction(const Segment& s, double elapsed, const OrbitState& state, double t,
                   const GravityField* field, const GravitySourcesSoA* sources, Vec3d& out) {
    double ref[6];
    if (s.data.frame) {
        const auto body = static_cast<uint32_t>(s.data.reference);
        uint32_t row = 0;
        while (sources && row < sources->count && sources->body_index[row] != body) ++row;
        if (sources && row < sources->count) {
            ref[0] = sources->x[row]; ref[1] = sources->y[row]; ref[2] = sources->z[row];
            ref[3] = sources->vx[row]; ref[4] = sources->vy[row]; ref[5] = sources->vz[row];
        } else {
            Vec3d p, v;
            if (!field || !field->sample_body(t, body, p, v)) return SimError::NotFound;
            ref[0] = p.x; ref[1] = p.y; ref[2] = p.z;
            ref[3] = v.x; ref[4] = v.y; ref[5] = v.z;
        }
    }
    Vec unit;
    if (s.direction_at(elapsed, {state.p.x, state.p.y, state.p.z},
                       {state.v.x, state.v.y, state.v.z}, s.data.frame ? ref : nullptr, unit))
        return SimError::InvalidArgument;
    out = {unit[0], unit[1], unit[2]};
    return SimError::Ok;
}
} // namespace

std::shared_ptr<const OrbitPlan> OrbitPlan::compile(const Cde2ManeuverPlan& input, double epoch) {
    if (!std::isfinite(epoch)) throw std::invalid_argument("invalid epoch");
    auto segments = copy_records<FCSegment>(input.segments, input.segment_count, 128);
    auto thrust = copy_records<FCThrustKey>(input.thrust, input.thrust_count, 128 * 256);
    auto directions = copy_records<FCDirectionKey>(input.directions, input.direction_count, 128 * 256);
    auto plan = std::shared_ptr<OrbitPlan>(new OrbitPlan(segments.data(), segments.size(), thrust.data(),
        thrust.size(), directions.data(), directions.size()));
    plan->epoch = epoch;
    double previous = epoch;
    for (double offset : plan->events) {
        const double at = epoch + offset;
        if (!std::isfinite(at) || (offset > 0 && at <= previous))
            throw std::invalid_argument("indistinguishable maneuver times");
        previous = at;
    }
    const Segment* preceding = nullptr;
    for (auto& s : plan->segments) {
        std::vector<double> offsets{s.data.duration};
        for (const auto& key : s.thrust) offsets.push_back(key.t);
        for (const auto& key : s.direction) offsets.push_back(key.t);
        std::sort(offsets.begin(), offsets.end());
        double last_offset = 0, last_time = epoch + s.data.start;
        for (double offset : offsets) {
            if (offset == last_offset) continue;
            double at = epoch + (s.data.start + offset);
            if (!(at > last_time)) throw std::invalid_argument("unrepresentable segment interval");
            last_offset = offset; last_time = at;
        }
        if ((!s.data.kind && (s.data.mode == 2 || !s.thrust.empty())) ||
            (s.data.frame && (s.data.reference < 0 || s.data.mode == 1)) ||
            (s.data.mode != 2 && !s.direction.empty()) ||
            (preceding && !s.data.kind && !preceding->data.kind && preceding->data.start == s.data.start))
            throw std::invalid_argument("invalid maneuver segment");
        Vec unit{s.data.vector[0], s.data.vector[1], s.data.vector[2]};
        if (s.data.mode == 0 && !normalize(unit)) throw std::invalid_argument("zero direction");
        Vec last{};
        for (auto& key : s.direction) {
            Vec v{key.x, key.y, key.z};
            if (!normalize(v) || dot(last, v) < -1 + 1e-10)
                throw std::invalid_argument("undefined direction interpolation");
            key.x = v[0]; key.y = v[1]; key.z = v[2]; last = v;
        }
        for (double area : s.integral)
            if (!std::isfinite(area)) throw std::invalid_argument("nonfinite thrust integral");
        preceding = &s;
    }
    return plan;
}

const Segment* OrbitPlan::burn_at(double t) const noexcept {
    const int i = index(t, epoch);
    if (i < 0) return nullptr;
    const auto& s = segments[i];
    return s.data.kind && t < s.end_at(epoch) ? &s : nullptr;
}

std::shared_ptr<const OrbitPlan> OrbitPlan::compile(std::span<const OpenLoopSegment> segments, double epoch) {
    std::vector<Cde2PlanSegment> rows;
    std::vector<Cde2ThrustKey> keys;
    for (const auto& s : segments) {
        // Old callers can leave unused, zero-duration burn descriptors in a fixed-capacity buffer.
        if (!s.is_impulse && s.duration_s == 0 && s.thrust_n == 0) continue;
        if (s.is_impulse > 1 || s.reference_body > INT32_MAX || rows.size() == 128)
            throw std::invalid_argument("invalid native maneuver segment");
        Cde2PlanSegment row{};
        row.start = s.start_s; row.duration = s.duration_s; row.isp = s.isp_s; row.dv = s.delta_v_m_s;
        row.kind = !s.is_impulse; row.frame = s.frame_mode; row.reference = static_cast<int32_t>(s.reference_body);
        row.vector[0] = s.direction.x; row.vector[1] = s.direction.y; row.vector[2] = s.direction.z;
        if (row.kind) {
            row.thrust_offset = static_cast<uint32_t>(keys.size()); row.thrust_count = 2;
            keys.push_back({0, s.thrust_n});
            keys.push_back({s.duration_s, s.thrust_n});
        }
        rows.push_back(row);
    }
    if (rows.empty()) return {};
    return compile({rows.data(), rows.size(), keys.data(), keys.size(), nullptr, 0}, epoch);
}

ThrustEval OrbitPlan::evaluate(double t, const Vec3d& p, const Vec3d& v, double dry, double fuel,
                               double max_thrust, const GravityField* field) const noexcept {
    const auto* s = burn_at(t);
    if (!s || fuel <= 0) return {};
    double elapsed = s->elapsed_at(t, epoch);
    double force = std::min(s->thrust_at(elapsed), max_thrust);
    Vec3d dir;
    if (force <= 0 || direction(*s, elapsed, {p, v, fuel}, t, field, nullptr, dir) != SimError::Ok) return {};
    return {dir * (force / (dry + fuel)), force / (s->data.isp * kStandardGravity), true};
}

const Segment* OrbitPlan::impulse_at(double t) const noexcept {
    auto it = std::lower_bound(starts.begin(), starts.end(), t,
        [this](double offset, double at) { return epoch + offset < at; });
    if (it == starts.end() || epoch + *it != t) return nullptr;
    const auto& s = segments[it - starts.begin()];
    return s.data.kind ? nullptr : &s;
}

OrbitInput orbit_input(const EntityTable& e, const ControllerStore& cs, size_t i) {
    const auto kind = static_cast<ControllerKind>(e.controller_kind[i]);
    return {{{e.x[i], e.y[i], e.z[i]}, {e.vx[i], e.vy[i], e.vz[i]}, e.fuel_mass_kg[i]},
        e.dry_mass_kg[i], e.max_thrust_n[i], e.isp_s[i], e.dt_s[i], e.dense_entity[i],
        kind == ControllerKind::ExternalThrust ? &cs.external_thrusts()[e.controller_slot[i]] : nullptr,
        kind == ControllerKind::OpenLoopPlan ? cs.plan_at(e.controller_slot[i]) : nullptr,
        cs.plan_at(e.pending_plan[i]), e.plan_at_start[i] != 0};
}

bool OrbitPlan::fits_fuel_budget(double dry, double fuel, double max_thrust) const noexcept {
    for (const auto& s : segments) {
        const double exhaust = s.data.isp * kStandardGravity;
        if (!s.data.kind) {
            fuel += (dry + fuel) * std::expm1(-s.data.dv / exhaust);
        } else {
            double area = 0;
            for (size_t i = 1; i < s.thrust.size(); ++i) {
                const auto& a = s.thrust[i - 1];
                const auto& b = s.thrust[i];
                double low = std::min(a.value, b.value), high = std::max(a.value, b.value);
                double mean = .5 * low + .5 * high;
                if (low >= max_thrust) mean = max_thrust;
                else if (high > max_thrust)
                    mean = max_thrust - .5 * (max_thrust - low) * ((max_thrust - low) / (high - low));
                area += (b.t - a.t) * mean;
            }
            fuel -= std::max(0., area) / exhaust;
        }
        if (!std::isfinite(fuel) || fuel < -1e-12) return false;
        fuel = std::max(0., fuel);
    }
    return true;
}

bool uses_orbit_solver(const EntityTable& e, size_t i, IntegratorKind method) {
    return e.controller_kind[i] == static_cast<uint8_t>(ControllerKind::OpenLoopPlan) ||
        e.pending_plan[i] != EntityTable::kInvalidSlot || (method == IntegratorKind::Dop853 &&
        e.controller_kind[i] <= static_cast<uint8_t>(ControllerKind::ExternalThrust));
}

double BurnInterval::thrust(double t) const noexcept {
    if (t == end) return thrust_end;
    if (thrust_start == thrust_end) return thrust_start;
    return std::lerp(thrust_start, thrust_end, (t - start) / (end - start));
}

double BurnInterval::fuel(double t) const noexcept {
    if (depletes && t == end) return 0;
    double area = (t - start) * (0.5 * thrust_start + 0.5 * thrust(t));
    if (initial_area >= 0) {
        const double total = segment->impulse(segment->elapsed_at(t, epoch));
        // Close prefix sums lose precision late in a long burn. The local trapezoid
        // is the same analytic integral within this (single linear piece) interval.
        if (initial_area <= total * .5) area = total - initial_area;
    }
    return std::max(0., fuel_start - area / exhaust_speed);
}

BurnInterval burn_interval(const OrbitInput& in, const OrbitPlan* active, double t, double limit, double fuel) {
    BurnInterval b;
    b.start = t;
    b.end = active ? active->next(t, active->epoch, limit) : limit;
    b.fuel_start = fuel;
    if (fuel <= 0) return b;
    if (active) {
        b.segment = active->burn_at(t);
        if (!b.segment) return b;
        b.epoch = active->epoch;
        const auto& s = *b.segment;
        double a = s.thrust_at(s.elapsed_at(t, b.epoch));
        double z = s.thrust_at(s.elapsed_at(b.end, b.epoch));
        // Split at an engine-limit crossing to keep the capped thrust exactly linear.
        if (std::min(a, z) < in.max_thrust && in.max_thrust < std::max(a, z)) {
            double cross = std::lerp(t, b.end, (in.max_thrust - a) / (z - a));
            if (cross > t && cross < b.end) { b.end = cross; z = in.max_thrust; }
        }
        b.thrust_start = std::min(a, in.max_thrust);
        b.thrust_end = std::min(z, in.max_thrust);
        b.exhaust_speed = s.data.isp * kStandardGravity;
        if (std::max(a, z) <= in.max_thrust) b.initial_area = s.impulse(s.elapsed_at(t, b.epoch));
    } else if (in.external) {
        const auto& ext = *in.external;
        if (ext.end_time_s > 0 && t >= ext.end_time_s) return b;
        if (ext.end_time_s > t) b.end = std::min(b.end, ext.end_time_s);
        b.external = &ext;
        b.thrust_start = b.thrust_end = ext.throttle * in.max_thrust;
        b.exhaust_speed = in.isp * kStandardGravity;
    }
    if (b.fuel(b.end) == 0 && b.thrust_start + b.thrust_end > 0) {
        // First representable instant whose integrated trapezoid consumes the available fuel.
        double lo = t, hi = b.end;
        for (double mid = std::midpoint(lo, hi); mid > lo && mid < hi; mid = std::midpoint(lo, hi)) {
            if (b.fuel(mid) > 0) lo = mid; else hi = mid;
        }
        b.thrust_end = b.thrust(hi);
        b.end = hi;
        b.depletes = true;
    }
    return b;
}

SimError BurnInterval::acceleration(double t, const OrbitState& state, double dry, const GravityField& field,
                                    const GravitySourcesSoA& sources, Vec3d& out) const noexcept {
    out = {};
    const double force = thrust(t);
    if (force == 0 && !segment) return SimError::Ok;
    Vec3d dir;
    if (segment) {
        const auto err = direction(*segment, segment->elapsed_at(t, epoch), state, t, &field, &sources, dir);
        if (err != SimError::Ok) return err;
    } else {
        dir = external->thrust_dir_inertial;
    }
    out = dir * (force / (dry + state.fuel));
    return out.is_finite() ? SimError::Ok : SimError::NonFiniteState;
}

SimError apply_plan_impulse(const OrbitPlan* plan, const OrbitInput& in, double t, OrbitState& state,
                           const GravityField& field, OrbitEvents* events) {
    const Segment* s = plan ? plan->impulse_at(t) : nullptr;
    if (!s) return SimError::Ok;
    Vec3d dir;
    auto err = direction(*s, 0, state, t, &field, nullptr, dir);
    if (err != SimError::Ok) return err;
    const double spent = -(in.dry + state.fuel) * std::expm1(-s->data.dv / (s->data.isp * kStandardGravity));
    if (spent > state.fuel + 1e-12) return SimError::OutOfRange;
    const bool had_fuel = state.fuel > 0;
    state.fuel = std::max(0., state.fuel - spent);
    const Vec3d dv = dir * s->data.dv;
    state.v = state.v + dv;
    if (events) {
        events->push({.time_s=t, .kind=EventKind::ImpulseApplied,
            .aux_id=static_cast<uint32_t>(s - plan->segments.data()), .entity_a=in.id,
            .position_m=state.p, .rel_velocity_m_s=dv, .scalar_a=s->data.dv, .scalar_b=state.fuel});
        if (had_fuel && state.fuel == 0)
            events->push({.time_s=t, .kind=EventKind::FuelDepleted, .entity_a=in.id,
                          .position_m=state.p, .rel_velocity_m_s=state.v});
    }
    return SimError::Ok;
}
} // namespace cde2::sim
