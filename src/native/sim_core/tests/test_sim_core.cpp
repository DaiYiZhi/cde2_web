#include "cde2_sim/abi.h"
#include "cde2_sim/world.h"

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <limits>
#include <string>
#include <string_view>
#include <thread>
#include <vector>
#include <unistd.h>

using namespace cde2::sim;

#define CHECK(expr) do { if (!(expr)) { \
    std::fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #expr); std::exit(1); \
} } while (false)

namespace cde2::sim {
struct EntityTableTestAccess {
    static EntityId seed_generation(EntityTable& table, EntityId id, uint32_t generation) {
        const auto slot = table.dense_slot(id);
        table.sparse_gen_[id.index] = generation;
        return table.dense_entity[slot] = EntityId{id.index, generation};
    }
};
}

namespace {
using Row = std::array<double, 6>;
constexpr double nan = std::numeric_limits<double>::quiet_NaN();

struct RailFile {
    std::string path = (std::filesystem::temp_directory_path() / "sim-core-rail-XXXXXX").string();
    RailFile() {
        const int fd = mkstemp(path.data());
        CHECK(fd >= 0);
        close(fd);
    }
    ~RailFile() { std::filesystem::remove(path); }
    void write(std::string_view magic, const std::string& header, const std::vector<Row>& rows,
               uint32_t length = 0) const {
        std::ofstream f(path, std::ios::binary | std::ios::trunc);
        if (!length) length = static_cast<uint32_t>(header.size());
        f.write(magic.data(), magic.size());
        f.write(reinterpret_cast<const char*>(&length), sizeof(length));
        f.write(header.data(), header.size());
        f.write(reinterpret_cast<const char*>(rows.data()), rows.size() * sizeof(Row));
        CHECK(f.good());
    }
};

const std::string legacy = R"({"frame_count":3,"body_count":1,"sample_dt_seconds":2,"duration_seconds":3,"bodies":[{"body_id":"月"}]})";
const std::string hermite = R"({"schema":"cde2.trajectory_rails.v2","version":2,"interpolation":"hermite-v1","frame_count":3,"body_count":1,"sample_dt_seconds":2,"t_start_seconds":10,"t_end_seconds":13,"duration_seconds":3,"units":{"position":"km","velocity":"km/s","mass":"kg","time":"s"},"frame":"J2000","observer":"SSB","abcorr":"NONE","epoch":"fixture","source":{},"et_start_seconds_tdb":0,"bodies":[{"body_id":"月","radius":1}]})";
const std::vector<Row> cubic{{1,0,0,0,0,0}, {9,0,0,12,0,0}, {28,0,0,27,0,0}};

std::string changed(std::string header, std::string_view from, std::string_view to) {
    const size_t where = header.find(from);
    CHECK(where != std::string::npos);
    return header.replace(where, from.size(), to);
}

void rail() {
    RailFile file;
    auto open = [&](double scale = 0, uint32_t body = 0, double radius = 1000) {
        return RailAsset::open(file.path, scale, 1, {{body, 11, radius, "月"}}, 2);
    };
    Vec3d p, v;
    file.write("CDE2TRK1", legacy, cubic);
    CHECK(!open()); // legacy header omits units
    {
        auto asset = open(1);
        CHECK(asset && !asset->is_hermite());
        CHECK(asset->sample_body(-1, 0, p, v) && p.x == 1);
        CHECK(asset->sample_body(1, 0, p, v) && p.x == 5 && v.x == 6);
        CHECK(asset->sample_body(3, 0, p, v) && p.x == 18.5); // historical uniform grid
        CHECK(asset->sample_body(100, 0, p, v) && p.x == 28);
    }
    file.write("CDE2TRK2", hermite, cubic);
    CHECK(!open(1) && !open(1000, 1) && !open(1000, 0, -1));
    {
        auto asset = open();
        CHECK(asset && asset->t_start() == 10 && asset->t_end() == 13 && asset->frame_count() == 3);
        CHECK(!asset->sample_body(9.999, 0, p, v) && !asset->sample_body(13.001, 0, p, v));
        CHECK(!asset->sample_body(nan, 0, p, v));
        RailGravityField field(asset);
        std::vector<std::thread> readers;
        for (int lane = 0; lane < 8; ++lane) {
            readers.emplace_back([&, lane] {
                GravitySourcesSoA sources;
                for (int j = 0; j < 512; ++j) {
                    const double t = ((31*j + lane) % 25) / 8.0;
                    CHECK(field.sample_sources(10+t, sources) && sources.count == 1);
                    CHECK(sources.x[0] == (1+t*t*t)*1000 && sources.vx[0] == 3*t*t*1000);
                    CHECK(sources.radius_m[0] == 1000 && sources.mu[0] == 11 && sources.softening_sq == 4);
                }
            });
        }
        for (auto& reader : readers) reader.join();
    }

    for (const auto& header : {
            changed(legacy, "3,", "3.0,"), changed(legacy, "3,", "true,"),
            changed(legacy, "3,", "4294967296,"), changed(legacy, "3,", "1,"),
            changed(legacy, "2,", "0,"), changed(legacy, "2,", "1e999,"),
            changed(legacy, "3,\"bodies\"", "5,\"bodies\""),
            changed(legacy, "\"frame_count\":3", "\"decoy\":{\"frame_count\":3}"),
            changed(legacy, "\"frame_count\":3", "\"frame_count\":2,\"frame_count\":3"),
            changed(legacy, "月", std::string("\xC0\x80", 2)), legacy + " null"}) {
        file.write("CDE2TRK1", header, cubic);
        CHECK(!open(1));
    }
    for (const auto& header : {changed(hermite, "hermite-v1", "linear-v1"),
            changed(hermite, "\"duration_seconds\":3", "\"duration_seconds\":2"),
            changed(hermite, "\"t_end_seconds\":13", "\"t_end_seconds\":15"),
            changed(hermite, "\"t_start_seconds\":10", "\"t_start_seconds\":14"),
            changed(hermite, "km/s", "m/s"), changed(hermite, "\"radius\":1", "\"radius\":-1")}) {
        file.write("CDE2TRK2", header, cubic);
        CHECK(!open());
    }
    file.write("BADMAGIC", legacy, cubic);
    CHECK(!open(1));
    file.write("CDE2TRK1", legacy, cubic, UINT32_MAX);
    CHECK(!open(1));
    file.write("CDE2TRK1", legacy, {cubic.front()});
    CHECK(!open(1));
    auto invalid_rows = cubic;
    invalid_rows[1][2] = nan;
    file.write("CDE2TRK2", hermite, invalid_rows);
    CHECK(!open());
    file.write("CDE2TRK1", legacy, cubic);
    { std::ofstream append(file.path, std::ios::binary | std::ios::app); append.put('\0'); }
    CHECK(!open(1));
}

DynamicMassiveGravityField::State quintic(double t) {
    const double p = 8 + t*(3 + t*(-2 + t*(4 + t*(1 + t))));
    const double v = 3 + t*(-4 + t*(12 + t*(4 + 5*t)));
    const double a = -4 + t*(24 + t*(12 + 20*t));
    return {{p, 2*p, -p}, {v, 2*v, -v}, {a, 2*a, -a}};
}

void massive_window() {
    using Field = DynamicMassiveGravityField;
    std::array<Field::Body, 2> input{{{quintic(0), quintic(2), 5000, 2}, {quintic(2), quintic(4), 3000, 1}}};
    Field field(100, 102, input, 3);
    input[0].start.position_m.x = nan;
    std::vector<std::thread> readers;
    for (int lane = 0; lane < 8; ++lane) {
        readers.emplace_back([&, lane] {
            GravitySourcesSoA samples;
            for (int j = 0; j < 700; ++j) {
                const double t = ((j*11 + lane) % 17) / 8.0;
                CHECK(field.sample_sources(100+t, samples));
                CHECK(samples.count == 2 && samples.mu[0] == 5000 && samples.radius_m[1] == 1);
                CHECK(samples.softening_sq == 9 && samples.body_index[1] == 1);
                for (uint32_t i = 0; i < 2; ++i) {
                    const auto expected = quintic(t + 2*i);
                    Vec3d p, v;
                    CHECK(field.sample_body(100+t, i, p, v));
                    CHECK((p-expected.position_m).norm() < 1e-10 && (v-expected.velocity_m_s).norm() < 1e-10);
                    CHECK(p.x == samples.x[i] && p.z == samples.z[i] && v.y == samples.vy[i]);
                }
            }
        });
    }
    for (auto& reader : readers) reader.join();
    Vec3d p, v;
    CHECK(!field.sample_body(99, 0, p, v) && !field.sample_body(103, 0, p, v));
    CHECK(!field.sample_body(nan, 0, p, v) && !field.sample_body(100, 2, p, v));
    try { Field invalid(0, 1, input); CHECK(false); } catch (const std::invalid_argument&) {}
    try { Field invalid(0, 0, {}); CHECK(false); } catch (const std::invalid_argument&) {}
}

void entity_ids() {
    EntityTable table(2);
    const auto old = table.spawn({}, 0, 1);
    const auto survivor = table.spawn({}, 0, 2);
    const auto almost = EntityTableTestAccess::seed_generation(table, old, UINT32_MAX-1);
    CHECK(table.despawn(almost));
    auto last = table.spawn({}, 0, 3);
    CHECK(last.index == old.index && last.generation == UINT32_MAX && EntityId::from_raw(last.raw()) == last);
    CHECK(table.despawn(last));
    auto fresh = table.spawn({}, 0, 4);
    CHECK(fresh.valid() && fresh.index != old.index);
    CHECK(!table.alive(old) && !table.alive(almost) && !table.despawn(last));
    CHECK(table.dense_slot(survivor) == 0 && table.dt_s[0] == 2);
}

void controllers() {
    SimWorld world({.worker_threads = 1, .initial_capacity = 4});
    std::array<OpenLoopSegment, 9> segments{};
    segments[0].duration_s = 1e6;
    segments[0].thrust_n = 7;
    auto head = world.spawn_entity({});
    auto pinned = world.spawn_entity({});
    CHECK(world.set_open_loop_plan(head, 0, segments));
    CHECK(world.set_open_loop_plan(pinned, 0, segments));
    CHECK(world.despawn_entity(head)); // a live plan must survive compaction of the preceding hole
    std::array<size_t, 4> plateau{};
    for (size_t i = 0; i < 100000; ++i) {
        const auto id = world.spawn_entity({});
        SimCommand command{.target = id};
        for (auto kind : {CommandKind::SetExternalThrust, CommandKind::SetExternalThrust,
                          CommandKind::SetClosedLoopGuidance, CommandKind::SetClosedLoopGuidance,
                          CommandKind::SetCoast}) {
            command.kind = kind;
            world.enqueue_command(command);
        }
        world.apply_pending_commands();
        CHECK(world.set_open_loop_plan(id, 0, std::span(segments).first(1 + i%9)));
        CHECK(world.set_open_loop_plan(id, 0, std::span(segments).first(1 + i%5)));
        if (i%3 != 0) {
            command.kind = i%3 == 1 ? CommandKind::SetExternalThrust : CommandKind::SetClosedLoopGuidance;
            world.enqueue_command(command);
            world.apply_pending_commands();
        }
        CHECK(world.despawn_entity(id));
        if (i%128 == 0) CHECK(world.step(0.125) == SimError::Ok);
        if (i == 512) plateau = world.controllers().capacities();
        if (i > 512) CHECK(world.controllers().capacities() == plateau);
    }
    const auto dense = world.entities().dense_slot(pinned);
    const auto eval = world.controllers().evaluate(world.entities().controller_kind[dense],
        world.entities().controller_slot[dense], 1, {}, {}, 6, 1, 10, 300, nullptr, {});
    CHECK(eval.active && eval.accel_m_s2.x == 1);
    CHECK(plateau[0] <= 2 && plateau[1] <= 2 && plateau[2] <= 4 && plateau[3] <= 64);
    std::printf("100000 cycles; capacities %zu/%zu/%zu slots, %zu segments\n",
                plateau[0], plateau[1], plateau[2], plateau[3]);
}

std::vector<uint64_t> run_parallel(uint32_t threads) {
    SimWorld world({.worker_threads = threads, .initial_capacity = 512});
    std::array<DynamicMassiveGravityField::Body,1> bodies{{{quintic(0), quintic(2), 3.986e14, 1}}};
    world.set_gravity_field(std::make_shared<DynamicMassiveGravityField>(0, 2, bodies));
    for (uint32_t i = 0; i < 512; ++i) {
        EntitySpawnDesc d;
        d.position_m = {7e6 + 11*i, 50.0*i, -23.0*i};
        d.velocity_m_s = {0, 7500, 0};
        d.fuel_mass_kg = 10;
        d.max_thrust_n = 20;
        const auto id = world.spawn_entity(d);
        if (i%3 == 0) world.enqueue_command({.kind = CommandKind::SetExternalThrust, .target = id,
                                             .external_thrust = {{0,1,0}, 0.5, 0}});
        if (i%5 == 0) world.enqueue_command({.kind = CommandKind::ApplyImpulse, .target = id,
                                             .vector_value = {1,0,0}});
    }
    std::vector<uint64_t> bits;
    auto add = [&](double value) { bits.push_back(std::bit_cast<uint64_t>(value)); };
    for (int tick = 0; tick < 6; ++tick) {
        CHECK(world.step(0.25) == SimError::Ok);
        for (const auto& event : world.events().items()) {
            bits.push_back(event.entity_a.raw());
            bits.push_back(static_cast<uint64_t>(event.kind));
            add(event.time_s); add(event.scalar_a); add(event.scalar_b);
        }
        const auto& e = world.entities();
        for (const auto* column : {&e.x,&e.y,&e.z,&e.vx,&e.vy,&e.vz,&e.ax,&e.ay,&e.az,
                                   &e.gx,&e.gy,&e.gz,&e.tx,&e.ty,&e.tz,&e.dt_s,&e.fuel_mass_kg})
            for (auto value : *column) add(value);
    }
    return bits;
}

void determinism() {
    const auto expected = run_parallel(1);
    CHECK(run_parallel(4) == expected && run_parallel(16) == expected);
}

void abi() {
    Cde2SimConfig config{};
    config.struct_size = sizeof(config);
    config.worker_threads = 4;
    config.initial_capacity = 16;
    const auto destroy = &cde2_sim_destroy;
    std::unique_ptr<Cde2SimWorld, decltype(destroy)> owned(cde2_sim_create(&config), destroy);
    auto* world = owned.get();
    CHECK(world);
    Cde2SpawnDesc desc{};
    desc.dry_mass_kg = 100; desc.fuel_mass_kg = 10; desc.isp_s = 300;
    desc.flags = kFlagActive | kFlagCollidable; desc.bounding_radius_m = 1;
    desc.x = 4; desc.vx = -1;
    const auto first = cde2_sim_spawn(world, &desc);
    desc.x = 0; desc.vx = 0;
    const auto second = cde2_sim_spawn(world, &desc);
    CHECK(first && second);
    CHECK(cde2_sim_set_mass(world, first, 0, 10) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_set_flags(world, 0, 0) == CDE2_SIM_NOT_FOUND);
    CHECK(cde2_sim_set_propulsion_limits(world, first, 5, 300) == 0);
    CHECK(cde2_sim_set_mass(world, first, 100, 5) == 0);
    CHECK(cde2_sim_set_coast(world, first) == 0);
    CHECK(cde2_sim_set_flags(world, first, desc.flags) == 0);
    CHECK(cde2_sim_apply_impulse(world, first, -1,0,0, 0,0) == 0);
    Cde2MassiveBody planet{};
    planet.radius_m = 0.25;
    CHECK(cde2_sim_set_dynamic_massive_gravity(world, 0, 2, &planet, 1, 0) == 0);
    CHECK(cde2_sim_step(world, 3, nullptr) == CDE2_SIM_OUT_OF_RANGE);
    Cde2SoAView view{};
    CHECK(cde2_sim_view_soa(world, &view) == 0 && view.revisions[0] == 1 && view.fuel_mass_kg[0] == 10);
    CHECK(cde2_sim_step(world, 2, nullptr) == 0);
    CHECK(cde2_sim_view_soa(world, &view) == 0 && view.revisions[0] == 6 && view.fuel_mass_kg[0] == 5);
    size_t count;
    CHECK(cde2_sim_get_events(world, nullptr, 0, &count) == 0 && count == 5);
    Cde2SimEvent events[5]{};
    CHECK(cde2_sim_get_events(world, events, 1, &count) == 0 && count == 5 && events[1].kind == 0);
    CHECK(cde2_sim_get_events(world, events, 5, &count) == 0);
    CHECK(events[1].kind == static_cast<uint16_t>(EventKind::ImpulseApplied) && events[1].entity_a == first);
    CHECK(events[3].kind == CDE2_EVENT_PROXIMITY_CONTACT && events[3].entity_a == second);
    CHECK(events[4].kind == CDE2_EVENT_PROXIMITY_CONTACT && events[4].entity_a == first);
    CHECK(cde2_sim_get_events(world, nullptr, 1, &count) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_query_proximity(world, 0, nullptr, 0, &count) == 0 && count == 3);
    Cde2ProximityHit hits[3]{};
    CHECK(cde2_sim_query_proximity(world, 0, hits, 3, &count) == 0);
    CHECK(hits[0].entity_a == second && hits[0].planet_index == 0);
    CHECK(hits[1].entity_a == first && hits[1].entity_b == second);
    CHECK(std::abs(hits[1].t_contact_s - 1) < 1e-10 && hits[1].rel_vel_m_s[0] == -2);
    CHECK(cde2_sim_set_dynamic_massive_gravity(world, 2, 3, &planet, 1, 0) == 0);
    const double times[]{2, 2.25, 2.5};
    double states[18]{}, fuel[3]{};
    Cde2PredictionRequest good{first, times, 3, states, 18, fuel, 3, 0, -1};
    std::array<Cde2PredictionRequest, 5> requests;
    requests.fill(good);
    double stale_states[18]{};
    requests[1].entity_id = 0;
    requests[1].out_states = stale_states;
    requests[1].out_fuel_kg = nullptr;
    requests[2].state_capacity_doubles = 17;
    requests[3].fuel_capacity = 2;
    requests[4].out_states = nullptr;
    CHECK(cde2_sim_predict_batch(world, requests.data(), requests.size()) == 0);
    CHECK(requests[0].status == 0 && requests[1].status == CDE2_SIM_NOT_FOUND);
    CHECK(requests[2].status == CDE2_SIM_OUT_OF_RANGE && requests[3].status == CDE2_SIM_OUT_OF_RANGE);
    CHECK(requests[4].status == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(std::abs(states[12] - (states[0]-1)) < 1e-10 && fuel[2] == 5 && cde2_sim_time(world) == 2);
    CHECK(cde2_sim_predict_batch(world, nullptr, 0) == 0);
    CHECK(cde2_sim_despawn(world, first) == 0 && cde2_sim_despawn(world, first) == CDE2_SIM_NOT_FOUND);
    CHECK(cde2_sim_query_proximity(world, 0, hits, 3, &count) == CDE2_SIM_OUT_OF_RANGE);
    Cde2SalvoArcQuery salvo{};
    Cde2SalvoEncounter enc{};
    CHECK(cde2_sim_query_salvos(world, &salvo, 1, &enc, 1, &count) == CDE2_SIM_OUT_OF_RANGE);
    CHECK(cde2_sim_query_salvos(world, &salvo, 1, nullptr, 1, &count) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_set_external_thrust(world, first, 1, 0, 0, 1, 0) == CDE2_SIM_NOT_FOUND);
    CHECK(cde2_sim_set_closed_loop_guidance(world, first, second, 1, 4, 1, 0) == CDE2_SIM_NOT_FOUND);
    CHECK(cde2_sim_set_external_thrust(world, second, nan, 0, 0, 1, 0) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_set_closed_loop_guidance(world, second, first, 99, 4, 1, 0) == CDE2_SIM_INVALID_ARGUMENT);
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    for (const auto& [name, run] : std::array<std::pair<std::string_view, void(*)()>, 6>{{
             {"rail", rail}, {"massive_window", massive_window}, {"controllers", controllers},
             {"entity_ids", entity_ids}, {"determinism", determinism}, {"abi", abi}}}) {
        if (argv[1] == name) { run(); return 0; }
    }
    return 2;
}
