#include "cde2_sim/world.h"
#include "orbit_step.h"
#include "adaptive_trail.h"

#include <algorithm>
#include <chrono>
#include <cmath>

namespace cde2::sim {

namespace {
uint64_t steady_now_ns() noexcept {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
}
} // namespace

void EventStream::sort_deterministic() {
    std::stable_sort(events_.begin(), events_.end(), [](const SimEvent& a, const SimEvent& b) {
        if (a.time_s != b.time_s) return a.time_s < b.time_s;
        if (a.entity_a != b.entity_a) return a.entity_a < b.entity_a;
        if (a.entity_b != b.entity_b) return a.entity_b < b.entity_b;
        return static_cast<uint16_t>(a.kind) < static_cast<uint16_t>(b.kind);
    });
}

SimWorld::SimWorld(const SimConfig& config)
    : config_(config),
      pool_(config.worker_threads),
      entities_(config.initial_capacity),
      integrator_(config) {
    gravity_ = std::make_shared<AnalyticGravityField>(std::vector<AnalyticGravityField::Body>{});
}

void SimWorld::set_gravity_field(std::shared_ptr<const GravityField> field) {
    previews_.clear();
    if (field) {
        gravity_ = std::move(field);
    } else {
        gravity_ = std::make_shared<AnalyticGravityField>(std::vector<AnalyticGravityField::Body>{});
    }
}

EntityId SimWorld::spawn_entity(const EntitySpawnDesc& desc) {
    const double init_dt = std::clamp(0.125, config_.min_dt_s, config_.max_dt_s);
    const EntityId id = entities_.spawn(desc, time_s_, init_dt);
    has_swept_interval_ = false;
    events_.push(SimEvent{
        .time_s = time_s_,
        .kind = EventKind::EntitySpawned,
        .entity_a = id,
        .position_m = desc.position_m,
        .rel_velocity_m_s = desc.velocity_m_s,
    });
    return id;
}

bool SimWorld::despawn_entity(EntityId id) {
    const uint32_t slot = entities_.dense_slot(id);
    if (slot == EntityTable::kInvalidSlot) return false;
    const Vec3d p{entities_.x[slot], entities_.y[slot], entities_.z[slot]};
    const Vec3d v{entities_.vx[slot], entities_.vy[slot], entities_.vz[slot]};
    const auto kind = static_cast<ControllerKind>(entities_.controller_kind[slot]);
    const auto controller = entities_.controller_slot[slot];
    const uint32_t pending = entities_.pending_plan[slot];
    if (kind == ControllerKind::OpenLoopPlan || pending != EntityTable::kInvalidSlot) --scheduled_entities_;
    if (pending != EntityTable::kInvalidSlot) controllers_.release(ControllerKind::OpenLoopPlan, pending);
    previews_.erase(id.raw());
    const bool ok = entities_.despawn(id);
    if (ok) {
        controllers_.release(kind, controller);
        has_swept_interval_ = false;
        events_.push(SimEvent{
            .time_s = time_s_,
            .kind = EventKind::EntityDespawned,
            .entity_a = id,
            .position_m = p,
            .rel_velocity_m_s = v,
        });
    }
    return ok;
}

void SimWorld::replace_controller(uint32_t dense, ControllerKind kind, uint32_t slot) noexcept {
    const auto old = static_cast<ControllerKind>(entities_.controller_kind[dense]);
    auto& pending = entities_.pending_plan[dense];
    if (old == ControllerKind::OpenLoopPlan || pending != EntityTable::kInvalidSlot) --scheduled_entities_;
    if (pending != EntityTable::kInvalidSlot) controllers_.release(ControllerKind::OpenLoopPlan, pending);
    pending = EntityTable::kInvalidSlot;
    controllers_.release(old, entities_.controller_slot[dense]);
    entities_.controller_kind[dense] = static_cast<uint8_t>(kind);
    entities_.controller_slot[dense] = slot;
    entities_.plan_at_start[dense] = kind == ControllerKind::OpenLoopPlan;
    if (kind == ControllerKind::OpenLoopPlan) ++scheduled_entities_;
    ++entities_.revision[dense];
}

bool SimWorld::set_open_loop_plan(EntityId id, double epoch_s, std::span<const OpenLoopSegment> segments) {
    const auto dense = entities_.dense_slot(id);
    if (dense == EntityTable::kInvalidSlot || segments.size() > UINT32_MAX || !std::isfinite(epoch_s)) return false;
    try {
        auto compiled = OrbitPlan::compile(segments, epoch_s);
        if (!compiled) {
            replace_controller(dense, ControllerKind::Coast, 0);
            return true;
        }
        const auto slot = controllers_.install_plan(std::move(compiled));
        replace_controller(dense, ControllerKind::OpenLoopPlan, slot);
    } catch (const std::invalid_argument&) {
        return false;
    }
    return true;
}

void SimWorld::apply_pending_commands() {
    for (const auto& cmd : commands_.items()) {
        if (cmd.kind == CommandKind::Spawn) {
            spawn_entity(cmd.spawn_desc);
            continue;
        }
        if (cmd.kind == CommandKind::Despawn) {
            despawn_entity(cmd.target);
            continue;
        }
        const uint32_t slot = entities_.dense_slot(cmd.target);
        if (slot == EntityTable::kInvalidSlot) continue;

        switch (cmd.kind) {
            case CommandKind::ApplyImpulse: {
                const double dv_mag = cmd.vector_value.norm();
                const double isp = cmd.scalar_a > 0.0 ? cmd.scalar_a : entities_.isp_s[slot];
                if (dv_mag > 0.0 && std::isfinite(dv_mag)) {
                    // If isp > 0 and propellant requested, apply Tsiolkovsky fuel expenditure.
                    if (cmd.scalar_b >= 0.0 && isp > 0.0) {
                        const double dry = entities_.dry_mass_kg[slot];
                        const double fuel = entities_.fuel_mass_kg[slot];
                        const double total = dry + fuel;
                        const double final_mass = total * std::exp(-dv_mag / (isp * kStandardGravity));
                        if (final_mass < dry - 1e-9) break; // Insufficient propellant; reject cleanly.
                        entities_.fuel_mass_kg[slot] = std::max(0.0, final_mass - dry);
                    }
                    entities_.vx[slot] += cmd.vector_value.x;
                    entities_.vy[slot] += cmd.vector_value.y;
                    entities_.vz[slot] += cmd.vector_value.z;
                    entities_.dt_s[slot] = std::min(entities_.dt_s[slot], 0.25);
                    ++entities_.revision[slot];
                    events_.push(SimEvent{
                        .time_s = time_s_,
                        .kind = EventKind::ImpulseApplied,
                        .entity_a = cmd.target,
                        .position_m = {entities_.x[slot], entities_.y[slot], entities_.z[slot]},
                        .rel_velocity_m_s = cmd.vector_value,
                        .scalar_a = dv_mag,
                        .scalar_b = entities_.fuel_mass_kg[slot],
                    });
                }
                break;
            }
            case CommandKind::SetMass:
                if (cmd.scalar_a > 0.0 && std::isfinite(cmd.scalar_a)) {
                    entities_.dry_mass_kg[slot] = cmd.scalar_a;
                }
                if (cmd.scalar_b >= 0.0 && std::isfinite(cmd.scalar_b)) {
                    entities_.fuel_mass_kg[slot] = cmd.scalar_b;
                }
                ++entities_.revision[slot];
                break;
            case CommandKind::SetPropulsionLimits:
                if (cmd.scalar_a >= 0.0 && std::isfinite(cmd.scalar_a)) {
                    entities_.max_thrust_n[slot] = cmd.scalar_a;
                }
                if (cmd.scalar_b > 0.0 && std::isfinite(cmd.scalar_b)) {
                    entities_.isp_s[slot] = cmd.scalar_b;
                }
                ++entities_.revision[slot];
                break;
            case CommandKind::SetCoast:
                replace_controller(slot, ControllerKind::Coast, 0);
                break;
            case CommandKind::SetExternalThrust: {
                const uint32_t cslot = controllers_.set_external_thrust(cmd.external_thrust);
                replace_controller(slot, ControllerKind::ExternalThrust, cslot);
                break;
            }
            case CommandKind::SetClosedLoopGuidance: {
                ClosedLoopGuidanceParams g = cmd.guidance;
                if (g.start_time_s <= 0.0) g.start_time_s = time_s_;
                const uint32_t cslot = controllers_.set_closed_loop(g);
                replace_controller(slot, ControllerKind::ClosedLoopGuidance, cslot);
                break;
            }
            case CommandKind::SetFlags:
                entities_.flags[slot] = cmd.u32_value;
                if ((cmd.u32_value & (kFlagManeuverable | kFlagActive)) != (kFlagManeuverable | kFlagActive) &&
                    (entities_.pending_plan[slot] != EntityTable::kInvalidSlot ||
                     entities_.controller_kind[slot] == static_cast<uint8_t>(ControllerKind::OpenLoopPlan)))
                    replace_controller(slot, ControllerKind::Coast, 0);
                else ++entities_.revision[slot];
                break;
            default:
                break;
        }
    }
    commands_.clear();
}

SimError SimWorld::step(double dt_s, StepStats* stats_out) {
    if (!std::isfinite(dt_s) || dt_s <= 0.0) return SimError::InvalidArgument;
    if (!gravity_) return SimError::InvalidArgument;
    const double t_next = time_s_ + dt_s;
    if (t_next <= time_s_ || !gravity_->covers(time_s_, t_next)) return SimError::OutOfRange;

    StepStats stats{};
    const uint64_t t0_ns = steady_now_ns();

    // Direct lifecycle changes after the last tick belong to the upcoming boundary.
    step_events_.clear();
    has_swept_interval_ = false;

    // Stage 1: Deterministic command application at tick boundary.
    const uint64_t cmd_begin = steady_now_ns();
    apply_pending_commands();
    stats.command_apply_ns = steady_now_ns() - cmd_begin;

    // Stage 2: Snapshot start-of-tick states & gravity endpoints.
    const uint64_t grav_begin = steady_now_ns();
    last_tick_start_s_ = time_s_;
    entities_.snapshot_previous_states();
    if (!gravity_->sample_sources(time_s_, cached_sources_start_) ||
        !gravity_->sample_sources(t_next, cached_sources_end_)) {
        return SimError::NonFiniteState;
    }
    stats.gravity_prep_ns = steady_now_ns() - grav_begin;

    // Stage 3: Parallel multi-rate adaptive propagation across all workers.
    const auto err = integrator_.advance(entities_, *gravity_, controllers_, pool_, time_s_, t_next,
                                         step_events_, stats, scheduled_entities_ != 0);
    if (err != SimError::Ok) return err;
    if (scheduled_entities_) {
        for (size_t i = 0; i < entities_.count(); ++i) {
            entities_.plan_at_start[i] = 0;
            auto& pending = entities_.pending_plan[i];
            const auto* next = controllers_.plan_at(pending);
            if (!next || next->epoch > t_next) continue;
            controllers_.release(static_cast<ControllerKind>(entities_.controller_kind[i]), entities_.controller_slot[i]);
            entities_.controller_kind[i] = static_cast<uint8_t>(ControllerKind::OpenLoopPlan);
            entities_.controller_slot[i] = pending;
            pending = EntityTable::kInvalidSlot;
        }
    }

    time_s_ = t_next;
    ++tick_index_;

    // Stage 4: Build once and publish surface contacts even when no observer issues a query.
    const uint64_t sp_begin = steady_now_ns();
    spatial_.rebuild(entities_, pool_);
    stats.spatial_build_ns = steady_now_ns() - sp_begin;
    planet_hits_.clear();
    spatial_.query_planet_impacts(entities_, cached_sources_start_, cached_sources_end_,
                                  last_tick_start_s_, time_s_, pool_, planet_hits_, &proximity_scratch_);
    for (const auto& h : planet_hits_) {
        step_events_.push(SimEvent{
            .time_s = h.t_contact_s, .kind = EventKind::ProximityContact,
            .aux_id = static_cast<uint32_t>(h.planet_index), .entity_a = h.entity_a,
            .position_m = h.contact_pos_m, .rel_velocity_m_s = h.rel_vel_m_s,
            .scalar_a = h.min_distance_m, .scalar_b = h.exit_fraction, .normal = h.normal,
        });
    }

    // Stage 5: Finalize the frame before exposing it to readers.
    events_.discard_prefix(completed_event_count_);
    events_.append(step_events_.items());
    events_.sort_deterministic();
    completed_event_count_ = events_.size();

    has_swept_interval_ = true;

    stats.step_wall_ns = steady_now_ns() - t0_ns;
    last_stats_ = stats;
    if (stats_out) *stats_out = stats;
    return SimError::Ok;
}

void SimWorld::predict_batch(PredictionRequest* requests, size_t count) {
    if (!requests || count == 0 || !gravity_) return;
    const TargetSnapshotView targets{&entities_, time_s_, true};
    pool_.parallel_for(count, 1, [&](uint32_t /*w*/, size_t begin, size_t end) {
        for (size_t i = begin; i < end; ++i) {
            auto& req = requests[i];
            const uint32_t slot = entities_.dense_slot(req.entity);
            if (slot == EntityTable::kInvalidSlot) {
                req.status = SimError::NotFound;
                continue;
            }
            if (uses_orbit_solver(entities_, slot, config_.integrator) ||
                (req.use_override_controller && config_.integrator == IntegratorKind::Dop853 &&
                 req.override_controller_kind == static_cast<uint8_t>(ControllerKind::Coast))) {
                auto input = orbit_input(entities_, controllers_, slot);
                if (req.use_override_controller) {
                    if (req.override_controller_kind != static_cast<uint8_t>(ControllerKind::Coast)) {
                        req.status = SimError::Unsupported;
                        continue;
                    }
                    input.external = nullptr; input.active = input.pending = nullptr;
                }
                if (req.sample_count && (!req.sample_times_s || !req.out_states_xyz_vxyz)) {
                    req.status = SimError::InvalidArgument;
                    continue;
                }
                OrbitResult out;
                double end = req.sample_count ? req.sample_times_s[req.sample_count - 1] : time_s_;
                req.status = propagate_orbit(config_, *gravity_, input, time_s_, end, out,
                    {req.sample_times_s, req.sample_count, 0, req.out_states_xyz_vxyz, req.out_fuel_kg});
                continue;
            }
            EntitySpawnDesc snap{};
            snap.position_m = {entities_.x[slot], entities_.y[slot], entities_.z[slot]};
            snap.velocity_m_s = {entities_.vx[slot], entities_.vy[slot], entities_.vz[slot]};
            snap.dry_mass_kg = entities_.dry_mass_kg[slot];
            snap.fuel_mass_kg = entities_.fuel_mass_kg[slot];
            snap.max_thrust_n = entities_.max_thrust_n[slot];
            snap.isp_s = entities_.isp_s[slot];
            const uint8_t kind = req.use_override_controller
                ? req.override_controller_kind
                : entities_.controller_kind[slot];
            const uint32_t cslot = req.use_override_controller
                ? req.override_controller_slot
                : entities_.controller_slot[slot];
            req.status = integrator_.propagate_single_trajectory(
                snap, kind, cslot, *gravity_, controllers_, targets, time_s_,
                req.sample_times_s, req.sample_count, req.out_states_xyz_vxyz, req.out_fuel_kg);
        }
    });
}

void SimWorld::predict_adaptive_batch(Cde2AdaptivePredictionRequest* requests, size_t count) {
    auto cfg = config_;
    cfg.max_substeps_per_tick = std::max(cfg.max_substeps_per_tick, 20000u);
    const TargetSnapshotView snapshot{&entities_, time_s_, true};
    auto predict = [&](Cde2AdaptivePredictionRequest& r) {
        if (!valid_trail_request(r, time_s_)) return SimError::InvalidArgument;
        const auto slot = entities_.dense_slot(EntityId::from_raw(r.entity_id));
        if (slot == EntityTable::kInvalidSlot) return SimError::NotFound;
        auto in = orbit_input(entities_, controllers_, slot);
        if (r.coast) { in.external = nullptr; in.active = in.pending = nullptr; }
        const double end = time_s_ + r.max_horizon_s;
        AdaptiveTrail trail(r, *gravity_, {time_s_,in.state});
        SimError err;
        if (!r.coast && !in.pending &&
            entities_.controller_kind[slot] == static_cast<uint8_t>(ControllerKind::ClosedLoopGuidance)) {
            const auto controller = entities_.controller_slot[slot];
            if (controllers_.closed_loops()[controller].law != GuidanceLaw::BrakeToTarget)
                return SimError::Unsupported;
            err = propagate_feedback_trail(cfg, *gravity_, controllers_, snapshot, in, controller, time_s_, end, trail);
        } else {
            OrbitResult out;
            err = propagate_orbit(cfg, *gravity_, in, time_s_, end, out, {}, &trail);
        }
        if (err == SimError::Ok) trail.finish();
        return err;
    };
    pool_.parallel_for(count, 1, [&](uint32_t, size_t first, size_t last) {
        for (size_t i = first; i < last; ++i) {
            auto& r = requests[i];
            r.out_count = 0; r.out_swept_rad = 0; r.truncated = 0;
            try { r.status = static_cast<int32_t>(predict(r)); }
            catch (SimError err) { r.status = static_cast<int32_t>(err); }
            catch (const std::bad_alloc&) { r.status = CDE2_SIM_OUT_OF_MEMORY; }
            if (r.status) { r.out_count = 0; r.out_swept_rad = 0; r.truncated = 0; }
        }
    });
}

bool SimWorld::has_queued_command(EntityId id) const {
    return std::any_of(commands_.items().begin(), commands_.items().end(),
                       [id](const SimCommand& cmd) { return cmd.target == id; });
}

SimError SimWorld::preview_plan(PredictionRequest& req, std::shared_ptr<const OrbitPlan> plan, uint64_t* token) {
    const auto i = entities_.dense_slot(req.entity);
    if (i == EntityTable::kInvalidSlot) return SimError::NotFound;
    if (!plan || plan->epoch < time_s_ || entities_.pending_plan[i] != EntityTable::kInvalidSlot ||
        has_queued_command(req.entity) ||
        !(entities_.flags[i] & kFlagManeuverable) || !(entities_.flags[i] & kFlagActive) ||
        !req.sample_count || !req.sample_times_s || !req.out_states_xyz_vxyz) return SimError::InvalidArgument;
    if (plan->epoch > time_s_ && entities_.controller_kind[i] == static_cast<uint8_t>(ControllerKind::ClosedLoopGuidance))
        return SimError::Unsupported;
    double end = req.sample_times_s[req.sample_count - 1];
    if (end < plan->end()) return SimError::OutOfRange;
    auto input = orbit_input(entities_, controllers_, i);
    input.pending = plan.get();
    input.check_candidate_budget = true;
    OrbitResult out;
    auto err = propagate_orbit(config_, *gravity_, input, time_s_, end, out,
        {req.sample_times_s, req.sample_count, 0, req.out_states_xyz_vxyz, req.out_fuel_kg});
    if (err != SimError::Ok || !token) return err;
    if (preview_sequence_ == UINT64_MAX) return SimError::OutOfRange;
    *token = ++preview_sequence_;
    previews_.insert_or_assign(req.entity.raw(), PlanPreview{*token, entities_.revision[i], std::move(plan)});
    return SimError::Ok;
}

SimError SimWorld::commit_plan(EntityId id, uint64_t token) {
    const auto i = entities_.dense_slot(id);
    if (i == EntityTable::kInvalidSlot) return SimError::NotFound;
    const auto it = previews_.find(id.raw());
    if (it == previews_.end() || it->second.token != token || it->second.revision != entities_.revision[i] ||
        it->second.plan->epoch < time_s_ || has_queued_command(id)) return SimError::InvalidArgument;
    auto& pending = entities_.pending_plan[i];
    if (pending != EntityTable::kInvalidSlot) return SimError::InvalidArgument;
    pending = controllers_.install_plan(it->second.plan);
    ++entities_.revision[i];  // The accepted schedule is visible at the command boundary.
    if (entities_.controller_kind[i] != static_cast<uint8_t>(ControllerKind::OpenLoopPlan)) ++scheduled_entities_;
    previews_.erase(it);
    return SimError::Ok;
}

void SimWorld::query_salvos(
    const SalvoArcQuery* salvos, size_t salvo_count, std::vector<SalvoEncounter>& out) {
    if (!has_swept_interval_) {
        out.clear();
        return;
    }
    spatial_.query_salvos(entities_, salvos, salvo_count, last_tick_start_s_, time_s_, pool_, out);
}

void SimWorld::query_proximity_contacts(
    double extra_margin_m, std::vector<ProximityHit>& out) {
    if (!has_swept_interval_) {
        out.clear();
        return;
    }
    spatial_.query_entity_contacts(entities_, extra_margin_m, last_tick_start_s_, time_s_, pool_, out,
                                   &proximity_scratch_);
    if (!planet_hits_.empty()) {
        const size_t pairs = out.size();
        out.insert(out.end(), planet_hits_.begin(), planet_hits_.end());
        std::inplace_merge(out.begin(), out.begin()+pairs, out.end(), ProximityHit::earlier);
    }
}

void SimWorld::query_radius(Vec3d center, double radius, std::vector<EntityId>& out) const {
    if (has_swept_interval_) spatial_.query_radius(entities_, center, radius, out);
    else out.clear();
}

} // namespace cde2::sim
