#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <unordered_map>
#include <vector>

#include "cde2_sim/abi.h"
#include "cde2_sim/commands.h"
#include "cde2_sim/controller.h"
#include "cde2_sim/entity_table.h"
#include "cde2_sim/gravity_field.h"
#include "cde2_sim/integrator.h"
#include "cde2_sim/spatial_query.h"
#include "cde2_sim/thread_pool.h"
#include "cde2_sim/types.h"

namespace cde2::sim {

/// Request for concurrent, lock-free multi-entity trajectory prediction / maneuver preview.
/// Replaces the single-slot Python multiprocessing PredictionWorker!
struct PredictionRequest {
    EntityId entity = kInvalidEntity;
    uint8_t override_controller_kind = static_cast<uint8_t>(ControllerKind::Coast);
    uint32_t override_controller_slot = 0;
    bool use_override_controller = false;
    const double* sample_times_s = nullptr;
    size_t sample_count = 0;
    double* out_states_xyz_vxyz = nullptr; ///< Caller-owned [sample_count][6]
    double* out_fuel_kg = nullptr;         ///< Optional [sample_count]
    SimError status = SimError::Ok;
};

/// Top-level unified simulation world owning all core subsystems.
/// Multiple SimWorld instances can coexist concurrently in the same process (e.g.
/// headless Monte Carlo / AI self-play / parallel matches) with zero shared globals.
class SimWorld {
public:
    explicit SimWorld(const SimConfig& config = {});
    ~SimWorld() = default;

    SimWorld(const SimWorld&) = delete;
    SimWorld& operator=(const SimWorld&) = delete;

    // --- Gravity field configuration ---
    void set_gravity_field(std::shared_ptr<const GravityField> field);
    const GravityField* gravity_field() const noexcept { return gravity_.get(); }

    // --- Direct boundary mutations (thin convenience wrappers over EntityTable/ControllerStore) ---
    EntityId spawn_entity(const EntitySpawnDesc& desc);
    bool despawn_entity(EntityId id);
    bool set_open_loop_plan(EntityId id, double epoch_s, std::span<const OpenLoopSegment> segments);

    // --- Deferred deterministic command queue (preferred for decoupled Damage / Ship / AI modules) ---
    void enqueue_command(const SimCommand& cmd) { commands_.push(cmd); }
    void apply_pending_commands();

    // --- Controller registration ---
    ControllerStore& controllers() noexcept { return controllers_; }
    const ControllerStore& controllers() const noexcept { return controllers_; }

    /// Execute one deterministic 5-stage simulation tick from `time_s_` to `time_s_ + dt_s`:
    ///   1. Apply pending CommandBuffer deterministically
    ///   2. Snapshot previous states & prepare GravityField sources
    ///   3. Parallel multi-rate adaptive propagation across ThreadPool
    ///   4. Rebuild the swept spatial index and collect planetary contacts
    ///   5. Sort and publish the completed tick's events
    SimError step(double dt_s, StepStats* stats_out = nullptr);

    /// Run `count` independent trajectory predictions / maneuver previews in parallel
    /// across the owned ThreadPool against the immutable GravityField (no pickle, no spawn!).
    void predict_batch(PredictionRequest* requests, size_t count);
    void predict_adaptive_batch(Cde2AdaptivePredictionRequest* requests, size_t count);
    SimError preview_plan(PredictionRequest&, std::shared_ptr<const OrbitPlan>, uint64_t* token);
    SimError commit_plan(EntityId, uint64_t token);

    /// Run probabilistic salvo queries against the latest swept SpatialIndex in parallel.
    void query_salvos(
        const SalvoArcQuery* salvos,
        size_t salvo_count,
        std::vector<SalvoEncounter>& out);

    /// Run physical entity-entity & entity-planet proximity queries in parallel.
    void query_proximity_contacts(
        double extra_margin_m,
        std::vector<ProximityHit>& out);
    void query_radius(Vec3d center_m, double radius_m, std::vector<EntityId>& out) const;

    double time_s() const noexcept { return time_s_; }
    double last_tick_start_s() const noexcept { return last_tick_start_s_; }
    uint64_t tick_index() const noexcept { return tick_index_; }
    uint32_t worker_threads() const noexcept { return pool_.thread_count(); }

    const EntityTable& entities() const noexcept { return entities_; }
    EntityTable& entities_mut() noexcept { return entities_; }
    const EventStream& events() const noexcept { return events_; }
    size_t completed_event_count() const noexcept { return completed_event_count_; }
    const SpatialIndex& spatial() const noexcept { return spatial_; }
    bool has_swept_interval() const noexcept { return has_swept_interval_; }
    const StepStats& last_stats() const noexcept { return last_stats_; }

private:
    struct PlanPreview {
        uint64_t token;
        uint32_t revision;
        std::shared_ptr<const OrbitPlan> plan;
    };
    bool has_queued_command(EntityId) const;
    std::unordered_map<uint64_t, PlanPreview> previews_;
    uint64_t preview_sequence_ = 0;
    size_t scheduled_entities_ = 0;
    void replace_controller(uint32_t dense, ControllerKind kind, uint32_t slot) noexcept;
    bool has_swept_interval_ = false;
    SimConfig config_;
    ThreadPool pool_;
    EntityTable entities_;
    ControllerStore controllers_;
    ParallelIntegrator integrator_;
    SpatialIndex spatial_;
    ProximityScratch proximity_scratch_;
    std::vector<ProximityHit> planet_hits_;
    CommandBuffer commands_;
    EventStream events_;
    EventStream step_events_;
    size_t completed_event_count_ = 0;
    std::shared_ptr<const GravityField> gravity_;

    double time_s_ = 0.0;
    double last_tick_start_s_ = 0.0;
    uint64_t tick_index_ = 0;
    StepStats last_stats_{};
    GravitySourcesSoA cached_sources_start_{};
    GravitySourcesSoA cached_sources_end_{};
};

} // namespace cde2::sim
