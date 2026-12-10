#pragma once

#include <cstdint>
#include <vector>

#include "cde2_sim/gravity_field.h"
#include "cde2_sim/types.h"

namespace cde2::sim {

class EntityTable;

/// Controller type tag stored per entity (uint8_t in EntityTable::controller_kind).
/// Evaluated in homogeneous POD batches — NEVER per-entity virtual calls in hot loops.
enum class ControllerKind : uint8_t {
    Coast = 0,              ///< Zero thrust.
    ExternalThrust = 1,     ///< Constant or externally commanded thrust vector (from AI / Ship System).
    OpenLoopPlan = 2,       ///< Multi-segment burn/impulse plan (100% compatible with Web ManeuverPlan).
    ClosedLoopGuidance = 3, ///< Homing / ProNav / APN / Pursuit / Intercept targeting another EntityId.
};

enum class GuidanceLaw : uint8_t {
    PurePursuit = 0,
    ProportionalNav = 1,     ///< Classical 3D True Proportional Navigation (N * V_c * omega_los).
    AugmentedProNav = 2,     ///< APN accounting for estimated target acceleration (Phase 2).
    ZeroEffortMiss = 3,      ///< ZEM / optimal intercept guidance (Phase 2).
    BrakeToTarget = 4,       ///< Rendezvous / relative-velocity nulling (Phase 2).
};

struct ExternalThrustParams {
    Vec3d thrust_dir_inertial{1.0, 0.0, 0.0}; ///< Unit vector in inertial frame.
    double throttle = 0.0;                    ///< [0, 1] fraction of entity's max_thrust_n.
    double end_time_s = 0.0;                  ///< Cutoff time (<= 0 means continuous until changed).
};

struct ClosedLoopGuidanceParams {
    EntityId target = kInvalidEntity;
    GuidanceLaw law = GuidanceLaw::ProportionalNav;
    double nav_gain = 4.0;          ///< Effective navigation constant N (typically 3..5).
    double max_throttle = 1.0;      ///< [0, 1] throttle limit.
    double cutoff_range_m = 0.0;    ///< Stop thrusting within this range (or hand off to fuze).
    double max_burn_time_s = 0.0;   ///< 0 = unlimited while fuel remains.
    double start_time_s = 0.0;
};

/// Compact open-loop segment descriptor for Web maneuver compatibility (Phase 2 full curve support).
struct OpenLoopSegment {
    double start_s = 0.0;
    double duration_s = 0.0;
    double thrust_n = 0.0;
    double isp_s = 300.0;
    double delta_v_m_s = 0.0;
    uint8_t is_impulse = 0;
    uint8_t frame_mode = 0;         ///< 0=Inertial, 1=RTN, 2=VNB
    uint32_t reference_body = 0;    ///< Gravity source index for RTN/VNB
    Vec3d direction{1.0, 0.0, 0.0};
};

struct OpenLoopPlanInstance {
    double epoch_s = 0.0;
    uint32_t segment_offset = 0;
    uint32_t segment_count = 0;
    uint32_t applied_impulse_mask = 0; // Bitmask / index for impulses already fired
};

/// Result of evaluating one entity's propulsion/controller at `(t, pos, vel, dry_m, fuel_m)`.
struct ThrustEval {
    Vec3d accel_m_s2{};
    double mass_flow_kg_s = 0.0; ///< Positive rate (-dm/dt) when burning fuel.
    bool active = false;
};

/// Immutable start-of-step (or post-step read-only) view of all entities so closed-loop
/// guidance targeting another entity NEVER creates write-write races or Union-Find serial groups!
struct TargetSnapshotView {
    const EntityTable* entities = nullptr;
    double t_snapshot_s = 0.0;
    bool use_current_state = false; ///< false during step() (reads prev_*), true during predict_batch().

    /// Second-order extrapolate target position/velocity at time `t` from read-only snapshot state.
    bool sample_target(EntityId target, double t, Vec3d& pos_m, Vec3d& vel_m_s, Vec3d& acc_m_s2) const noexcept;
};

/// Pool-backed POD storage for all active entity controllers.
class ControllerStore {
public:
    void clear();

    uint32_t set_external_thrust(const ExternalThrustParams& params);
    uint32_t set_closed_loop(const ClosedLoopGuidanceParams& params);
    uint32_t set_open_loop_plan(double epoch_s, const OpenLoopSegment* segments, uint32_t count);
    /// Capacities of the external, guidance, plan and segment stores (in elements).
    std::array<size_t, 4> capacities() const noexcept {
        return {external_.capacity(), guidance_.capacity(), plans_.capacity(), plan_segments_.capacity()};
    }

    /// Thread-safe, strictly read-only thrust evaluation called inside integrator stages.
    ThrustEval evaluate(
        uint8_t kind,
        uint32_t slot,
        double t,
        const Vec3d& pos_m,
        const Vec3d& vel_m_s,
        double dry_mass_kg,
        double fuel_mass_kg,
        double max_thrust_n,
        double isp_s,
        const GravityField* gravity,
        const TargetSnapshotView& targets) const noexcept;

    /// Next deterministic discontinuity time in `(t_now, t_limit]` for an entity's controller
    /// (e.g. open-loop segment start/end or external thrust cutoff). Returns `t_limit` if none.
    double next_event_time(uint8_t kind, uint32_t slot, double t_now, double t_limit) const noexcept;

    const std::vector<ExternalThrustParams>& external_thrusts() const noexcept { return external_; }
    const std::vector<ClosedLoopGuidanceParams>& closed_loops() const noexcept { return guidance_; }

private:
    friend class SimWorld;
    void release(ControllerKind kind, uint32_t slot) noexcept;
    std::vector<ExternalThrustParams> external_;
    std::vector<ClosedLoopGuidanceParams> guidance_;
    std::vector<OpenLoopPlanInstance> plans_;
    std::vector<OpenLoopSegment> plan_segments_;
    std::vector<uint32_t> free_external_, free_guidance_, free_plans_;
    size_t dead_segments_ = 0;
};

} // namespace cde2::sim
