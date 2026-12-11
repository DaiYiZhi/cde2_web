#pragma once

#include <cstddef>
#include <cstdint>
#include <limits>
#include <vector>

#include "cde2_sim/types.h"

namespace cde2::sim {

/// Initial parameters for spawning one maneuvering/ballistic entity.
/// Notice: NO ship subsystem tree, NO UI tags, NO weapon objects cross into the core.
struct EntitySpawnDesc {
    Vec3d position_m{};
    Vec3d velocity_m_s{};
    Quatd orientation{};
    double bounding_radius_m = 1.0;
    double dry_mass_kg = 1000.0;
    double fuel_mass_kg = 0.0;
    double max_thrust_n = 0.0;
    double isp_s = 300.0;
    uint32_t faction_id = 0;
    uint32_t flags = kFlagActive | kFlagManeuverable | kFlagCollidable | kFlagTargetable;
    uint64_t user_tag = 0; ///< Opaque external ID for decoupled Ship/Damage/Web layers.
};

/// 64-byte aligned Structure-of-Arrays (SoA) entity store backed by a Sparse-Set.
///
/// Architectural invariants:
/// 1. EntityId is stable forever (index + generation). Dense slot `i` may move
///    on despawn via O(1) swap-and-pop; callers NEVER persist raw dense indices.
/// 2. Hot kinematic and propulsion fields live in contiguous parallel double arrays
///    so AVX2/AVX-512 gravity and integrator loops operate at full memory bandwidth.
/// 3. Spawn and despawn NEVER reset surviving entities' integrator step sizes (`dt_s`).
class EntityTable {
public:
    static constexpr uint32_t kInvalidSlot = std::numeric_limits<uint32_t>::max();

    explicit EntityTable(size_t initial_capacity = 16384);

    void reserve(size_t capacity);

    /// O(1) spawn at the back of dense arrays. Returns generational EntityId.
    EntityId spawn(const EntitySpawnDesc& desc, double current_time_s, double initial_dt_s);

    /// O(1) swap-and-pop despawn. Returns false if EntityId is stale/invalid.
    bool despawn(EntityId id);

    /// O(1) lookup from stable EntityId to current dense slot, or kInvalidSlot.
    uint32_t dense_slot(EntityId id) const noexcept {
        if (!id.valid() || id.index >= sparse_slot_.size()) return kInvalidSlot;
        if (sparse_gen_[id.index] != id.generation) return kInvalidSlot;
        return sparse_slot_[id.index];
    }

    bool alive(EntityId id) const noexcept { return dense_slot(id) != kInvalidSlot; }
    size_t count() const noexcept { return dense_entity_.size(); }
    size_t capacity() const noexcept { return x.capacity(); }

    // --- Stable identity & metadata (dense indexed 0..count()-1) ---
    std::vector<EntityId> dense_entity;
    std::vector<uint64_t> user_tag;
    std::vector<uint32_t> faction_id;
    std::vector<uint32_t> flags;
    std::vector<uint32_t> revision; ///< Per-entity revision (replaces global context_revision!).

    // --- Kinematics SoA (SI: metres, seconds) ---
    std::vector<double> x, y, z;
    std::vector<double> vx, vy, vz;
    std::vector<double> ax, ay, az;     ///< Total acceleration (gravity + thrust)
    std::vector<double> gx, gy, gz;     ///< Gravitational acceleration diagnostic
    std::vector<double> tx, ty, tz;     ///< Thrust / non-gravitational acceleration
    std::vector<double> radius_m;

    // --- Orientation SoA (reserved for future attitude/hull modules; identity by default) ---
    std::vector<double> qw, qx, qy, qz;

    // --- Minimal propulsion mass interface (mutated only by integrator fuel burn or Commands) ---
    std::vector<double> dry_mass_kg;
    std::vector<double> fuel_mass_kg;
    std::vector<double> max_thrust_n;
    std::vector<double> isp_s;

    // --- Per-entity adaptive integrator state ---
    std::vector<double> dt_s;           ///< Per-entity adaptive step estimate (never globally collapsed!)
    std::vector<uint8_t> controller_kind;
    std::vector<uint32_t> controller_slot; ///< Index inside ControllerStore pool for that kind.
    std::vector<uint32_t> pending_plan;    ///< Preallocated pool slot for a confirmed future revision.
    std::vector<uint8_t> plan_at_start;   ///< Initial events due for a directly installed native plan.

    // --- Read-only start-of-tick snapshot for lock-free closed-loop guidance & swept queries ---
    std::vector<double> prev_x, prev_y, prev_z;
    std::vector<double> prev_vx, prev_vy, prev_vz;
    std::vector<double> prev_ax, prev_ay, prev_az;

    void snapshot_previous_states();

private:
    friend struct EntityTableTestAccess; // Seeds a near-exhausted generation in the rollover test.
    size_t reserved_capacity_ = 0;
    std::vector<uint32_t> sparse_slot_;
    std::vector<uint32_t> sparse_gen_;
    std::vector<uint32_t> free_indices_;
    std::vector<EntityId>& dense_entity_ = dense_entity;
};

} // namespace cde2::sim
