#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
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
    Vec3d contact_pos_m{}; ///< Point on B's surface in world coordinates at entry.
    Vec3d rel_vel_m_s{};   ///< A minus B, using the endpoint velocities interpolated at entry.
    double exit_fraction = 0.0;
    Vec3d normal{}; ///< Unit vector from B (or the planet) towards A at first contact.
    static bool earlier(const ProximityHit& a, const ProximityHit& b) noexcept;
};

/// Analytic FP64 linear swept closest-approach between two moving points over u in [0, 1].
/// Zero Jolt overhead, zero float32 dynamic-range collapse!
struct SweptCpaResult {
    double fraction = 0.0;       ///< u in [0, 1] minimizing |p(u)|.
    double min_dist_sq = 0.0;    ///< Squared center-to-center distance at u.
    double entry_fraction = -1.0;///< First entry u in [0, 1] where |p(u)| <= combined_radius, or -1 if miss.
    double exit_fraction = -1.0;
};

SweptCpaResult swept_sphere_cpa_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    double combined_radius_m) noexcept;

struct SweptSphere {
    Vec3d start_m, end_m;
    Vec3d start_velocity_m_s, end_velocity_m_s;
    double radius_m;
};

/// Linear center sweeps. Writes the contact geometry on a hit and leaves the caller's IDs intact.
bool swept_sphere_cpa_fp64(const SweptSphere& a, const SweptSphere& b, double margin_m,
                           double t_start, double t_end, ProximityHit& hit) noexcept;

/// Pure-math geometric overlap between a moving target sphere and a linearly expanding
/// ballistic volume (Sphere or oriented Capsule) over normalized tick parameter u in [0, 1].
/// Reserved for decoupled Phase 5+ probabilistic salvo/sensor systems (zero combat state here).
struct SweptVolumeOverlap {
    bool hit = false;
    double entry_fraction = -1.0;      ///< First overlap u in [0, 1], or -1 if miss.
    double exit_fraction = -1.0;       ///< Last overlap u in [0, 1], or -1 if miss.
    double cpa_fraction = 0.0;         ///< u in [entry, exit] minimizing distance to center/spine.
    double path_length_m = 0.0;        ///< Relative path length traversed inside the volume this tick.
    double min_radial_offset_m = 0.0;  ///< Closest distance from target center to volume center/spine.
    double axial_offset_m = 0.0;       ///< Signed offset along capsule axis at cpa_fraction (0 for Sphere).
    double volume_radius_m = 0.0;      ///< Expanding volume radius at cpa_fraction.
    double volume_half_length_m = 0.0; ///< Expanding capsule half-length at cpa_fraction (0 for Sphere).
    double volume_m3 = 0.0;            ///< Exact geometric volume (m^3) at cpa_fraction.
};

/// Exact FP64 overlap of relative target sweep [rel_start_m, rel_end_m] (target - volume center)
/// against a sphere whose radius varies linearly from `volume_r0_m` to `volume_r1_m`.
SweptVolumeOverlap swept_expanding_sphere_overlap_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    double volume_r0_m,
    double volume_r1_m,
    double target_radius_m) noexcept;

/// Exact FP64 overlap of relative target sweep [rel_start_m, rel_end_m] (target - volume center)
/// against a capsule along `axis` whose radius varies [r0, r1] and spine half-length varies [h0, h1].
SweptVolumeOverlap swept_expanding_capsule_overlap_fp64(
    const Vec3d& rel_start_m,
    const Vec3d& rel_end_m,
    const Vec3d& axis,
    double volume_r0_m,
    double volume_r1_m,
    double volume_h0_m,
    double volume_h1_m,
    double target_radius_m) noexcept;

struct ProximityScratch {
    std::vector<std::vector<ProximityHit>> hits;
    void reset(uint32_t workers);
    void append_to(std::vector<ProximityHit>& out) const;
};

class SpatialTree;
/// In-process parallel spatial index over active entities' swept bounds `[prev_pos, pos]`.
/// Independent readers may supply their own scratch for reuse across queries.
class SpatialIndex {
public:
    SpatialIndex();
    ~SpatialIndex();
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

    /// Query physical entity-vs-entity proximity contacts in parallel.
    void query_entity_contacts(
        const EntityTable& entities,
        double extra_proximity_margin_m,
        double t_start,
        double t_end,
        ThreadPool& pool,
        std::vector<ProximityHit>& out, ProximityScratch* scratch = nullptr) const;

    /// Query entity-vs-planetary-surface impacts against current gravity sources in parallel.
    void query_planet_impacts(
        const EntityTable& entities,
        const GravitySourcesSoA& sources_start,
        const GravitySourcesSoA& sources_end,
        double t_start,
        double t_end,
        ThreadPool& pool,
        std::vector<ProximityHit>& out, ProximityScratch* scratch = nullptr) const;

    /// Active entities whose current bounding spheres intersect this closed sphere, in ID order.
    void query_radius(const EntityTable& entities, Vec3d center_m, double radius_m,
                      std::vector<EntityId>& out) const;
    size_t indexed_count() const noexcept;

private:
    std::unique_ptr<SpatialTree> tree_;
};

} // namespace cde2::sim
