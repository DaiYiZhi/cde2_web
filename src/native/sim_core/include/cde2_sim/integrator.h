#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

#include "cde2_sim/commands.h"
#include "cde2_sim/controller.h"
#include "cde2_sim/entity_table.h"
#include "cde2_sim/gravity_field.h"
#include "cde2_sim/thread_pool.h"
#include "cde2_sim/types.h"

namespace cde2::sim {

class OrbitBatch;
struct OrbitUpdates;
/// Cache-line-aligned per-worker scratch & stats so worker threads NEVER share cache lines.
struct alignas(kCacheLineBytes) WorkerScratch {
    GravitySourcesSoA sources{};
    std::vector<SimEvent> events;
    uint64_t total_substeps = 0;
    uint64_t rejected_substeps = 0;
    uint64_t force_evaluations = 0;
    SimError first_error = SimError::Ok;
    EntityId failed_entity = kInvalidEntity;

    void reset() noexcept {
        events.clear();
        total_substeps = 0;
        rejected_substeps = 0;
        force_evaluations = 0;
        first_error = SimError::Ok;
        failed_entity = kInvalidEntity;
    }
};

/// Parallel SoA multi-rate adaptive propagator for 10,000+ maneuvering targets.
///
/// Architectural invariants:
/// 1. Each entity maintains its own adaptive timestep (`EntityTable::dt_s[i]`).
///    One maneuvering missile NEVER shrinks the timestep of the other 9,999 entities.
/// 2. Entities are claimed dynamically in small chunks across `ThreadPool` so heavy
///    burning/close-encounter clusters are automatically load-balanced.
/// 3. Integrator stages only read `GravityField` and `TargetSnapshotView` (strictly const).
/// 4. No full-simulation binary serialization checkpoints per step!
class ParallelIntegrator {
public:
    explicit ParallelIntegrator(const SimConfig& config);
    ~ParallelIntegrator();

    /// Advance all active entities in `entities` from `t_start` to `t_end` in parallel.
    /// Writes updated SoA states in place, aggregates thread-local events into `events_out`,
    /// and populates `stats_out`.
    SimError advance(
        EntityTable& entities,
        const GravityField& gravity,
        const ControllerStore& controllers,
        ThreadPool& pool,
        double t_start,
        double t_end,
        EventStream& events_out,
        StepStats& stats_out,
        bool may_have_plans = true);

    /// Single-entity isolated propagation used by concurrent multi-craft trajectory
    /// preview / Lambert intercept solvers (thread-safe, zero shared mutable state).
    SimError propagate_single_trajectory(
        const EntitySpawnDesc& initial_state,
        uint8_t controller_kind,
        uint32_t controller_slot,
        const GravityField& gravity,
        const ControllerStore& controllers,
        const TargetSnapshotView& targets,
        double t_start,
        const double* sample_times_s,
        size_t sample_count,
        double* out_states_xyz_vxyz, ///< [sample_count][6] SI metres & m/s
        double* out_fuel_kg = nullptr) const;

private:
    SimError advance_dopri54(EntityTable&, const GravityField&, const ControllerStore&, ThreadPool&,
                             double start, double end, EventStream&, StepStats&, const uint8_t* excluded,
                             OrbitUpdates* staged);
    SimConfig config_;
    std::unique_ptr<OrbitBatch> orbit_batch_;
    std::vector<WorkerScratch> scratch_;
};

} // namespace cde2::sim
