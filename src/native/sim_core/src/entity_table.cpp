#include "cde2_sim/entity_table.h"

#include <algorithm>
#include <cstring>
#include <stdexcept>

namespace cde2::sim {

EntityTable::EntityTable(size_t initial_capacity) {
    if (initial_capacity > 0) reserve(initial_capacity);
}

void EntityTable::reserve(size_t cap) {
    dense_entity.reserve(cap);
    user_tag.reserve(cap);
    faction_id.reserve(cap);
    flags.reserve(cap);
    revision.reserve(cap);

    x.reserve(cap);
    y.reserve(cap);
    z.reserve(cap);
    vx.reserve(cap);
    vy.reserve(cap);
    vz.reserve(cap);
    ax.reserve(cap);
    ay.reserve(cap);
    az.reserve(cap);
    gx.reserve(cap);
    gy.reserve(cap);
    gz.reserve(cap);
    tx.reserve(cap);
    ty.reserve(cap);
    tz.reserve(cap);
    radius_m.reserve(cap);

    qw.reserve(cap);
    qx.reserve(cap);
    qy.reserve(cap);
    qz.reserve(cap);

    dry_mass_kg.reserve(cap);
    fuel_mass_kg.reserve(cap);
    max_thrust_n.reserve(cap);
    isp_s.reserve(cap);

    dt_s.reserve(cap);
    controller_kind.reserve(cap);
    controller_slot.reserve(cap);
    pending_plan.reserve(cap);
    plan_at_start.reserve(cap);

    prev_x.reserve(cap);
    prev_y.reserve(cap);
    prev_z.reserve(cap);
    prev_vx.reserve(cap);
    prev_vy.reserve(cap);
    prev_vz.reserve(cap);
    prev_ax.reserve(cap);
    prev_ay.reserve(cap);
    prev_az.reserve(cap);

    sparse_slot_.reserve(cap);
    sparse_gen_.reserve(cap);
    free_indices_.reserve(cap);
    reserved_capacity_ = std::max(reserved_capacity_, cap);
}

EntityId EntityTable::spawn(const EntitySpawnDesc& desc, double /*current_time_s*/, double initial_dt_s) {
    const size_t required = dense_entity.size() + 1;
    if (required > reserved_capacity_) reserve(std::max(required, 2 * dense_entity.size()));
    uint32_t sparse_idx = 0;
    uint32_t gen = 1;
    if (!free_indices_.empty()) {
        sparse_idx = free_indices_.back();
        free_indices_.pop_back();
        gen = sparse_gen_[sparse_idx];
    } else {
        if (sparse_slot_.size() == kInvalidSlot) throw std::length_error("Entity indices exhausted");
        sparse_idx = static_cast<uint32_t>(sparse_slot_.size());
        if (sparse_idx >= sparse_gen_.capacity() || sparse_idx >= free_indices_.capacity() ||
            sparse_idx >= sparse_slot_.capacity()) {
            const size_t cap = std::max<size_t>(1, 2 * static_cast<size_t>(sparse_idx));
            sparse_slot_.reserve(cap);
            sparse_gen_.reserve(cap);
            free_indices_.reserve(cap);
        }
        sparse_slot_.push_back(kInvalidSlot);
        sparse_gen_.push_back(1u);
        gen = 1u;
    }

    const uint32_t slot = static_cast<uint32_t>(dense_entity.size());
    const EntityId id{sparse_idx, gen};
    sparse_slot_[sparse_idx] = slot;

    dense_entity.push_back(id);
    user_tag.push_back(desc.user_tag);
    faction_id.push_back(desc.faction_id);
    flags.push_back(desc.flags);
    revision.push_back(1u);

    x.push_back(desc.position_m.x);
    y.push_back(desc.position_m.y);
    z.push_back(desc.position_m.z);
    vx.push_back(desc.velocity_m_s.x);
    vy.push_back(desc.velocity_m_s.y);
    vz.push_back(desc.velocity_m_s.z);
    ax.push_back(0.0);
    ay.push_back(0.0);
    az.push_back(0.0);
    gx.push_back(0.0);
    gy.push_back(0.0);
    gz.push_back(0.0);
    tx.push_back(0.0);
    ty.push_back(0.0);
    tz.push_back(0.0);
    radius_m.push_back(std::max(0.0, desc.bounding_radius_m));

    qw.push_back(desc.orientation.w);
    qx.push_back(desc.orientation.x);
    qy.push_back(desc.orientation.y);
    qz.push_back(desc.orientation.z);

    dry_mass_kg.push_back(std::max(1e-6, desc.dry_mass_kg));
    fuel_mass_kg.push_back(std::max(0.0, desc.fuel_mass_kg));
    max_thrust_n.push_back(std::max(0.0, desc.max_thrust_n));
    isp_s.push_back(std::max(1e-3, desc.isp_s));

    dt_s.push_back(initial_dt_s > 0.0 ? initial_dt_s : 0.125);
    controller_kind.push_back(0u);
    controller_slot.push_back(0u);
    pending_plan.push_back(kInvalidSlot);
    plan_at_start.push_back(0);

    prev_x.push_back(desc.position_m.x);
    prev_y.push_back(desc.position_m.y);
    prev_z.push_back(desc.position_m.z);
    prev_vx.push_back(desc.velocity_m_s.x);
    prev_vy.push_back(desc.velocity_m_s.y);
    prev_vz.push_back(desc.velocity_m_s.z);
    prev_ax.push_back(0.0);
    prev_ay.push_back(0.0);
    prev_az.push_back(0.0);

    return id;
}

bool EntityTable::despawn(EntityId id) {
    const uint32_t slot = dense_slot(id);
    if (slot == kInvalidSlot) return false;

    const uint32_t last = static_cast<uint32_t>(dense_entity.size() - 1);
    if (slot != last) {
        const EntityId moved = dense_entity[last];
        dense_entity[slot] = moved;
        sparse_slot_[moved.index] = slot;

        auto move_back = [&](auto& vec) { vec[slot] = vec[last]; };
        move_back(user_tag);
        move_back(faction_id);
        move_back(flags);
        move_back(revision);
        move_back(x);
        move_back(y);
        move_back(z);
        move_back(vx);
        move_back(vy);
        move_back(vz);
        move_back(ax);
        move_back(ay);
        move_back(az);
        move_back(gx);
        move_back(gy);
        move_back(gz);
        move_back(tx);
        move_back(ty);
        move_back(tz);
        move_back(radius_m);
        move_back(qw);
        move_back(qx);
        move_back(qy);
        move_back(qz);
        move_back(dry_mass_kg);
        move_back(fuel_mass_kg);
        move_back(max_thrust_n);
        move_back(isp_s);
        move_back(dt_s);
        move_back(controller_kind);
        move_back(controller_slot);
        move_back(pending_plan);
        move_back(plan_at_start);
        move_back(prev_x);
        move_back(prev_y);
        move_back(prev_z);
        move_back(prev_vx);
        move_back(prev_vy);
        move_back(prev_vz);
        move_back(prev_ax);
        move_back(prev_ay);
        move_back(prev_az);
    }

    auto pop = [](auto& vec) { vec.pop_back(); };
    pop(dense_entity);
    pop(user_tag);
    pop(faction_id);
    pop(flags);
    pop(revision);
    pop(x);
    pop(y);
    pop(z);
    pop(vx);
    pop(vy);
    pop(vz);
    pop(ax);
    pop(ay);
    pop(az);
    pop(gx);
    pop(gy);
    pop(gz);
    pop(tx);
    pop(ty);
    pop(tz);
    pop(radius_m);
    pop(qw);
    pop(qx);
    pop(qy);
    pop(qz);
    pop(dry_mass_kg);
    pop(fuel_mass_kg);
    pop(max_thrust_n);
    pop(isp_s);
    pop(dt_s);
    pop(controller_kind);
    pop(controller_slot);
    pop(pending_plan);
    pop(plan_at_start);
    pop(prev_x);
    pop(prev_y);
    pop(prev_z);
    pop(prev_vx);
    pop(prev_vy);
    pop(prev_vz);
    pop(prev_ax);
    pop(prev_ay);
    pop(prev_az);

    sparse_slot_[id.index] = kInvalidSlot;
    const EntityId next = id.next_generation();
    sparse_gen_[id.index] = next.generation;
    if (next.valid()) free_indices_.push_back(id.index);
    return true;
}

void EntityTable::snapshot_previous_states() {
    const size_t n = dense_entity.size();
    if (n == 0) return;
    std::memcpy(prev_x.data(), x.data(), n * sizeof(double));
    std::memcpy(prev_y.data(), y.data(), n * sizeof(double));
    std::memcpy(prev_z.data(), z.data(), n * sizeof(double));
    std::memcpy(prev_vx.data(), vx.data(), n * sizeof(double));
    std::memcpy(prev_vy.data(), vy.data(), n * sizeof(double));
    std::memcpy(prev_vz.data(), vz.data(), n * sizeof(double));
    std::memcpy(prev_ax.data(), ax.data(), n * sizeof(double));
    std::memcpy(prev_ay.data(), ay.data(), n * sizeof(double));
    std::memcpy(prev_az.data(), az.data(), n * sizeof(double));
}

} // namespace cde2::sim
