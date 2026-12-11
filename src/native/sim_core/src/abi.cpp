#include "cde2_sim/abi.h"

#include <algorithm>
#include <cstring>
#include <memory>
#include <new>
#include <vector>

#include "cde2_sim/world.h"
#include "orbit_plan.h"
#include "adaptive_trail.h"

struct Cde2SimWorld {
    cde2::sim::SimWorld impl;
    std::vector<cde2::sim::ProximityHit> contacts;
    std::vector<cde2::sim::EntityId> in_radius;
    explicit Cde2SimWorld(const cde2::sim::SimConfig& cfg) : impl(cfg) {}
};

namespace {
using namespace cde2::sim;

template<class F>
int32_t checked(F operation) noexcept {
    try {
        return static_cast<int32_t>(operation());
    } catch (const std::bad_alloc&) {
        return CDE2_SIM_OUT_OF_MEMORY;
    } catch (...) {
        return CDE2_SIM_INVALID_ARGUMENT;
    }
}

int32_t enqueue(Cde2SimWorld* world, uint64_t entity_id, SimCommand cmd) noexcept {
    if (!world) return CDE2_SIM_INVALID_ARGUMENT;
    cmd.target = EntityId::from_raw(entity_id);
    if (!world->impl.entities().alive(cmd.target)) return CDE2_SIM_NOT_FOUND;
    return checked([&] {
        world->impl.enqueue_command(cmd);
        return SimError::Ok;
    });
}

DynamicMassiveGravityField::State massive_state(const Cde2MassiveState& state) {
    const auto vec = [](const double (&a)[3]) { return Vec3d{a[0], a[1], a[2]}; };
    return {vec(state.position_m), vec(state.velocity_m_s), vec(state.acceleration_m_s2)};
}

SimError prediction_request(const Cde2PredictionRequest& r, PredictionRequest& output) {
    if (r.coast > 1 || (r.sample_count && (!r.sample_times_s || !r.out_states))) return SimError::InvalidArgument;
    if (r.sample_count > r.state_capacity_doubles / 6 || (r.out_fuel_kg && r.sample_count > r.fuel_capacity))
        return SimError::OutOfRange;
    output = {.entity = EntityId::from_raw(r.entity_id), .use_override_controller = r.coast != 0,
              .sample_times_s = r.sample_times_s, .sample_count = r.sample_count,
              .out_states_xyz_vxyz = r.out_states, .out_fuel_kg = r.out_fuel_kg};
    return SimError::Ok;
}

void copy_row(const SimEvent& e, Cde2SimEvent& out) {
    out = {e.time_s, static_cast<uint16_t>(e.kind), e.flags, e.aux_id, e.entity_a.raw(), e.entity_b.raw(),
           {e.position_m.x, e.position_m.y, e.position_m.z},
           {e.rel_velocity_m_s.x, e.rel_velocity_m_s.y, e.rel_velocity_m_s.z}, e.scalar_a, e.scalar_b};
}

void copy_row(const ProximityHit& h, Cde2ProximityHit& out) {
    out = {h.entity_a.raw(), h.entity_b.raw(), h.planet_index, h.t_contact_s, h.fraction, h.min_distance_m,
           {h.contact_pos_m.x, h.contact_pos_m.y, h.contact_pos_m.z},
           {h.rel_vel_m_s.x, h.rel_vel_m_s.y, h.rel_vel_m_s.z}};
}

void copy_row(const SimEvent& e, Cde2EventDetail& out) {
    copy_row(e, out.event);
    out.normal[0] = e.normal.x; out.normal[1] = e.normal.y; out.normal[2] = e.normal.z;
}

void copy_row(const ProximityHit& h, Cde2ContactDetail& out) {
    copy_row(h, out.hit);
    out.exit_fraction = h.exit_fraction;
    out.normal[0] = h.normal.x; out.normal[1] = h.normal.y; out.normal[2] = h.normal.z;
}

template<class Row>
int32_t event_rows(const Cde2SimWorld* world, Row* out, size_t capacity, size_t* count) {
    if (!world || !count || (capacity && !out)) return CDE2_SIM_INVALID_ARGUMENT;
    *count = world->impl.completed_event_count();
    for (size_t i = 0; i < std::min(capacity, *count); ++i) copy_row(world->impl.events().items()[i], out[i]);
    return CDE2_SIM_OK;
}

template<class Row>
int32_t contact_rows(Cde2SimWorld* world, double margin, Row* out, size_t capacity, size_t* count) {
    if (!world || !count || (capacity && !out) || !std::isfinite(margin) || margin < 0)
        return CDE2_SIM_INVALID_ARGUMENT;
    *count = 0;
    if (!world->impl.has_swept_interval()) return CDE2_SIM_OUT_OF_RANGE;
    return checked([&] {
        world->impl.query_proximity_contacts(margin, world->contacts);
        *count = world->contacts.size();
        for (size_t i = 0; i < std::min(capacity, *count); ++i) copy_row(world->contacts[i], out[i]);
        return SimError::Ok;
    });
}
} // namespace

extern "C" {

uint32_t cde2_sim_abi_version(void) {
    return cde2::sim::kSimCoreAbiVersion;
}

Cde2SimWorld* cde2_sim_create(const Cde2SimConfig* config) {
    try {
        cde2::sim::SimConfig cfg{};
        if (config) {
            if (config->struct_size != sizeof(Cde2SimConfig) || config->integrator_kind > 1) return nullptr;
            cfg.worker_threads = config->worker_threads;
            if (config->chunk_size > 0) cfg.chunk_size = config->chunk_size;
            if (config->initial_capacity > 0) cfg.initial_capacity = config->initial_capacity;
            cfg.integrator = static_cast<cde2::sim::IntegratorKind>(config->integrator_kind);
            if (config->abs_tol > 0.0) cfg.abs_tol = config->abs_tol;
            if (config->rel_tol > 0.0) cfg.rel_tol = config->rel_tol;
            if (config->min_dt_s > 0.0) cfg.min_dt_s = config->min_dt_s;
            if (config->max_dt_s > 0.0) cfg.max_dt_s = config->max_dt_s;
            if (config->max_substeps_per_tick > 0) {
                cfg.max_substeps_per_tick = config->max_substeps_per_tick;
            }
        }
        if (cfg.min_dt_s > cfg.max_dt_s || !std::isfinite(cfg.abs_tol + cfg.rel_tol + cfg.max_dt_s))
            return nullptr;
        return new (std::nothrow) Cde2SimWorld(cfg);
    } catch (...) {
        return nullptr;
    }
}

void cde2_sim_destroy(Cde2SimWorld* world) {
    delete world;
}

int32_t cde2_sim_set_analytic_gravity(
    Cde2SimWorld* world,
    const Cde2GravitySourceDesc* sources,
    size_t count,
    double softening_m) {
    if (!world || (count > 0 && !sources)) return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    try {
        std::vector<cde2::sim::AnalyticGravityField::Body> bodies;
        bodies.reserve(count);
        for (size_t i = 0; i < count; ++i) {
            const auto& s = sources[i];
            bodies.push_back(cde2::sim::AnalyticGravityField::Body{
                .pos_m = {s.x, s.y, s.z},
                .vel_m_s = {s.vx, s.vy, s.vz},
                .mu_m3_s2 = s.mu_m3_s2,
                .radius_m = s.radius_m,
                .orbit_radius_m = s.orbit_radius_m,
                .angular_rate_rad_s = s.angular_rate_rad_s,
                .initial_phase_rad = s.initial_phase_rad,
            });
        }
        world->impl.set_gravity_field(
            std::make_shared<cde2::sim::AnalyticGravityField>(std::move(bodies), softening_m));
        return 0;
    } catch (const std::bad_alloc&) {
        return static_cast<int32_t>(cde2::sim::SimError::OutOfMemory);
    } catch (...) {
        return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    }
}

uint64_t cde2_sim_spawn(Cde2SimWorld* world, const Cde2SpawnDesc* desc) {
    if (!world || !desc) return 0;
    try {
        cde2::sim::EntitySpawnDesc d{};
        d.position_m = {desc->x, desc->y, desc->z};
        d.velocity_m_s = {desc->vx, desc->vy, desc->vz};
        d.orientation = {desc->qw, desc->qx, desc->qy, desc->qz};
        d.bounding_radius_m = desc->bounding_radius_m;
        d.dry_mass_kg = desc->dry_mass_kg;
        d.fuel_mass_kg = desc->fuel_mass_kg;
        d.max_thrust_n = desc->max_thrust_n;
        d.isp_s = desc->isp_s;
        d.faction_id = desc->faction_id;
        d.flags = desc->flags;
        d.user_tag = desc->user_tag;
        return world->impl.spawn_entity(d).raw();
    } catch (...) {
        return 0;
    }
}

int32_t cde2_sim_set_rail_gravity(Cde2SimWorld* world, const char* path,
    const Cde2RailGravitySource* sources, size_t count, double meters_per_unit, double softening_m) {
    if (!world || !path || !*path || (count && !sources) || count > kMaxGravitySources)
        return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        std::vector<RailAsset::SourceMeta> meta;
        meta.reserve(count);
        for (size_t i = 0; i < count; ++i)
            meta.push_back({sources[i].rail_body_index, sources[i].mu_m3_s2, sources[i].radius_m, {}});
        auto asset = RailAsset::open(path, meters_per_unit, 0, std::move(meta), softening_m);
        if (!asset) return SimError::InvalidArgument;
        world->impl.set_gravity_field(std::make_shared<RailGravityField>(std::move(asset)));
        return SimError::Ok;
    });
}

int32_t cde2_sim_set_dynamic_massive_gravity(Cde2SimWorld* world, double t0, double t1,
    const Cde2MassiveBody* bodies, size_t count, double softening_m) {
    if (!world || (count && !bodies) || count > kMaxGravitySources) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        std::vector<DynamicMassiveGravityField::Body> input;
        input.reserve(count);
        for (size_t i = 0; i < count; ++i) {
            const auto& b = bodies[i];
            input.push_back({massive_state(b.start), massive_state(b.end), b.mu_m3_s2, b.radius_m});
        }
        world->impl.set_gravity_field(std::make_shared<DynamicMassiveGravityField>(t0, t1, input, softening_m));
        return SimError::Ok;
    });
}

int32_t cde2_sim_apply_impulse(Cde2SimWorld* world, uint64_t id, double dx, double dy, double dz,
                               double isp_s, uint32_t consume_fuel) {
    const Vec3d dv{dx, dy, dz};
    if (!std::isfinite(dv.norm()) || !std::isfinite(isp_s) || isp_s < 0 || consume_fuel > 1)
        return CDE2_SIM_INVALID_ARGUMENT;
    return enqueue(world, id, {.kind = CommandKind::ApplyImpulse, .vector_value = dv,
                               .scalar_a = isp_s, .scalar_b = consume_fuel ? 0.0 : -1.0});
}

int32_t cde2_sim_set_mass(Cde2SimWorld* world, uint64_t id, double dry, double fuel) {
    if (!(dry > 0) || !(fuel >= 0) || !std::isfinite(dry + fuel)) return CDE2_SIM_INVALID_ARGUMENT;
    return enqueue(world, id, {.kind = CommandKind::SetMass, .scalar_a = dry, .scalar_b = fuel});
}

int32_t cde2_sim_set_propulsion_limits(Cde2SimWorld* world, uint64_t id, double thrust, double isp) {
    if (!std::isfinite(thrust) || thrust < 0 || !std::isfinite(isp) || isp <= 0) return CDE2_SIM_INVALID_ARGUMENT;
    return enqueue(world, id, {.kind = CommandKind::SetPropulsionLimits, .scalar_a = thrust, .scalar_b = isp});
}

int32_t cde2_sim_set_coast(Cde2SimWorld* world, uint64_t id) {
    return enqueue(world, id, {.kind = CommandKind::SetCoast});
}

int32_t cde2_sim_apply_pending_commands(Cde2SimWorld* world) {
    if (!world) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        world->impl.apply_pending_commands();
        return SimError::Ok;
    });
}

int32_t cde2_sim_sample_gravity_body(const Cde2SimWorld* world, uint32_t body, const double* times,
                                     size_t count, double* rows, size_t capacity) {
    if (!world || (count && (!times || !rows)) || count > capacity / 6) return CDE2_SIM_INVALID_ARGUMENT;
    for (size_t i = 0; i < count; ++i) {
        Vec3d p{}, v{};
        if (!std::isfinite(times[i]) || !world->impl.gravity_field()->sample_body(times[i], body, p, v))
            return CDE2_SIM_OUT_OF_RANGE;
        const double values[]{p.x, p.y, p.z, v.x, v.y, v.z};
        std::copy_n(values, 6, rows + i * 6);
    }
    return CDE2_SIM_OK;
}

int32_t cde2_sim_set_flags(Cde2SimWorld* world, uint64_t id, uint32_t flags) {
    return enqueue(world, id, {.kind = CommandKind::SetFlags, .u32_value = flags});
}

int32_t cde2_sim_get_events(const Cde2SimWorld* world, Cde2SimEvent* out, size_t capacity, size_t* out_count) {
    return event_rows(world, out, capacity, out_count);
}

int32_t cde2_sim_get_event_details(const Cde2SimWorld* world, Cde2EventDetail* out, size_t capacity, size_t* count) {
    return event_rows(world, out, capacity, count);
}

int32_t cde2_sim_query_proximity(Cde2SimWorld* world, double margin, Cde2ProximityHit* out,
                                 size_t capacity, size_t* out_count) {
    return contact_rows(world, margin, out, capacity, out_count);
}

int32_t cde2_sim_query_contact_details(Cde2SimWorld* world, double margin, Cde2ContactDetail* out,
                                       size_t capacity, size_t* count) {
    return contact_rows(world, margin, out, capacity, count);
}

int32_t cde2_sim_query_radius(Cde2SimWorld* world, double x, double y, double z, double radius,
                              uint64_t* out, size_t capacity, size_t* out_count) {
    const Vec3d center{x,y,z};
    if (!world || !out_count || (capacity && !out) || !center.is_finite() || !std::isfinite(radius) || radius < 0)
        return CDE2_SIM_INVALID_ARGUMENT;
    *out_count = 0;
    if (!world->impl.has_swept_interval()) return CDE2_SIM_OUT_OF_RANGE;
    return checked([&] {
        world->impl.query_radius(center, radius, world->in_radius);
        *out_count = world->in_radius.size();
        for (size_t i = 0; i < std::min(capacity, *out_count); ++i) out[i] = world->in_radius[i].raw();
        return SimError::Ok;
    });
}

int32_t cde2_sim_predict_batch(Cde2SimWorld* world, Cde2PredictionRequest* requests, size_t count) {
    if (!world || (count && !requests)) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        std::vector<PredictionRequest> work;
        std::vector<size_t> indices;
        work.reserve(count);
        indices.reserve(count);
        for (size_t i = 0; i < count; ++i) {
            auto& r = requests[i];
            PredictionRequest request;
            r.status = static_cast<int32_t>(prediction_request(r, request));
            if (!r.status) {
                work.push_back(request);
                indices.push_back(i);
            }
        }
        world->impl.predict_batch(work.data(), work.size());
        for (size_t i = 0; i < work.size(); ++i) requests[indices[i]].status = static_cast<int32_t>(work[i].status);
        return SimError::Ok;
    });
}

int32_t cde2_sim_predict_adaptive_batch(Cde2SimWorld* world, Cde2AdaptivePredictionRequest* requests, size_t count) {
    if (!world || (count && !requests)) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        world->impl.predict_adaptive_batch(requests, count);
        for (size_t i = 0; i < count; ++i)
            if (requests[i].status == CDE2_SIM_INVALID_ARGUMENT) return SimError::InvalidArgument;
        return SimError::Ok;
    });
}

int32_t cde2_sim_sample_gravity_body_adaptive(const Cde2SimWorld* world, uint32_t body, double start, double end,
    double angle, double tolerance, uint32_t mode, double* times, double* states, size_t capacity, size_t* count) {
    if (!world || !count) return CDE2_SIM_INVALID_ARGUMENT;
    *count = 0;
    Cde2AdaptivePredictionRequest r{};
    r.max_horizon_s = end-start; r.max_angle_rad = angle; r.rel_chord_tol = tolerance; r.sampling_mode = mode;
    r.out_times_s = times; r.out_states = states; r.capacity = capacity;
    if (!valid_trail_request(r,start)) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] {
        try {
            const auto err = sample_body_trail(*world->impl.gravity_field(), body, start, end, r);
            if (err == SimError::Ok) *count = r.out_count;
            return err;
        } catch (SimError err) { return err; }
    });
}

int32_t cde2_sim_preview_plan(Cde2SimWorld* world, const Cde2ManeuverPlan* plan, double effective,
                              Cde2PredictionRequest* request, uint64_t* token) {
    if (!world || !plan || !request || request->coast) return CDE2_SIM_INVALID_ARGUMENT;
    if (token) *token = 0;
    request->status = checked([&] {
        PredictionRequest r;
        auto err = prediction_request(*request, r);
        if (err != SimError::Ok) return err;
        return world->impl.preview_plan(r, OrbitPlan::compile(*plan, effective), token);
    });
    return request->status;
}

int32_t cde2_sim_commit_plan(Cde2SimWorld* world, uint64_t id, uint64_t token) {
    if (!world) return CDE2_SIM_INVALID_ARGUMENT;
    return checked([&] { return world->impl.commit_plan(EntityId::from_raw(id), token); });
}

int32_t cde2_sim_despawn(Cde2SimWorld* world, uint64_t entity_id) {
    if (!world) return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    return checked([&] {
        return world->impl.despawn_entity(EntityId::from_raw(entity_id)) ? SimError::Ok : SimError::NotFound;
    });
}

int32_t cde2_sim_set_external_thrust(
    Cde2SimWorld* world,
    uint64_t entity_id,
    double dir_x, double dir_y, double dir_z,
    double throttle,
    double end_time_s) {
    const Vec3d dir{dir_x, dir_y, dir_z};
    if (!dir.is_finite() || !std::isfinite(throttle) || !std::isfinite(end_time_s)) {
        return CDE2_SIM_INVALID_ARGUMENT;
    }
    return enqueue(world, entity_id, {
        .kind = CommandKind::SetExternalThrust,
        .external_thrust = {dir, throttle, end_time_s},
    });
}

int32_t cde2_sim_set_closed_loop_guidance(
    Cde2SimWorld* world,
    uint64_t entity_id,
    uint64_t target_entity_id,
    uint8_t guidance_law,
    double nav_gain,
    double max_throttle,
    double cutoff_range_m) {
    if (guidance_law > static_cast<uint8_t>(GuidanceLaw::BrakeToTarget) ||
        !std::isfinite(nav_gain) || !std::isfinite(max_throttle) ||
        !std::isfinite(cutoff_range_m) || cutoff_range_m < 0.0) {
        return CDE2_SIM_INVALID_ARGUMENT;
    }
    SimCommand cmd{};
    cmd.kind = CommandKind::SetClosedLoopGuidance;
    cmd.guidance.target = EntityId::from_raw(target_entity_id);
    cmd.guidance.law = static_cast<GuidanceLaw>(guidance_law);
    cmd.guidance.nav_gain = nav_gain;
    cmd.guidance.max_throttle = max_throttle;
    cmd.guidance.cutoff_range_m = cutoff_range_m;
    return enqueue(world, entity_id, cmd);
}

int32_t cde2_sim_step(Cde2SimWorld* world, double dt_s, Cde2StepStats* stats_out) {
    if (!world) return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    try {
        cde2::sim::StepStats st{};
        const auto err = world->impl.step(dt_s, &st);
        if (stats_out) {
            stats_out->active_entities = st.active_entities;
            stats_out->total_substeps = st.total_substeps;
            stats_out->rejected_substeps = st.rejected_substeps;
            stats_out->force_evaluations = st.force_evaluations;
            stats_out->step_wall_ns = st.step_wall_ns;
            stats_out->gravity_prep_ns = st.gravity_prep_ns;
            stats_out->spatial_build_ns = st.spatial_build_ns;
            stats_out->command_apply_ns = st.command_apply_ns;
        }
        return static_cast<int32_t>(err);
    } catch (const std::bad_alloc&) {
        return static_cast<int32_t>(cde2::sim::SimError::OutOfMemory);
    } catch (...) {
        return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    }
}

double cde2_sim_time(const Cde2SimWorld* world) {
    return world ? world->impl.time_s() : 0.0;
}

int32_t cde2_sim_spatial_ready(const Cde2SimWorld* world) {
    return world && world->impl.has_swept_interval();
}

uint32_t cde2_sim_worker_threads(const Cde2SimWorld* world) {
    return world ? world->impl.worker_threads() : 0u;
}

int32_t cde2_sim_view_soa(const Cde2SimWorld* world, Cde2SoAView* out) {
    if (!world || !out) return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    const auto& e = world->impl.entities();
    static_assert(sizeof(cde2::sim::EntityId) == sizeof(uint64_t));
    out->count = e.count();
    out->entity_ids = reinterpret_cast<const uint64_t*>(e.dense_entity.data());
    out->user_tags = e.user_tag.data();
    out->faction_ids = e.faction_id.data();
    out->flags = e.flags.data();
    out->revisions = e.revision.data();
    out->x = e.x.data();
    out->y = e.y.data();
    out->z = e.z.data();
    out->vx = e.vx.data();
    out->vy = e.vy.data();
    out->vz = e.vz.data();
    out->gx = e.gx.data();
    out->gy = e.gy.data();
    out->gz = e.gz.data();
    out->tx = e.tx.data();
    out->ty = e.ty.data();
    out->tz = e.tz.data();
    out->radius_m = e.radius_m.data();
    out->dry_mass_kg = e.dry_mass_kg.data();
    out->fuel_mass_kg = e.fuel_mass_kg.data();
    out->dt_s = e.dt_s.data();
    return 0;
}

int32_t cde2_sim_pack_kinematics(
    const Cde2SimWorld* world,
    const uint32_t* dense_indices,
    size_t count,
    double scale,
    double* out_rows,
    size_t out_capacity_doubles) {
    if (!world || !out_rows || !std::isfinite(scale) || scale <= 0.0) {
        return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    }
    const auto& e = world->impl.entities();
    const size_t n = dense_indices ? count : e.count();
    if (out_capacity_doubles < n * 6) {
        return static_cast<int32_t>(cde2::sim::SimError::OutOfRange);
    }
    if (dense_indices) {
        for (size_t i = 0; i < n; ++i) {
            const uint32_t idx = dense_indices[i];
            if (idx >= e.count()) return static_cast<int32_t>(cde2::sim::SimError::OutOfRange);
            double* row = out_rows + i * 6;
            row[0] = e.x[idx] * scale;
            row[1] = e.y[idx] * scale;
            row[2] = e.z[idx] * scale;
            row[3] = e.vx[idx] * scale;
            row[4] = e.vy[idx] * scale;
            row[5] = e.vz[idx] * scale;
        }
    } else {
        for (size_t i = 0; i < n; ++i) {
            double* row = out_rows + i * 6;
            row[0] = e.x[i] * scale;
            row[1] = e.y[i] * scale;
            row[2] = e.z[i] * scale;
            row[3] = e.vx[i] * scale;
            row[4] = e.vy[i] * scale;
            row[5] = e.vz[i] * scale;
        }
    }
    return 0;
}

int32_t cde2_sim_query_salvos(
    Cde2SimWorld* world,
    const Cde2SalvoArcQuery* salvos,
    size_t salvo_count,
    Cde2SalvoEncounter* out,
    size_t out_capacity,
    size_t* out_count) {
    if (!world || !out_count || (salvo_count > 0 && !salvos) || (out_capacity > 0 && !out)) {
        return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    }
    *out_count = 0;
    if (!world->impl.has_swept_interval()) {
        return static_cast<int32_t>(cde2::sim::SimError::OutOfRange);
    }
    try {
        std::vector<cde2::sim::SalvoArcQuery> queries;
        queries.reserve(salvo_count);
        for (size_t i = 0; i < salvo_count; ++i) {
            const auto& q = salvos[i];
            queries.push_back(cde2::sim::SalvoArcQuery{
                .salvo_id = q.salvo_id,
                .source_faction = q.source_faction,
                .target_faction_mask = q.target_faction_mask,
                .start_pos_m = {q.start_x, q.start_y, q.start_z},
                .end_pos_m = {q.end_x, q.end_y, q.end_z},
                .start_dispersion_radius_m = q.start_dispersion_radius_m,
                .end_dispersion_radius_m = q.end_dispersion_radius_m,
            });
        }
        std::vector<cde2::sim::SalvoEncounter> found;
        world->impl.query_salvos(queries.data(), queries.size(), found);
        *out_count = found.size();
        const size_t to_copy = std::min(out_capacity, found.size());
        for (size_t i = 0; i < to_copy; ++i) {
            const auto& f = found[i];
            out[i] = Cde2SalvoEncounter{
                .salvo_id = f.salvo_id,
                .reserved = 0,
                .target_entity_id = f.target.raw(),
                .t_cpa_s = f.t_cpa_s,
                .fraction = f.fraction,
                .miss_distance_m = f.miss_distance_m,
                .cone_radius_m = f.cone_radius_m,
                .target_radius_m = f.target_radius_m,
                .rel_pos = {f.rel_pos_m.x, f.rel_pos_m.y, f.rel_pos_m.z},
                .rel_vel = {f.rel_vel_m_s.x, f.rel_vel_m_s.y, f.rel_vel_m_s.z},
                .target_accel = {f.target_accel_m_s2.x, f.target_accel_m_s2.y, f.target_accel_m_s2.z},
            };
        }
        return 0;
    } catch (const std::bad_alloc&) {
        return static_cast<int32_t>(cde2::sim::SimError::OutOfMemory);
    } catch (...) {
        return static_cast<int32_t>(cde2::sim::SimError::InvalidArgument);
    }
}

} // extern "C"
