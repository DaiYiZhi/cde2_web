#pragma once
#include <stddef.h>
#include <stdint.h>

#define CDE2_API __attribute__((visibility("default")))
#ifdef __cplusplus
extern "C" {
#endif

struct reb_simulation;
/* ABI v1: counts/capacities are element counts, states are row-major x,y,z,
 * vx,vy,vz doubles in simulation units. Callers own all array buffers. Each
 * simulation exclusively owns its context via REBOUND's extras_cleanup.
 * Concurrent calls on one simulation/context are forbidden. Separate
 * simulations are independent. No exception crosses any exported function. */
CDE2_API uint32_t cde2_fc_abi(void);
CDE2_API const char* cde2_fc_rebound_version(void);
CDE2_API const char* cde2_fc_rebound_header(void);
CDE2_API size_t cde2_fc_layout(size_t* output, size_t capacity);
CDE2_API int cde2_fc_attach(struct reb_simulation* sim);
CDE2_API int cde2_fc_detach(struct reb_simulation* sim);
CDE2_API int cde2_fc_states(const struct reb_simulation* sim, const int32_t* indices,
                          size_t count, double* output, size_t capacity);
CDE2_API uint64_t cde2_fc_contexts(void);
CDE2_API uint64_t cde2_fc_calls(const struct reb_simulation* sim);
/* Diagnostics v1, opt-in per context, reset on enable; never serialized.
 * All outputs are uint64: accepted, rejected, checkpoints, checkpoint_bytes,
 * force_calls, rail_queries, rail_evaluations, advances, samples, sampled_rows,
 * batches, rollbacks, checkpoint_wall_ns, integrate_wall_ns, integrate_cpu_ns,
 * sample_wall_ns. Counts describe attempted work, including failed transactions.
 * Read requires capacity >= 16. Invalid operations leave output/state unchanged. */
CDE2_API int cde2_fc_diagnostics_api(void* const* symbols, size_t count);
CDE2_API int cde2_fc_diagnostics(struct reb_simulation*, int enabled);
CDE2_API int cde2_fc_metrics(const struct reb_simulation*, uint64_t* output, size_t capacity);
/* H3 opt-in, default disabled. Cache only immutable burn inputs; stage-dependent
 * fuel and orbital frames retain their original evaluation and arithmetic order.
 * A transaction rollback retains the context's mode. New contexts must opt in.
 * Mode must be 0 or 1. Disabled mode without diagnostics selects the original
 * callback; experiments/diagnostics use a separate owned hook. Foreign callbacks
 * are never replaced. Preparation failure leaves mode and force inputs intact.
 * Extra diagnostics share the existing enable/reset switch: prepare_calls,
 * prepare_wall_ns, force_calls, force_wall_ns, rail_wall_ns, burn_wall_ns.
 * Diagnostic wall timings include instrumentation cost; disable for benchmarks. */
CDE2_API int cde2_fc_force_specialization(struct reb_simulation*, int enabled);
CDE2_API int cde2_fc_force_metrics(const struct reb_simulation*, uint64_t* output, size_t capacity);
CDE2_API int cde2_fc_rail(struct reb_simulation* sim, int fd, size_t offset,
                        size_t frames, size_t bodies, double dt, double g, double softening,
                        const int32_t* indices, const double* masses, size_t count);
CDE2_API int cde2_fc_rail_sample(struct reb_simulation* sim, double t,
                               double* output, size_t capacity);
/* Rail extension v2: CDE2TRK2/hermite-v1, strict closed coverage. */
CDE2_API int cde2_fc_rail_v2(struct reb_simulation*, int fd, size_t offset,
    size_t frames, size_t bodies, double dt, double g, double softening,
    const int32_t* indices, const double* masses, size_t count, double start, double end);
CDE2_API int cde2_fc_rail_selected(const struct reb_simulation*, double t, size_t body,
    double* output, size_t capacity);
CDE2_API int cde2_fc_bind(struct reb_simulation* sim, void (*after)(struct reb_simulation*));
CDE2_API int cde2_fc_error(struct reb_simulation* sim, int clear);
struct FCSegment;
struct FCThrustKey;
struct FCDirectionKey;
struct FCBurnInput { void* plan; int32_t particle, segment; double start, meters; };
// The original five REBOUND symbols may be followed by save_to_stream,
// output_free_stream, free_pointers, init and input_fields for byte checkpoints.
CDE2_API int cde2_fc_rebound_api(void* const* symbols, size_t count);
CDE2_API int cde2_fc_plan_create(const struct FCSegment*, size_t, const struct FCThrustKey*, size_t,
                               const struct FCDirectionKey*, size_t, double fuel, double dry, void** output);
CDE2_API void cde2_fc_plan_free(void* plan);
CDE2_API double cde2_fc_plan_fuel(void* plan, double elapsed);
CDE2_API double cde2_fc_plan_next(void* plan, double now, double start, double target);
CDE2_API int cde2_fc_plan_active(void* plan, double elapsed);
/* Absolute-time queries use the same rounded boundaries as plan_next and plan_due.
 * left != 0 selects the fuel immediately before any impulses at now. */
CDE2_API double cde2_fc_plan_fuel_at(void* plan, double now, double epoch, int left);
CDE2_API int cde2_fc_plan_active_at(void* plan, double now, double epoch);
CDE2_API int cde2_fc_plan_due(void* plan, double now, double start, int32_t* output, size_t capacity);
CDE2_API int cde2_fc_burns(struct reb_simulation*, const struct FCBurnInput*, size_t);
CDE2_API int cde2_fc_kick(struct reb_simulation*, void* plan, int32_t segment, int32_t particle, double meters);
CDE2_API int cde2_fc_advance(struct reb_simulation*, double target);
/* P5 extension. Distinct Rail contexts, common initial/target time, stable
 * caller order. All integrator states and trajectory caches commit together.
 * Total staged trajectory <=16 MiB, 1..256 groups, 1..4 execution lanes.
 * Failed index is in caller order; -1 denotes admission/resource failure. */
CDE2_API int cde2_fc_group_api(void* independent_integrate);
CDE2_API int cde2_fc_group_advance(struct reb_simulation* const*, size_t count,
    double target, int trajectory, size_t workers, int32_t* failed_group);
CDE2_API int32_t cde2_fc_error_particle(const struct reb_simulation*);
/* Trajectory extension v1. Advance records only accepted IAS15 steps, with one
 * complete checkpoint. A resource boundary may return an accepted reached<t.
 * Query never integrates or modifies the simulation. Error leaves output alone.
 * Bound samples to 262144 position rows. Empty/missing coverage is error 13.
 * info: committed accepted count, step-time FNV64, cache bytes, cache steps. */
CDE2_API int cde2_fc_trajectory_api(void* const*, size_t);
CDE2_API int cde2_fc_trajectory_advance(struct reb_simulation*, double target);
CDE2_API int cde2_fc_trajectory_sample(const struct reb_simulation*, const double* times, size_t samples,
    const int32_t* ids, size_t bodies, double meters, double* output, size_t capacity);
CDE2_API int cde2_fc_trajectory_info(const struct reb_simulation*, uint64_t* output, size_t capacity);
CDE2_API int cde2_fc_trajectory_intervals(const struct reb_simulation*, double* output, size_t capacity);
/* v1 sample nature: 0 exact accepted state, 1 polynomial display query.
 * Event sides are assigned by the event owner after its discrete commit. */
CDE2_API int cde2_fc_trajectory_kinds(const struct reb_simulation*, const double* times, size_t count,
                                     uint8_t* output, size_t capacity);
/* H1: retain a read-only sealed window, including its post-event endpoint.
 * The handle owns coefficients and a read-only Rail mapping, never a solver.
 * Caller frees exactly once. Cost excludes immutable file-backed Rail pages.
 * Sampling is transactional and uses the same FP64 evaluator as the live view. */
CDE2_API int cde2_fc_trajectory_retain(const struct reb_simulation*, void** handle, size_t* bytes);
CDE2_API void cde2_fc_trajectory_free(void* handle);
CDE2_API uint64_t cde2_fc_trajectory_handles(void);
CDE2_API int cde2_fc_trajectory_read(const void* handle, const double* times, size_t samples,
    const int32_t* ids, size_t bodies, double meters, double* output, size_t capacity, uint8_t* kinds);
/* Mixed state indices: dynamic >= 0, rail = -2-index. Batch output is
 * [time][body][6], scaled by meters. No event may occur within this batch;
 * the caller owns event admission. At most 8 samples form one transaction.
 * On error *completed is zero, output is untouched and the complete integrator
 * is restored to the batch entry. Capacity is in doubles. */
CDE2_API int cde2_fc_sample(struct reb_simulation*, const int32_t*, size_t, double meters,
                          double* output, size_t capacity);
CDE2_API int cde2_fc_batch(struct reb_simulation*, const double* times, size_t samples,
                         const int32_t*, size_t bodies, double meters,
                         double* output, size_t capacity, size_t* completed);
/* Display only: states [N][7] = x,y,z,vx,vy,vz,m. Output [N][17] contains
 * 14 dashboard orbit fields followed by gx,gy,gz. NaN encodes an undefined
 * field. Equal ids suppress self gravity. Flags: 1 orbits, 2 gravity. */
CDE2_API int cde2_fc_display(const double* states,const int32_t* ids,size_t count,
                           double g,double softening,int32_t primary,unsigned flags,
                           double* output,size_t capacity);

/* Entries follow the original kinematic catalog. sorted_row is the numeric
 * kernel's row; gravity_row handles duplicate public IDs with last-row wins.
 * prefix is an already escaped JSON object prefix ready for the first field. */
typedef struct {
    size_t sorted_row, gravity_row;
    int32_t id_group;
    double mass;
    const char* prefix;
} Cde2DisplayBody;
typedef struct {
    double acceleration[3];
    const char* json_fields;
} Cde2DisplayThrust;
typedef struct {
    const char* data;
    size_t size;
    void* owner;
} Cde2DisplayJson;
/* rows is catalog-ordered FP64 [count][6]. thrust is optional. header_prefix
 * includes the opening bodies array. Release the result after consuming data. */
CDE2_API int cde2_fc_display_json(const Cde2DisplayBody* catalog, const double* rows, size_t count,
                                 double g, const Cde2DisplayThrust* thrust, const char* header_prefix,
                                 Cde2DisplayJson* result);
CDE2_API void cde2_fc_display_json_free(void* owner);

/* Send one Godot position frame followed by its JSONL state on the caller's
 * connected stream socket. xyz points to count contiguous native FP64 triples
 * in catalog order; state_line is state_size UTF-8 bytes including its LF.
 * timeout_ms is a whole-frame deadline (-1 blocking, 0 nonblocking).
 * Returns 0 or a positive errno; a transport failure may leave a partial
 * frame on the stream. The caller retains ownership of the fd and array. */
CDE2_API int cde2_fc_send_godot_positions(int fd, const double* xyz, size_t count,
                                         const char* state_line, size_t state_size, int64_t timeout_ms);

#ifdef __cplusplus
}
#endif
