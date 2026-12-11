#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string_view>
#include <vector>

#include "cde2_sim/abi.h"
#include "cde2_sim/world.h"

#define CHECK(expr)                                                                         \
    do {                                                                                    \
        if (!(expr)) {                                                                      \
            std::fprintf(stderr, "CHECK FAILED at %s:%d: %s\n", __FILE__, __LINE__, #expr); \
            std::exit(1);                                                                   \
        }                                                                                   \
    } while (0)

using namespace cde2::sim;

namespace {

void test_kepler_accuracy() {
    SimConfig cfg{};
    cfg.worker_threads = 2;
    cfg.abs_tol = 1e-8;
    cfg.rel_tol = 1e-11;
    SimWorld world(cfg);

    constexpr double kEarthMu = 3.986004418e14;
    constexpr double kRadius = 7.0e6; // ~622 km altitude LEO
    const double v_circ = std::sqrt(kEarthMu / kRadius);
    const double period = 2.0 * M_PI * std::sqrt(kRadius * kRadius * kRadius / kEarthMu);

    world.set_gravity_field(std::make_shared<AnalyticGravityField>(
        std::vector<AnalyticGravityField::Body>{{.pos_m = {0, 0, 0}, .mu_m3_s2 = kEarthMu, .radius_m = 6.371e6}}));

    EntitySpawnDesc craft{};
    craft.position_m = {kRadius, 0.0, 0.0};
    craft.velocity_m_s = {0.0, v_circ, 0.0};
    const EntityId id = world.spawn_entity(craft);

    const int steps = 500;
    const double dt = period / steps;
    for (int i = 0; i < steps; ++i) {
        const SimError err = world.step(dt);
        CHECK(err == SimError::Ok);
    }

    const uint32_t slot = world.entities().dense_slot(id);
    CHECK(slot != EntityTable::kInvalidSlot);
    const Vec3d p{world.entities().x[slot], world.entities().y[slot], world.entities().z[slot]};
    const Vec3d v{world.entities().vx[slot], world.entities().vy[slot], world.entities().vz[slot]};
    const double pos_err_m = (p - craft.position_m).norm();
    const double vel_err_m_s = (v - craft.velocity_m_s).norm();
    std::printf("[test] kepler 1-orbit (T=%.1fs): pos_err=%.6e m, vel_err=%.6e m/s\n",
                period, pos_err_m, vel_err_m_s);
    CHECK(pos_err_m < 1e-2);
    CHECK(vel_err_m_s < 1e-5);
}

void test_spawn_despawn_and_guidance_and_salvo() {
    SimConfig cfg{};
    cfg.worker_threads = 4;
    SimWorld world(cfg);

    constexpr double kEarthMu = 3.986004418e14;
    world.set_gravity_field(std::make_shared<AnalyticGravityField>(
        std::vector<AnalyticGravityField::Body>{{.pos_m = {0, 0, 0}, .mu_m3_s2 = kEarthMu, .radius_m = 6.371e6}}));

    const double r = 7.0e6;
    const double v = std::sqrt(kEarthMu / r);

    EntitySpawnDesc target_desc{};
    target_desc.position_m = {r, 0.0, 0.0};
    target_desc.velocity_m_s = {0.0, v, 0.0};
    target_desc.bounding_radius_m = 25.0;
    target_desc.faction_id = 2;
    const EntityId target = world.spawn_entity(target_desc);

    EntitySpawnDesc decoy = target_desc;
    decoy.position_m = {r, 50000.0, 0.0};
    const EntityId doomed = world.spawn_entity(decoy);

    EntitySpawnDesc missile_desc{};
    missile_desc.position_m = {r + 1000.0, -5000.0, 0.0};
    missile_desc.velocity_m_s = {0.0, v + 500.0, 0.0};
    missile_desc.dry_mass_kg = 200.0;
    missile_desc.fuel_mass_kg = 300.0;
    missile_desc.max_thrust_n = 25000.0;
    missile_desc.isp_s = 320.0;
    missile_desc.faction_id = 1;
    const EntityId missile = world.spawn_entity(missile_desc);

    // Despawn middle entity -> swap-and-pop must preserve target & missile IDs and reject stale ID!
    CHECK(world.despawn_entity(doomed));
    CHECK(!world.despawn_entity(doomed));
    CHECK(!world.entities().alive(doomed));
    CHECK(world.entities().alive(target));
    CHECK(world.entities().alive(missile));

    SimCommand guide{};
    guide.kind = CommandKind::SetClosedLoopGuidance;
    guide.target = missile;
    guide.guidance.target = target;
    guide.guidance.law = GuidanceLaw::ProportionalNav;
    guide.guidance.nav_gain = 4.0;
    guide.guidance.max_throttle = 1.0;
    world.enqueue_command(guide);

    const double initial_fuel = world.entities().fuel_mass_kg[world.entities().dense_slot(missile)];
    for (int i = 0; i < 8; ++i) {
        CHECK(world.step(0.5) == SimError::Ok);
    }
    const uint32_t mslot = world.entities().dense_slot(missile);
    CHECK(world.entities().fuel_mass_kg[mslot] < initial_fuel);

    // Query a probabilistic salvo sweeping right across the target's tick segment.
    const uint32_t tslot = world.entities().dense_slot(target);
    const Vec3d tp0{world.entities().prev_x[tslot], world.entities().prev_y[tslot], world.entities().prev_z[tslot]};
    const Vec3d tp1{world.entities().x[tslot], world.entities().y[tslot], world.entities().z[tslot]};
    const Vec3d mid = (tp0 + tp1) * 0.5;
    SalvoArcQuery salvo{};
    salvo.salvo_id = 77;
    salvo.source_faction = 1;
    salvo.target_faction_mask = 1u << 2;
    salvo.start_pos_m = mid + Vec3d{-1000.0, 0.0, 0.0};
    salvo.end_pos_m = mid + Vec3d{1000.0, 0.0, 0.0};
    salvo.start_dispersion_radius_m = 50.0;
    salvo.end_dispersion_radius_m = 80.0;

    std::vector<SalvoEncounter> encounters;
    world.query_salvos(&salvo, 1, encounters);
    CHECK(encounters.size() == 1);
    CHECK(encounters[0].salvo_id == 77);
    CHECK(encounters[0].target == target);
    CHECK(encounters[0].miss_distance_m <= encounters[0].cone_radius_m + encounters[0].target_radius_m);

    // Concurrent multi-entity trajectory prediction batch (zero pickle/spawn!)
    const double times[5] = {world.time_s() + 10.0, world.time_s() + 20.0, world.time_s() + 30.0,
                             world.time_s() + 40.0, world.time_s() + 50.0};
    double out_a[30]{}, out_b[30]{};
    PredictionRequest reqs[2]{};
    reqs[0] = {.entity = target, .sample_times_s = times, .sample_count = 5, .out_states_xyz_vxyz = out_a};
    reqs[1] = {.entity = missile, .sample_times_s = times, .sample_count = 5, .out_states_xyz_vxyz = out_b};
    world.predict_batch(reqs, 2);
    CHECK(reqs[0].status == SimError::Ok && reqs[1].status == SimError::Ok);

    std::printf("[test] spawn/despawn, ProNav guidance (fuel %.1f->%.1f kg), salvo CPA (miss=%.2f m), predict_batch OK\n",
                initial_fuel, world.entities().fuel_mass_kg[mslot], encounters[0].miss_distance_m);
}

void test_c_abi_smoke() {
    Cde2SimConfig cfg{};
    cfg.struct_size = sizeof(Cde2SimConfig);
    cfg.worker_threads = 4;
    cfg.initial_capacity = 128;
    Cde2SimWorld* w = cde2_sim_create(&cfg);
    CHECK(w != nullptr);
    CHECK(cde2_sim_abi_version() == kSimCoreAbiVersion);

    Cde2GravitySourceDesc earth{};
    earth.mu_m3_s2 = 3.986004418e14;
    earth.radius_m = 6.371e6;
    CHECK(cde2_sim_set_analytic_gravity(w, &earth, 1, 0.0) == 0);

    Cde2SpawnDesc s{};
    s.x = 7.0e6;
    s.vy = std::sqrt(earth.mu_m3_s2 / s.x);
    s.qw = 1.0;
    s.bounding_radius_m = 10.0;
    s.dry_mass_kg = 1000.0;
    s.fuel_mass_kg = 500.0;
    s.max_thrust_n = 10000.0;
    s.isp_s = 350.0;
    s.flags = kFlagActive | kFlagManeuverable | kFlagCollidable | kFlagTargetable;
    const uint64_t eid = cde2_sim_spawn(w, &s);
    CHECK(eid != 0);
    CHECK(cde2_sim_set_external_thrust(w, eid, 0.0, 1.0, 0.0, 1.0, 10.0) == 0);

    Cde2StepStats st{};
    CHECK(cde2_sim_step(w, 0.25, &st) == 0);
    CHECK(st.active_entities == 1);

    Cde2SoAView view{};
    CHECK(cde2_sim_view_soa(w, &view) == 0);
    CHECK(view.count == 1 && view.entity_ids[0] == eid);

    double packed[6]{};
    CHECK(cde2_sim_pack_kinematics(w, nullptr, 1, 1e-3, packed, 6) == 0);
    CHECK(std::isfinite(packed[0]) && packed[0] > 6000.0);

    cde2_sim_destroy(w);
    std::printf("[test] C ABI smoke OK\n");
}

void benchmark_10k_maneuvering(uint32_t threads, size_t entity_count, size_t grav_sources, bool mixed,
                               bool orbital = false, IntegratorKind method = IntegratorKind::Dopri54) {
    SimConfig cfg{};
    cfg.worker_threads = threads;
    cfg.integrator = method;
    cfg.chunk_size = 64;
    cfg.initial_capacity = static_cast<uint32_t>(entity_count + 64);
    SimWorld world(cfg);

    // Build realistic multi-body solar-system-like gravity sources (Earth + Moon + 30 moons/planets).
    std::vector<AnalyticGravityField::Body> bodies;
    bodies.reserve(grav_sources);
    bodies.push_back({.pos_m = {0, 0, 0}, .mu_m3_s2 = 3.986004418e14, .radius_m = 6.371e6});
    for (size_t s = 1; s < grav_sources; ++s) {
        const double r_orb = 3.84e8 * (0.5 + 0.3 * static_cast<double>(s));
        bodies.push_back({
            .mu_m3_s2 = 4.9048695e12 / static_cast<double>(s),
            .radius_m = 1.737e6 / std::sqrt(static_cast<double>(s)),
            .orbit_radius_m = r_orb,
            .angular_rate_rad_s = 2.66e-6 / static_cast<double>(s),
            .initial_phase_rad = 0.5 * static_cast<double>(s),
        });
    }
    world.set_gravity_field(std::make_shared<AnalyticGravityField>(std::move(bodies)));

    // Spawn 200 capital targets + remaining 9,800 maneuvering missiles/drones/ships!
    std::vector<EntityId> targets;
    targets.reserve(200);
    const double mu = 3.986004418e14;
    for (size_t i = 0; i < entity_count; ++i) {
        const double angle = (2.0 * M_PI * static_cast<double>(i)) / static_cast<double>(entity_count);
        const double alt = 7.0e6 + 5.0e5 * static_cast<double>(i % 20);
        const double speed = std::sqrt(mu / alt);
        EntitySpawnDesc d{};
        d.position_m = {alt * std::cos(angle), alt * std::sin(angle), 1.0e4 * static_cast<double>(int(i % 11) - 5)};
        d.velocity_m_s = {-speed * std::sin(angle), speed * std::cos(angle), 0.0};
        d.bounding_radius_m = (i < 200) ? 40.0 : 5.0;
        d.dry_mass_kg = (i < 200) ? 50000.0 : 500.0;
        d.fuel_mass_kg = (i < 200) ? 20000.0 : 600.0;
        d.max_thrust_n = (i < 200) ? 2.0e5 : 1.5e4;
        d.isp_s = 400.0;
        d.faction_id = (i < 200) ? 2u : 1u;
        const EntityId id = world.spawn_entity(d);
        if (orbital) {
            if (i < 200) targets.push_back(id);
            if (i >= entity_count * 2 / 5) {
                SimCommand burn{.kind=CommandKind::SetExternalThrust, .target=id};
                burn.external_thrust = {{-std::sin(angle), std::cos(angle), 0.1}, 0.5, 3600.0};
                world.enqueue_command(burn);
            }
            continue;
        }
        if (i < 200) {
            targets.push_back(id);
            if (mixed) continue;
            SimCommand burn{};
            burn.kind = CommandKind::SetExternalThrust;
            burn.target = id;
            burn.external_thrust = {{-std::sin(angle), std::cos(angle), 0.1}, 0.5, 3600.0};
            world.enqueue_command(burn);
        } else if (!mixed || i >= entity_count * 2 / 5) {
            // 9,800 active closed-loop ProNav maneuvering craft/missiles!
            SimCommand guide{};
            guide.kind = CommandKind::SetClosedLoopGuidance;
            guide.target = id;
            guide.guidance.target = targets[i % targets.size()];
            guide.guidance.law = GuidanceLaw::ProportionalNav;
            guide.guidance.nav_gain = 4.0;
            guide.guidance.max_throttle = 1.0;
            world.enqueue_command(guide);
        }
    }

    // Warmup tick (applies initial commands)
    StepStats warm{};
    CHECK(world.step(0.25, &warm) == SimError::Ok);

    constexpr int kTicks = 20;
    std::vector<double> step_ms;
    std::vector<double> spatial_ms;
    uint64_t total_substeps = 0;
    uint64_t total_fevals = 0;
    for (int t = 0; t < kTicks; ++t) {
        StepStats st{};
        CHECK(world.step(0.25, &st) == SimError::Ok);
        step_ms.push_back(static_cast<double>(st.step_wall_ns) / 1e6);
        spatial_ms.push_back(static_cast<double>(st.spatial_build_ns) / 1e6);
        total_substeps += st.total_substeps;
        total_fevals += st.force_evaluations;
    }

    // Also benchmark 256 probabilistic salvos queried against all 10,000 entities!
    std::vector<SalvoArcQuery> salvos(256);
    for (size_t s = 0; s < salvos.size(); ++s) {
        const uint32_t tslot = world.entities().dense_slot(targets[s % targets.size()]);
        const Vec3d tp{world.entities().x[tslot], world.entities().y[tslot], world.entities().z[tslot]};
        salvos[s] = SalvoArcQuery{
            .salvo_id = static_cast<uint32_t>(s + 1),
            .source_faction = 1,
            .target_faction_mask = 1u << 2,
            .start_pos_m = tp + Vec3d{-1500.0, -500.0, 0.0},
            .end_pos_m = tp + Vec3d{1500.0, 500.0, 0.0},
            .start_dispersion_radius_m = 40.0,
            .end_dispersion_radius_m = 60.0,
        };
    }
    std::vector<SalvoEncounter> encounters;
    const auto q0 = std::chrono::steady_clock::now();
    world.query_salvos(salvos.data(), salvos.size(), encounters);
    const double salvo_ms =
        std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - q0).count();

    std::sort(step_ms.begin(), step_ms.end());
    std::sort(spatial_ms.begin(), spatial_ms.end());
    const double p50 = step_ms[step_ms.size() / 2];
    const double p95 = step_ms[(step_ms.size() * 95) / 100];
    const double sp50 = spatial_ms[spatial_ms.size() / 2];
    std::printf(
        "[bench] entities=%zu grav=%zu threads=%u | step P50=%.3f ms P95=%.3f ms (spatial=%.3f ms) | salvo_256=%.3f ms (hits=%zu) | substeps/tick=%llu fevals/tick=%llu\n",
        entity_count, grav_sources, world.worker_threads(),
        p50, p95, sp50, salvo_ms, encounters.size(),
        static_cast<unsigned long long>(total_substeps / kTicks),
        static_cast<unsigned long long>(total_fevals / kTicks));
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string_view(argv[1]) == "--orbital") {
        for (auto method : {IntegratorKind::Dopri54, IntegratorKind::Dop853}) {
            std::printf("[bench] 60%% prescribed thrust / 40%% coast, %s\n",
                        method == IntegratorKind::Dop853 ? "DOP853" : "DOPRI54");
            benchmark_10k_maneuvering(16, 10000, 32, true, true, method);
        }
        return 0;
    }
    const bool mixed = argc == 2 && std::string_view(argv[1]) == "--mixed-coast";
    if (argc != 1 && !mixed) return 2;
    std::printf("[bench] workload=%s\n", mixed ? "60% maneuvering / 40% coast" : "original controllers");
    test_kepler_accuracy();
    test_spawn_despawn_and_guidance_and_salvo();
    test_c_abi_smoke();
    for (uint32_t threads : {1u, 4u, 8u, 16u}) {
        benchmark_10k_maneuvering(threads, 10000, 32, mixed);
    }
    return 0;
}
