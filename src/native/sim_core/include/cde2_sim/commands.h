#pragma once

#include <cstdint>
#include <vector>

#include "cde2_sim/controller.h"
#include "cde2_sim/entity_table.h"
#include "cde2_sim/types.h"

namespace cde2::sim {

/// Decoupled mutation commands submitted by external modules (Player UI, AI Commanders,
/// Weapon Systems, Damage Module, Ship Subsystems) and applied deterministically at
/// simulation step boundaries.
///
/// Architectural invariant:
/// External modules NEVER mutate EntityTable arrays directly during integration.
/// All mutations flow through CommandBuffer so multi-core stepping stays deterministic.
enum class CommandKind : uint8_t {
    Spawn = 0,
    Despawn = 1,
    ApplyImpulse = 2,        ///< Instantaneous delta-v + optional propellant burn (or recoil impulse)
    SetMass = 3,             ///< Dry mass / fuel mass change (staging, payload drop, tank rupture)
    SetPropulsionLimits = 4, ///< Max thrust / Isp update (engine damage, thermal throttle, mode switch)
    SetCoast = 5,
    SetExternalThrust = 6,
    SetClosedLoopGuidance = 7,
    SetFlags = 8,
};

struct SimCommand {
    CommandKind kind = CommandKind::SetCoast;
    EntityId target = kInvalidEntity; ///< Unused for Spawn (which returns ID via Event / direct API).
    uint64_t command_id = 0;          ///< Caller-supplied correlation ID (optional).

    // Payload fields (flat POD; avoids std::variant bloat across C ABI boundaries)
    EntitySpawnDesc spawn_desc{};
    Vec3d vector_value{};             ///< delta_v_m_s for ApplyImpulse
    double scalar_a = 0.0;            ///< dry_mass_kg / max_thrust_n / impulse_isp_s
    double scalar_b = 0.0;            ///< fuel_mass_kg / isp_s
    uint32_t u32_value = 0;           ///< flags
    ExternalThrustParams external_thrust{};
    ClosedLoopGuidanceParams guidance{};
};

/// Immutable simulation events emitted during a tick, deterministically sorted by
/// `(time_s, entity_a, entity_b, kind)` so 1 thread and 16 threads emit identical streams.
enum class EventKind : uint16_t {
    EntitySpawned = 1,
    EntityDespawned = 2,
    FuelDepleted = 3,
    ImpulseApplied = 4,
    PlanCompleted = 5,
    ProximityContact = 6,    ///< Swept sphere / proximity-fuze physical contact between entities or planet
    SalvoEncounter = 7,      ///< Probabilistic projectile/salvo closest-approach window (consumed by Weapon/Hit module)
    StepWarning = 8,         ///< Entity hit min_dt or max_substeps bound
};

struct SimEvent {
    double time_s = 0.0;
    EventKind kind = EventKind::StepWarning;
    uint16_t flags = 0;
    uint32_t aux_id = 0;        ///< Salvo ID or gravity body index (for planet impact)
    EntityId entity_a = kInvalidEntity;
    EntityId entity_b = kInvalidEntity;
    Vec3d position_m{};         ///< Event world position (or CPA relative position)
    Vec3d rel_velocity_m_s{};   ///< Relative impact/closing velocity vector
    double scalar_a = 0.0;      ///< Miss distance / contact distance / delta_v
    double scalar_b = 0.0;      ///< Cone radius at CPA / penetration / remaining fuel
    Vec3d normal{};             ///< Outward surface normal for a planetary ProximityContact.
};

class CommandBuffer {
public:
    void clear() noexcept { commands_.clear(); }
    void reserve(size_t n) { commands_.reserve(n); }
    void push(const SimCommand& cmd) { commands_.push_back(cmd); }
    const std::vector<SimCommand>& items() const noexcept { return commands_; }
    size_t size() const noexcept { return commands_.size(); }

private:
    std::vector<SimCommand> commands_;
};

class EventStream {
public:
    void clear() noexcept { events_.clear(); }
    void discard_prefix(size_t count) { events_.erase(events_.begin(), events_.begin() + count); }
    void discard_after(size_t count) { events_.erase(events_.begin() + count, events_.end()); }
    void reserve(size_t n) { events_.reserve(n); }
    void push(const SimEvent& ev) { events_.push_back(ev); }
    void append(const std::vector<SimEvent>& batch) {
        events_.insert(events_.end(), batch.begin(), batch.end());
    }
    /// Canonical deterministic ordering independent of worker scheduling.
    void sort_deterministic();

    const std::vector<SimEvent>& items() const noexcept { return events_; }
    size_t size() const noexcept { return events_.size(); }

private:
    std::vector<SimEvent> events_;
};

} // namespace cde2::sim
