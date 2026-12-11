#pragma once

#include "orbit_plan.h"

namespace cde2::sim {

class AdaptiveTrail;
SimError propagate_orbit(const SimConfig&, const GravityField&, const OrbitInput&, double t0, double end,
                         OrbitResult&, OrbitSamples samples = {}, AdaptiveTrail* trail = nullptr);

struct OrbitUpdates {
    std::vector<double> p[3], v[3], g[3], thrust[3], fuel, dt;
    void resize(size_t);
    void store(size_t, const OrbitResult&);
};

class OrbitBatch {
public:
    // Staged results are published only after every participating entity has succeeded.
    SimError advance(const SimConfig&, const GravityField&, const ControllerStore&, ThreadPool&, const EntityTable&,
                     double t0, double end, EventStream&, StepStats&, size_t& selected);
    void publish(EntityTable&) const;
    const uint8_t* selected() const { return selected_.data(); }
    OrbitUpdates& updates() { return results_; }
private:
    OrbitUpdates results_;
    std::vector<size_t> event_offsets_, event_counts_;
    std::vector<SimEvent> event_storage_;
    std::vector<uint8_t> selected_;
    std::vector<WorkerScratch> workers_;
};

} // namespace cde2::sim
