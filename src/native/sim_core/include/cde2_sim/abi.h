#pragma once

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
#define CDE2_SIM_API __declspec(dllexport)
#else
#define CDE2_SIM_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * CDE2 SimCore C ABI v1 — Pure physics/kinematics/spatial boundary.
 *
 * Architectural rules:
 * - NO JSON formatting, NO TCP/WebSocket sockets, NO Jolt subprocesses here.
 * - Opaque SimWorld handle: multiple independent worlds may coexist safely.
 * - Zero-copy read-only SoA pointers valid until the next mutating call
 *   (spawn/despawn/step/apply_commands).
 * - All coordinates & units are strictly SI (metres, seconds, kg, Newtons).
 * ========================================================================= */

typedef struct Cde2SimWorld Cde2SimWorld;

/* A handle is caller-serialized across mutations, queries and borrowed views.
 * Independent worlds have independent workers. Output arrays belong to the caller. */
enum Cde2SimStatus {
    CDE2_SIM_OK = 0, CDE2_SIM_INVALID_ARGUMENT = 1, CDE2_SIM_NOT_FOUND = 2,
    CDE2_SIM_OUT_OF_MEMORY = 3, CDE2_SIM_OUT_OF_RANGE = 4, CDE2_SIM_NONFINITE_STATE = 5,
    CDE2_SIM_STEP_UNDERFLOW = 6, CDE2_SIM_IO_ERROR = 7, CDE2_SIM_UNSUPPORTED = 8
};

enum Cde2SimEventKind {
    CDE2_EVENT_ENTITY_SPAWNED = 1, CDE2_EVENT_ENTITY_DESPAWNED = 2, CDE2_EVENT_FUEL_DEPLETED = 3,
    CDE2_EVENT_IMPULSE_APPLIED = 4, CDE2_EVENT_PLAN_COMPLETED = 5, CDE2_EVENT_PROXIMITY_CONTACT = 6,
    CDE2_EVENT_SALVO_ENCOUNTER = 7, CDE2_EVENT_STEP_WARNING = 8
};

typedef struct {
    uint32_t rail_body_index;
    double mu_m3_s2, radius_m;
} Cde2RailGravitySource;

typedef struct {
    double position_m[3], velocity_m_s[3], acceleration_m_s2[3];
} Cde2MassiveState;

typedef struct {
    Cde2MassiveState start, end;
    double mu_m3_s2, radius_m;
} Cde2MassiveBody;

typedef struct {
    double time_s;
    uint16_t kind, flags;
    uint32_t aux_id;
    uint64_t entity_a, entity_b;
    double position_m[3], rel_velocity_m_s[3], scalar_a, scalar_b;
} Cde2SimEvent;

typedef struct {
    uint64_t entity_a, entity_b;
    int32_t planet_index; /* -1 for an entity pair, otherwise the gravity field's body index */
    double t_contact_s, fraction, min_distance_m, contact_pos_m[3], rel_vel_m_s[3];
} Cde2ProximityHit;

/* Extensions have their own entry points so v1 callers retain their original array stride. */
typedef struct { Cde2ProximityHit hit; double exit_fraction, normal[3]; } Cde2ContactDetail;
typedef struct { Cde2SimEvent event; double normal[3]; } Cde2EventDetail;

typedef struct {
    uint64_t entity_id;
    const double* sample_times_s; /* absolute simulation seconds, nondecreasing */
    size_t sample_count;
    double* out_states;          /* [sample_count][6] */
    size_t state_capacity_doubles;
    double* out_fuel_kg;         /* optional [sample_count] */
    size_t fuel_capacity;
    uint32_t coast;              /* 0 = current controller, 1 = preview with thrust off */
    int32_t status;              /* per request; output valid only on CDE2_SIM_OK */
} Cde2PredictionRequest;

typedef struct {
    uint64_t entity_id;
    double min_horizon_s, max_horizon_s, max_turns;
    double max_angle_rad, rel_chord_tol; /* zero selects the mode's default */
    uint32_t sampling_mode, coast;      /* 0: polyline, 1: Hermite nodes */
    double* out_times_s;
    double* out_states;                 /* [capacity][6] in SI */
    double* out_fuel_kg;                /* optional [capacity] */
    size_t capacity, out_count;
    double out_swept_rad;
    uint32_t truncated;
    int32_t status;
} Cde2AdaptivePredictionRequest;

typedef struct { double t, value; } Cde2ThrustKey;
typedef struct { double t, x, y, z; } Cde2DirectionKey;
typedef struct {
    double start, duration, isp, dv;
    uint32_t kind, mode, frame; /* kind: 0 impulse, 1 burn. mode: vector, point, curve. frame: inertial, RTN, VNB */
    int32_t reference;          /* gravity field body index */
    double vector[3], point[3];
    uint32_t thrust_offset, thrust_count, direction_offset, direction_count;
} Cde2PlanSegment;
typedef struct {
    const Cde2PlanSegment* segments;
    size_t segment_count;
    const Cde2ThrustKey* thrust;
    size_t thrust_count;
    const Cde2DirectionKey* directions;
    size_t direction_count;
} Cde2ManeuverPlan;

typedef struct {
    uint32_t struct_size;
    uint32_t worker_threads;      /* 0 = auto all hardware threads */
    uint32_t chunk_size;          /* default 64 */
    uint32_t initial_capacity;    /* default 16384 */
    uint32_t integrator_kind;     /* 0 = DOPRI54, 1 = DOP853 for orbital controllers */
    double abs_tol;
    double rel_tol;
    double min_dt_s;
    double max_dt_s;
    uint32_t max_substeps_per_tick;
    uint32_t reserved;
} Cde2SimConfig;

typedef struct {
    double x, y, z;
    double vx, vy, vz;
    double qw, qx, qy, qz;
    double bounding_radius_m;
    double dry_mass_kg;
    double fuel_mass_kg;
    double max_thrust_n;
    double isp_s;
    uint32_t faction_id;
    uint32_t flags;
    uint64_t user_tag;
} Cde2SpawnDesc;

typedef struct {
    double x, y, z;
    double vx, vy, vz;
    double mu_m3_s2;
    double radius_m;
    double orbit_radius_m;
    double angular_rate_rad_s;
    double initial_phase_rad;
} Cde2GravitySourceDesc;

typedef struct {
    size_t count;
    const uint64_t* entity_ids;   /* packed EntityId::raw() */
    const uint64_t* user_tags;
    const uint32_t* faction_ids;
    const uint32_t* flags;
    const uint32_t* revisions;
    const double* x;
    const double* y;
    const double* z;
    const double* vx;
    const double* vy;
    const double* vz;
    const double* gx;
    const double* gy;
    const double* gz;
    const double* tx;
    const double* ty;
    const double* tz;
    const double* radius_m;
    const double* dry_mass_kg;
    const double* fuel_mass_kg;
    const double* dt_s;
} Cde2SoAView;

typedef struct {
    uint64_t active_entities;
    uint64_t total_substeps;
    uint64_t rejected_substeps;
    uint64_t force_evaluations;
    uint64_t step_wall_ns;
    uint64_t gravity_prep_ns;
    uint64_t spatial_build_ns;
    uint64_t command_apply_ns;
} Cde2StepStats;

typedef struct {
    uint32_t salvo_id;
    uint32_t source_faction;
    uint32_t target_faction_mask;
    uint32_t reserved;
    double start_x, start_y, start_z;
    double end_x, end_y, end_z;
    double start_dispersion_radius_m;
    double end_dispersion_radius_m;
} Cde2SalvoArcQuery;

typedef struct {
    uint32_t salvo_id;
    uint32_t reserved;
    uint64_t target_entity_id;
    double t_cpa_s;
    double fraction;
    double miss_distance_m;
    double cone_radius_m;
    double target_radius_m;
    double rel_pos[3];
    double rel_vel[3];
    double target_accel[3];
} Cde2SalvoEncounter;

CDE2_SIM_API uint32_t cde2_sim_abi_version(void);
CDE2_SIM_API Cde2SimWorld* cde2_sim_create(const Cde2SimConfig* config);
CDE2_SIM_API void cde2_sim_destroy(Cde2SimWorld* world);

CDE2_SIM_API int32_t cde2_sim_set_analytic_gravity(
    Cde2SimWorld* world,
    const Cde2GravitySourceDesc* sources,
    size_t count,
    double softening_m);

CDE2_SIM_API uint64_t cde2_sim_spawn(Cde2SimWorld* world, const Cde2SpawnDesc* desc);
/* File units are authoritative. A zero scale requests metadata discovery. */
CDE2_SIM_API int32_t cde2_sim_set_rail_gravity(Cde2SimWorld* world, const char* path,
    const Cde2RailGravitySource* sources, size_t count, double meters_per_unit, double softening_m);
CDE2_SIM_API int32_t cde2_sim_set_dynamic_massive_gravity(Cde2SimWorld* world, double t0, double t1,
    const Cde2MassiveBody* bodies, size_t count, double softening_m);

/* Enqueue in call order for the next tick boundary. A fuel-consuming impulse uses
 * the entity's Isp when isp_s == 0. Insufficient fuel leaves the entity unchanged. */
CDE2_SIM_API int32_t cde2_sim_apply_impulse(Cde2SimWorld* world, uint64_t entity_id,
    double dv_x, double dv_y, double dv_z, double isp_s, uint32_t consume_fuel);
CDE2_SIM_API int32_t cde2_sim_set_mass(Cde2SimWorld* world, uint64_t entity_id, double dry_kg, double fuel_kg);
CDE2_SIM_API int32_t cde2_sim_set_propulsion_limits(Cde2SimWorld* world, uint64_t entity_id,
    double max_thrust_n, double isp_s);
CDE2_SIM_API int32_t cde2_sim_set_coast(Cde2SimWorld* world, uint64_t entity_id);
/// Apply queued commands at an owner-thread boundary, including while paused.
CDE2_SIM_API int32_t cde2_sim_apply_pending_commands(Cde2SimWorld* world);
CDE2_SIM_API int32_t cde2_sim_sample_gravity_body(const Cde2SimWorld* world, uint32_t body_index,
    const double* times, size_t count, double* rows, size_t capacity_doubles);
CDE2_SIM_API int32_t cde2_sim_set_flags(Cde2SimWorld* world, uint64_t entity_id, uint32_t flags);

/* Both queries return the total count and copy at most capacity records. NULL/0 counts only.
 * Events cover the last completed tick (including its boundary commands).
 * Proximity requires a completed tick with the same entity topology. */
CDE2_SIM_API int32_t cde2_sim_get_events(const Cde2SimWorld* world, Cde2SimEvent* out,
    size_t capacity, size_t* out_count);
CDE2_SIM_API int32_t cde2_sim_query_proximity(Cde2SimWorld* world, double extra_margin_m,
    Cde2ProximityHit* out, size_t capacity, size_t* out_count);
CDE2_SIM_API int32_t cde2_sim_query_contact_details(Cde2SimWorld* world, double extra_margin_m,
    Cde2ContactDetail* out, size_t capacity, size_t* out_count);
CDE2_SIM_API int32_t cde2_sim_get_event_details(const Cde2SimWorld* world, Cde2EventDetail* out,
    size_t capacity, size_t* out_count);
/* Closed sphere at tick end, including active display-only entities. IDs are in ascending order. */
CDE2_SIM_API int32_t cde2_sim_query_radius(Cde2SimWorld* world, double x, double y, double z,
    double radius_m, uint64_t* out_ids, size_t capacity, size_t* out_count);
/* Requests must own disjoint output buffers. A failed item does not cancel its siblings. */
CDE2_SIM_API int32_t cde2_sim_predict_batch(Cde2SimWorld* world, Cde2PredictionRequest* requests, size_t count);
/* Each row has its own status. An invalid argument also sets the batch return
 * code; other valid rows still complete. Capacity/step limits return a usable prefix. */
CDE2_SIM_API int32_t cde2_sim_predict_adaptive_batch(Cde2SimWorld* world,
    Cde2AdaptivePredictionRequest* requests, size_t count);
CDE2_SIM_API int32_t cde2_sim_sample_gravity_body_adaptive(const Cde2SimWorld* world, uint32_t body_index,
    double t_start_s, double t_end_s, double max_angle_rad, double rel_chord_tol, uint32_t sampling_mode,
    double* out_times_s, double* out_states, size_t capacity, size_t* out_count);
/* Preview covers the plan end, using request's entity and caller-owned sample buffers.
 * Confirming the returned single-use token schedules the immutable plan for effective_time_s. */
/// A null token requests a read-only trajectory without replacing a confirmable preview.
CDE2_SIM_API int32_t cde2_sim_preview_plan(Cde2SimWorld* world, const Cde2ManeuverPlan* plan,
    double effective_time_s, Cde2PredictionRequest* request, uint64_t* token);
CDE2_SIM_API int32_t cde2_sim_commit_plan(Cde2SimWorld* world, uint64_t entity_id, uint64_t token);
CDE2_SIM_API int32_t cde2_sim_despawn(Cde2SimWorld* world, uint64_t entity_id);

CDE2_SIM_API int32_t cde2_sim_set_external_thrust(
    Cde2SimWorld* world,
    uint64_t entity_id,
    double dir_x, double dir_y, double dir_z,
    double throttle,
    double end_time_s);

CDE2_SIM_API int32_t cde2_sim_set_closed_loop_guidance(
    Cde2SimWorld* world,
    uint64_t entity_id,
    uint64_t target_entity_id,
    uint8_t guidance_law,
    double nav_gain,
    double max_throttle,
    double cutoff_range_m);

CDE2_SIM_API int32_t cde2_sim_step(
    Cde2SimWorld* world,
    double dt_s,
    Cde2StepStats* stats_out);

CDE2_SIM_API double cde2_sim_time(const Cde2SimWorld* world);
CDE2_SIM_API int32_t cde2_sim_spatial_ready(const Cde2SimWorld* world);
CDE2_SIM_API uint32_t cde2_sim_worker_threads(const Cde2SimWorld* world);

/// Borrow zero-copy read-only SoA pointers for fast NumPy / Web CDE2KIN1 export.
CDE2_SIM_API int32_t cde2_sim_view_soa(const Cde2SimWorld* world, Cde2SoAView* out);

/// Pack contiguous [count][6] FP64 (x,y,z,vx,vy,vz) rows for a caller-selected subset
/// (or all entities if `dense_indices == NULL`) directly into `out_rows` for Web CDE2KIN1.
CDE2_SIM_API int32_t cde2_sim_pack_kinematics(
    const Cde2SimWorld* world,
    const uint32_t* dense_indices,
    size_t count,
    double scale,
    double* out_rows,
    size_t out_capacity_doubles);

/// Evaluate probabilistic salvo encounter windows in parallel.
/// Writes up to `out_capacity` encounters; sets `*out_count` to total found (may exceed capacity).
CDE2_SIM_API int32_t cde2_sim_query_salvos(
    Cde2SimWorld* world,
    const Cde2SalvoArcQuery* salvos,
    size_t salvo_count,
    Cde2SalvoEncounter* out,
    size_t out_capacity,
    size_t* out_count);

#ifdef __cplusplus
}
#endif
