#pragma once

#include "orbit_plan.h"

#include <deque>

namespace cde2::sim {

struct TrailNode {
    double t;
    OrbitState state;
};

// Owned interpolation data for one accepted RK step. Keeping the recent steps
// lets a merged output segment check its actual time midpoint.
struct TrailStep {
    TrailNode a, b;
    Vec3d acc0{}, acc1{};
    double mid_fuel = 0;
    bool dop853 = false;
    double f[7][6]{};
    OrbitState at(double t) const;
};

bool valid_trail_request(const Cde2AdaptivePredictionRequest& r, double start);

class AdaptiveTrail {
public:
    using DenseOutput = std::function<SimError(TrailStep&)>;
    AdaptiveTrail(Cde2AdaptivePredictionRequest&, const GravityField&, TrailNode start);
    void step(const TrailStep&, const DenseOutput& dense = {});
    void boundary(TrailNode right);
    void finish(bool truncated = false);
    bool done() const { return stopped_; }
    bool ended_at(double t) const { return !r_.truncated && last_.t == t; }

private:
    int primary(const TrailNode&) const;
    void sweep(TrailNode a, TrailNode b, int source, const DenseOutput&, unsigned depth = 0);
    void refine(const DenseOutput&);
    void accept(TrailNode a, TrailNode b, int source, double angle);
    void emit(TrailNode node, double swept, bool right = false);
    TrailNode sample(double t) const;

    Cde2AdaptivePredictionRequest& r_;
    const GravityField& field_;
    std::deque<TrailStep> steps_;
    TrailNode anchor_, last_;
    double min_end_, goal_, angle_, tol_, swept_ = 0, anchor_angle_ = 0;
    bool stopped_ = false;
};

SimError sample_body_trail(const GravityField&, uint32_t body, double start, double end,
                           Cde2AdaptivePredictionRequest&);
SimError propagate_feedback_trail(const SimConfig&, const GravityField&, const ControllerStore&,
    const TargetSnapshotView&, const OrbitInput&, uint32_t controller_slot, double start, double end,
    AdaptiveTrail&);
} // namespace cde2::sim
