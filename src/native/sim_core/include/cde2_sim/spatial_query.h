#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

#include "cde2_sim/entity_table.h"
#include "cde2_sim/gravity_field.h"
#include "cde2_sim/thread_pool.h"
#include "cde2_sim/types.h"

namespace cde2::sim {

/// Input descriptor for one probabilistic ballistic salvo / projectile cloud / beam sweep
/// evaluated across `[t_start, t_end]`.
///
/// Note: Projectiles do NOT occupy EntityTable slots or Jolt rigid bodies!
/// A decoupled Weapon module submits active salvo envelopes here to obtain exact
/// FP64 closest-approach geometry, then evaluates hit probability P(hit) externally.
struct SalvoArcQuery {
    uint32_t salvo_id = 0;
    uint32_t source_faction = 0;
    uint32_t target_faction_mask = 0xFFFFFFFFu; ///< Bitmask of eligible target factions (or 0 = all).
    Vec3d start_pos_m{};                        ///< Salvo centroid position at t_start.
    Vec3d end_pos_m{};                          ///< Salvo centroid position at t_end.
    double start_dispersion_radius_m = 0.0;     ///< Statistical cone/cloud 3-sigma radius at t_start.
    double end_dispersion_radius_m = 0.0;       ///< Statistical cone/cloud 3-sigma radius at t_end.
};

/// Exact FP64 closest-approach encounter window returned for a salvo vs target entity.
/// Consumed by a decoupled Probabilistic Hit Resolver -> Damage Module.
struct SalvoEncounter {
    uint32_t salvo_id = 0;
    EntityId target = kInvalidEntity;
    double t_cpa_s = 0.0;          ///< Simulation time of closest approach within [t_start, t_end].
    double fraction = 0.0;         ///< Normalized parameter u in [0, 1].
    double miss_distance_m = 0.0;  ///< Center-to-center distance at t_cpa.
    double cone_radius_m = 0.0;    ///< Interpolated dispersion radius at t_cpa.
    double target_radius_m = 0.0;  ///< Target bounding radius.
    Vec3d rel_pos_m{};             ///< (target - salvo) at t_cpa.
    Vec3d rel_vel_m_s{};           ///< (salvo_vel - target_vel) relative impact velocity vector.
    Vec3d target_accel_m_s2{};     ///< Target evasive acceleration at tick end (for P(hit) evasion penalty).
};

/// Exact FP64 swept proximity / physical contact between two entities or entity vs planet.
struct ProximityHit {
    EntityId entity_a = kInvalidEntity;
    EntityId entity_b = kInvalidEntity; ///< Invalid if planet_index >= 0.
    int32_t planet_index = -1;          ///< >= 0 when hitting a GravityField planetary surface.
    double t_contact_s = 0.0;
    double fraction = 0.0;
    double min_distance_m = 0.0;
    Vec3d contact_pos_m{};
    Vec3d rel_vel_m_s{};
};

/// Analytic FP64 linear swept closest-approach between two moving points over u in [0, 1].
/// Zero Jolt overhead, zero float32 dynamic-range collapse!
struct SweptCpaResult {
    double fraction = 0.0;       ///< u in [0, 1] minimizing |p(u)|.
    double min_dist_sq = 0.0;    ///< Squared center-to-center distance at u.
    double entry_fraction = -1.0;///< First entry u in [0, 1] where |p(u)| <= combined_radius, or -1 if miss.
};

SweptCpaResult swept_sphere_cpa_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    double combined_radius_m) noexcept;

/// In-process parallel spatial index over active entities' swept bounds `[prev_pos, pos]`.
/// Replaces out-of-process JoltConsumer pipe RPCs for combat spatial & probabilistic queries.
///
/// Phase 1 skeleton builds sorted swept AABB slabs; Phase 3 upgrades broadphase to
/// parallel velocity-clustered LBVH / multi-level spatial grid so opposing 10 km/s fleets
/// never degrade to O(N^2).
class SpatialIndex {
public:
    struct SweptBox {
        double lo_x, lo_y, lo_z;
        double hi_x, hi_y, hi_z;
        uint32_t dense_slot;
    };

    /// Rebuild swept bounding boxes from `entities` (`[prev_x/y/z, x/y/z]` + `radius_m`) in parallel.
    void rebuild(const EntityTable& entities, ThreadPool& pool);

    /// Query probabilistic salvo arcs against all collidable/targetable entities in parallel.
    void query_salvos(
        const EntityTable& entities,
        const SalvoArcQuery* salvos,
        size_t salvo_count,
        double t_start,
        double t_end,
        ThreadPool& pool,
        std::vector<SalvoEncounter>& out) const;

    /// Query physical entity-vs-entity proximity contacts (e.g., missiles/warheads/ships) in parallel.
    void query_entity_contacts(
        const EntityTable& entities,
        double extra_proximity_margin_m,
        double t_start,
        double t_end,
        ThreadPool& pool,
        std::vector<ProximityHit>& out) const;

    /// Query entity-vs-planetary-surface impacts against current gravity sources in parallel.
    void query_planet_impacts(
        const EntityTable& entities,
        const GravitySourcesSoA& sources_start,
        const GravitySourcesSoA& sources_end,
        double t_start,
        double t_end,
        ThreadPool& pool,
        std::vector<ProximityHit>& out) const;

    size_t indexed_count() const noexcept { return boxes_.size(); }

private:
    std::vector<SweptBox> boxes_;
    std::vector<uint32_t> sorted_order_;
    uint32_t sweep_axis_ = 0;
};

} // namespace cde2::sim
