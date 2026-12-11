#pragma once

#include "cde2_sim/abi.h"
#include "cde2_sim/integrator.h"
#include "../../jolt_consumer/flight_core/plan.h"

namespace cde2::sim {

class OrbitPlan : public PlanGeometry {
public:
    static std::shared_ptr<const OrbitPlan> compile(const Cde2ManeuverPlan& input, double epoch);
    static std::shared_ptr<const OrbitPlan> compile(std::span<const OpenLoopSegment> segments, double epoch);
    double epoch;
    double end() const noexcept { return epoch + events.back(); }
    const Segment* burn_at(double t) const noexcept;
    const Segment* impulse_at(double t) const noexcept;
    bool fits_fuel_budget(double dry, double fuel, double max_thrust) const noexcept;
    ThrustEval evaluate(double t, const Vec3d& p, const Vec3d& v, double dry, double fuel, double max_thrust,
                        const GravityField* field) const noexcept;

private:
    using PlanGeometry::PlanGeometry;
};

struct OrbitState {
    Vec3d p, v;
    double fuel;
};

struct OrbitInput {
    OrbitState state;
    double dry, max_thrust, isp, dt;
    EntityId id;
    const ExternalThrustParams* external;
    const OrbitPlan* active;
    const OrbitPlan* pending;
    bool apply_initial_events;
    bool check_candidate_budget = false;
};

struct OrbitResult {
    OrbitState state;
    double dt;
    Vec3d gravity, thrust;
};

struct OrbitSamples {
    const double* times = nullptr;
    size_t count = 0, cursor = 0;
    double* states = nullptr;
    double* fuel = nullptr;
    void write(const OrbitState& state);
};

OrbitInput orbit_input(const EntityTable&, const ControllerStore&, size_t slot);
bool uses_orbit_solver(const EntityTable&, size_t slot, IntegratorKind kind);

struct OrbitEvents {
    std::span<SimEvent> buffer;
    size_t count = 0;
    void push(const SimEvent& event) { buffer[count++] = event; }
};

struct BurnInterval {
    const Segment* segment = nullptr;
    const ExternalThrustParams* external = nullptr;
    double epoch = 0, start = 0, end = 0;
    double fuel_start = 0, thrust_start = 0, thrust_end = 0, exhaust_speed = 1;
    double initial_area = -1;  ///< Prefix integral at interval start when the engine does not clip the curve.
    bool depletes = false;
    double thrust(double t) const noexcept;
    double fuel(double t) const noexcept;
    SimError acceleration(double t, const OrbitState& state, double dry, const GravityField& field,
                          const GravitySourcesSoA& sources, Vec3d& out) const noexcept;
};

BurnInterval burn_interval(const OrbitInput&, const OrbitPlan* active, double t, double limit, double fuel);
SimError apply_plan_impulse(const OrbitPlan* plan, const OrbitInput&, double t, OrbitState& state,
                           const GravityField&, OrbitEvents* events);

} // namespace cde2::sim
