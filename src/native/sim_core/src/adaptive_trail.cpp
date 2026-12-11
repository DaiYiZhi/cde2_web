#include "adaptive_trail.h"

#include <algorithm>
#include <numbers>
#include <numeric>
#include <queue>

namespace cde2::sim {
namespace {
double turn(Vec3d a, Vec3d b) {
    if (a.norm_sq() <= 1e-18 || b.norm_sq() <= 1e-18) return 0;
    return std::atan2(a.cross(b).norm(), a.dot(b));
}

OrbitState relative(const GravityField& field, const TrailNode& node, int source) {
    if (source < 0) return node.state;
    Vec3d p, v;
    if (!field.sample_body(node.t, source, p, v)) throw SimError::OutOfRange;
    return {node.state.p - p, node.state.v - v, node.state.fuel};
}

double angle_limit(const Cde2AdaptivePredictionRequest& r) {
    return r.max_angle_rad > 0 ? r.max_angle_rad : (r.sampling_mode ? .45 : .06);
}
double error_limit(const Cde2AdaptivePredictionRequest& r) {
    return r.rel_chord_tol > 0 ? r.rel_chord_tol : (r.sampling_mode ? 1e-4 : 5e-4);
}

double interval_error(const OrbitState& a, const OrbitState& m, const OrbitState& b,
                      double h, bool polar, bool hermite, double angle, double tol) {
    Vec3d deviation = (m.p - a.p) - (b.p - a.p) * .5;
    if (hermite) deviation = deviation - (a.v - b.v) * (h / 8);
    // For a cubic bound the local error at periapsis, including segments
    // whose outer endpoint is already appreciably farther from the primary.
    const double scale = hermite ? std::max(1., m.p.norm()) : std::max({1., a.p.norm(), m.p.norm(), b.p.norm()});
    return std::max({turn(a.v, b.v) / angle, polar ? turn(a.p, b.p) / angle : 0.,
                     deviation.norm() / (tol * scale)});
}

void write(Cde2AdaptivePredictionRequest& r, size_t i, const TrailNode& node) {
    r.out_times_s[i] = node.t;
    const auto& [p,v,fuel] = node.state;
    const double row[]{p.x, p.y, p.z, v.x, v.y, v.z};
    std::copy_n(row, 6, r.out_states + i*6);
    if (r.out_fuel_kg) r.out_fuel_kg[i] = fuel;
}
} // namespace

bool valid_trail_request(const Cde2AdaptivePredictionRequest& r, double start) {
    return std::isfinite(start) && std::isfinite(r.min_horizon_s) && r.min_horizon_s >= 0 &&
        std::isfinite(r.max_horizon_s) && r.max_horizon_s >= r.min_horizon_s &&
        std::isfinite(start + r.max_horizon_s) && std::isfinite(r.max_turns) && r.max_turns >= 0 &&
        std::isfinite(r.max_angle_rad) && r.max_angle_rad >= 0 && std::isfinite(r.rel_chord_tol) &&
        r.rel_chord_tol >= 0 && r.sampling_mode <= 1 && r.coast <= 1 && r.out_states && r.out_times_s &&
        r.capacity >= 2 && r.capacity <= PTRDIFF_MAX / (6 * sizeof(double));
}

OrbitState TrailStep::at(double t) const {
    if (t == a.t) return a.state;
    if (t == b.t) return b.state;
    const double h = b.t - a.t, u = (t - a.t) / h;
    const double fuel = std::lerp(a.state.fuel, b.state.fuel, u) +
        4*u*(1-u)*(mid_fuel - std::midpoint(a.state.fuel, b.state.fuel));
    if (dop853) {
        double y[6]{};
        for (int j = 6; j >= 0; --j)
            for (int d = 0; d < 6; ++d) y[d] = (y[d] + f[j][d]) * (j % 2 ? 1-u : u);
        return {a.state.p + Vec3d{y[0], y[1], y[2]}, a.state.v + Vec3d{y[3], y[4], y[5]}, fuel};
    }
    // Quintic position with prescribed p,v,a at both ends. Form the
    // coefficients from displacements to preserve precision far from the origin.
    const auto c1 = a.state.v*h, c2 = acc0*(.5*h*h);
    const auto dp = (b.state.p-a.state.p) - c1 - c2;
    const auto dv = (b.state.v-a.state.v)*h - c2*2;
    const auto da = (acc1-acc0)*(h*h);
    const auto c3 = dp*10 - dv*4 + da*.5;
    const auto c4 = dp*(-15) + dv*7 - da;
    const auto c5 = dp*6 - dv*3 + da*.5;
    return {a.state.p + (c1 + (c2 + (c3 + (c4 + c5*u)*u)*u)*u)*u,
            (c1 + (c2*2 + (c3*3 + (c4*4 + c5*(5*u))*u)*u)*u)*(1/h), fuel};
}

AdaptiveTrail::AdaptiveTrail(Cde2AdaptivePredictionRequest& r, const GravityField& field, TrailNode start)
    : r_(r), field_(field), anchor_(start), last_(start), min_end_(start.t + r.min_horizon_s),
      goal_(2*std::numbers::pi*r.max_turns),
      angle_(angle_limit(r)), tol_(error_limit(r)) {
    emit(start, 0);
}

int AdaptiveTrail::primary(const TrailNode& node) const {
    GravitySourcesSoA sources;
    if (!field_.sample_sources(node.t, sources)) throw SimError::OutOfRange;
    int best = -1;
    double strength = -1;
    for (uint32_t k = 0; k < sources.count; ++k) {
        if (sources.mu[k] <= 0) continue;
        const Vec3d p{sources.x[k], sources.y[k], sources.z[k]};
        const double g = sources.mu[k] / ((node.state.p-p).norm_sq() + sources.softening_sq);
        if (g > strength) { best = static_cast<int>(sources.body_index[k]); strength = g; }
    }
    return best;
}

TrailNode AdaptiveTrail::sample(double t) const {
    const auto it = std::lower_bound(steps_.begin(), steps_.end(), t,
        [](const TrailStep& s, double time) { return s.b.t < time; });
    return {t, it->at(t)};
}

void AdaptiveTrail::emit(TrailNode node, double swept, bool right) {
    const bool replace = r_.out_count && r_.out_times_s[r_.out_count-1] == node.t && !right;
    if (!replace && r_.out_count == r_.capacity) {
        r_.truncated = 1;
        stopped_ = true;
        return;
    }
    const size_t i = replace ? r_.out_count-1 : r_.out_count++;
    write(r_, i, node);
    r_.out_swept_rad = anchor_angle_ = swept;
    anchor_ = node;
}

void AdaptiveTrail::finish(bool truncated) {
    if (!stopped_) {
        emit(last_, swept_);
        if (truncated) r_.truncated = 1;
        stopped_ = true;
    }
}

void AdaptiveTrail::boundary(TrailNode right) {
    if (r_.truncated) return;
    const bool kink = (right.state.v - last_.state.v).norm_sq() > 0;
    emit(last_, swept_);
    emit(right, swept_, kink && r_.sampling_mode == 1);
    last_ = right;
}

void AdaptiveTrail::accept(TrailNode a, TrailNode b, int source, double delta) {
    const double next_angle = swept_ + delta;
    if (last_.t > anchor_.t) {
        const auto m = sample(std::midpoint(anchor_.t, b.t));
        const double error = interval_error(relative(field_, anchor_, source), relative(field_, m, source),
            relative(field_, b, source), b.t-anchor_.t, source >= 0, r_.sampling_mode, angle_, tol_);
        if (error > 1 || next_angle - anchor_angle_ > angle_) emit(a, swept_);
    }
    if (r_.out_count == r_.capacity && r_.out_times_s[r_.out_count-1] < b.t) {
        stopped_ = true;
        r_.truncated = 1;
        return;
    }
    last_ = b;
    swept_ = next_angle;
    if (b.t >= min_end_ && goal_ > 0 && swept_ >= goal_) finish();
}

void AdaptiveTrail::refine(const DenseOutput& dense) {
    auto& current = steps_.back();
    if (!current.dop853 && dense) {
        const auto err = dense(current);
        if (err != SimError::Ok) throw err;
    }
}

void AdaptiveTrail::sweep(TrailNode a, TrailNode b, int source, const DenseOutput& dense, unsigned depth) {
    if (stopped_ || a.t == b.t) return;
    if (a.t < min_end_ && min_end_ < b.t) {
        refine(dense);
        auto middle = sample(min_end_);
        sweep(a, middle, source, dense, depth);
        sweep(middle, b, source, dense, depth);
        return;
    }
    const auto ra = relative(field_, a, source), rb = relative(field_, b, source);
    auto m = sample(std::midpoint(a.t, b.t));
    const auto rm = relative(field_, m, source);
    if (depth < 8 && b.t-a.t > 1e-9*std::max(1., std::abs(a.t)) &&
        interval_error(ra, rm, rb, b.t-a.t, source >= 0, r_.sampling_mode, angle_, tol_) > 1) {
        refine(dense);
        m = sample(m.t);
        sweep(a, m, source, dense, depth+1);
        sweep(m, b, source, dense, depth+1);
        return;
    }
    double delta = source < 0 ? 0 : turn(ra.p, rb.p);
    if (a.t >= min_end_ && goal_ > swept_ && swept_ + delta >= goal_) {
        refine(dense);
        double lo = a.t, hi = b.t;
        for (double t = std::midpoint(lo,hi); lo < t && t < hi; t = std::midpoint(lo,hi)) {
            if (swept_ + turn(ra.p, relative(field_, sample(t), source).p) < goal_) lo = t;
            else hi = t;
        }
        b = sample(hi);
        delta = turn(ra.p, relative(field_, b, source).p);
    }
    accept(a, b, source, delta);
}

void AdaptiveTrail::step(const TrailStep& step, const DenseOutput& dense) {
    steps_.push_back(step);
    int source = primary(step.a);
    TrailNode a = step.a;
    // Check both halves so an encounter may enter and leave a sphere of
    // influence in one RK step. Localize each change with the accepted orbit.
    for (const double probe : {std::midpoint(step.a.t, step.b.t), step.b.t}) {
        int next = primary(sample(probe));
        if (next == source) continue;
        refine(dense);
        next = primary(sample(probe));
        while (source != next) {
            double lo = a.t, hi = probe;
            for (double t = std::midpoint(lo,hi); lo < t && t < hi; t = std::midpoint(lo,hi)) {
                if (primary(sample(t)) == source) lo = t; else hi = t;
            }
            auto cut = sample(hi);
            sweep(a, cut, source, dense);
            if (stopped_) return;
            boundary(cut);
            a = cut;
            source = primary(cut);
        }
    }
    sweep(a, step.b, source, dense);
    const double oldest = std::midpoint(anchor_.t, last_.t);
    while (steps_.size() > 1 && steps_.front().b.t < oldest) steps_.pop_front();
}

SimError sample_body_trail(const GravityField& field, uint32_t body, double start, double end,
                           Cde2AdaptivePredictionRequest& r) {
    if (!field.covers(start,end)) return SimError::OutOfRange;
    auto node = [&](double t) {
        TrailNode n{t, {}};
        if (!field.sample_body(t, body, n.state.p, n.state.v)) throw SimError::OutOfRange;
        return n;
    };
    const auto first = node(start), last = node(end);
    write(r, r.out_count++, first);
    if (start == end) return SimError::Ok;
    GravitySourcesSoA src;
    if (!field.sample_sources(start, src)) return SimError::OutOfRange;
    double mu = 0;
    for (uint32_t i = 0; i < src.count; ++i) if (src.body_index[i] == body) mu = src.mu[i];
    int parent = -1;
    for (uint32_t i = 0; i < src.count; ++i)
        if (src.mu[i] > mu) { parent = static_cast<int>(src.body_index[i]); break; }
    const double angle = angle_limit(r), tol = error_limit(r);
    struct SegmentError {
        TrailNode a, m, b;
        double error;
        bool operator<(const SegmentError& other) const { return error < other.error; }
    };
    std::priority_queue<SegmentError> queue;
    auto add = [&](TrailNode a, TrailNode b) {
        const auto m = node(std::midpoint(a.t,b.t));
        auto ra = relative(field,a,parent), rm = relative(field,m,parent), rb = relative(field,b,parent);
        double err = interval_error(ra, rm, rb, b.t-a.t, true, r.sampling_mode, angle, tol);
        if (parent >= 0)
            err = std::max(err,interval_error(a.state,m.state,b.state,b.t-a.t,false,r.sampling_mode,angle,tol));
        // Instantaneous angular rate distinguishes complete revolutions whose
        // endpoints and midpoint happen to coincide.
        const auto rate = [](const OrbitState& s) { return s.p.cross(s.v).norm()/std::max(1.,s.p.norm_sq()); };
        err = std::max(err, (b.t-a.t)*std::min({rate(ra),rate(rm),rate(rb)})/angle);
        if ((a.state.p-b.state.p).norm_sq() == 0 && (m.state.p-a.state.p).norm_sq() == 0 &&
            a.state.v.norm_sq() == 0 && m.state.v.norm_sq() == 0 && b.state.v.norm_sq() == 0) err = 0;
        if (m.t > a.t && m.t < b.t && err > 1) queue.push({a,m,b,err});
    };
    add(first,last);
    std::vector<TrailNode> interior;
    while (!queue.empty() && interior.size() < r.capacity-2) {
        const auto s = queue.top();
        queue.pop();
        interior.push_back(s.m);
        add(s.a,s.m);
        add(s.m,s.b);
    }
    std::sort(interior.begin(), interior.end(), [](const auto& a, const auto& b) { return a.t < b.t; });
    for (const auto& n : interior) write(r, r.out_count++, n);
    write(r, r.out_count++, last);
    return SimError::Ok;
}
} // namespace cde2::sim
