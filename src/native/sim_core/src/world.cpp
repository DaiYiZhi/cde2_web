#include "cde2_sim/world.h"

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
    controllers_.release(static_cast<ControllerKind>(entities_.controller_kind[dense]), entities_.controller_slot[dense]);
    entities_.controller_kind[dense] = static_cast<uint8_t>(kind);
    entities_.controller_slot[dense] = slot;
    ++entities_.revision[dense];
}

bool SimWorld::set_open_loop_plan(EntityId id, double epoch_s, std::span<const OpenLoopSegment> segments) {
    const auto dense = entities_.dense_slot(id);
    if (dense == EntityTable::kInvalidSlot || segments.size() > UINT32_MAX || !std::isfinite(epoch_s)) return false;
    const auto slot = controllers_.set_open_loop_plan(epoch_s, segments.data(), static_cast<uint32_t>(segments.size()));
    replace_controller(dense, ControllerKind::OpenLoopPlan, slot);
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
                ++entities_.revision[slot];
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
    events_.discard_prefix(completed_event_count_);
    completed_event_count_ = 0;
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
    const SimError err = integrator_.advance(
        entities_, *gravity_, controllers_, pool_, time_s_, t_next, events_, stats);
    if (err != SimError::Ok) return err;

    time_s_ = t_next;
    ++tick_index_;

    // Stage 4: Deterministic event ordering.
    events_.sort_deterministic();
    completed_event_count_ = events_.size();

    // Stage 5: Rebuild spatial broadphase index over [prev_pos, pos].
    const uint64_t sp_begin = steady_now_ns();
    spatial_.rebuild(entities_, pool_);
    has_swept_interval_ = true;
    stats.spatial_build_ns = steady_now_ns() - sp_begin;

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
    spatial_.query_entity_contacts(entities_, extra_margin_m, last_tick_start_s_, time_s_, pool_, out);
    spatial_.query_planet_impacts(
        entities_, cached_sources_start_, cached_sources_end_,
        last_tick_start_s_, time_s_, pool_, out);
    std::sort(out.begin(), out.end(), [](const ProximityHit& a, const ProximityHit& b) {
        if (a.t_contact_s != b.t_contact_s) return a.t_contact_s < b.t_contact_s;
        if (a.entity_a != b.entity_a) return a.entity_a < b.entity_a;
        if (a.entity_b != b.entity_b) return a.entity_b < b.entity_b;
        return a.planet_index < b.planet_index;
    });
}

} // namespace cde2::sim
