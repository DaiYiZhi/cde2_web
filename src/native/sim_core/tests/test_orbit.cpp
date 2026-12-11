#include "cde2_sim/abi.h"
#include "cde2_sim/world.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string_view>

using namespace cde2::sim;
#define CHECK(expr) do { if (!(expr)) { std::fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #expr); std::exit(1); } } while (false)

namespace {
struct CountedGravity final : GravityField {
    mutable std::atomic<unsigned> samples{0};
    uint32_t source_count() const noexcept override { return 1; }
    bool sample_sources(double, GravitySourcesSoA& out) const noexcept override {
        ++samples;
        out.count = 1; out.mu[0] = 1;
        return true;
    }
    bool sample_body(double, uint32_t i, Vec3d& p, Vec3d& v) const noexcept override {
        p = v = {}; return i == 0;
    }
};

void dop853() {
    using Row = std::array<double, 6>;
    std::vector<Row> baseline;
    for (uint32_t threads : {1u, 4u, 16u}) {
        SimWorld w({.worker_threads=threads, .initial_capacity=160, .integrator=IntegratorKind::Dop853,
                    .abs_tol=1e-7, .rel_tol=1e-7, .max_substeps_per_tick=1});
        auto field = std::make_shared<CountedGravity>();
        w.set_gravity_field(field);
        for (int i = 0; i < 137; ++i) {
            w.spawn_entity({.position_m={1 + i*.001, 0, 0}, .velocity_m_s={0, 1, 0}});
            w.entities_mut().dt_s[i] = 0.4;
        }
        // 400 interior and endpoint samples cost one RK step plus three dense stages.
        std::array<double, 400> times;
        std::array<double, 2400> dense;
        for (size_t i = 0; i < times.size(); ++i) times[i] = (i + 1) * .001;
        PredictionRequest req{.entity=w.entities().dense_entity[0], .sample_times_s=times.data(),
                              .sample_count=times.size(), .out_states_xyz_vxyz=dense.data()};
        w.predict_batch(&req, 1);
        CHECK(req.status == SimError::Ok && field->samples == 16);
        for (size_t i = 0; i < times.size(); ++i) {
            CHECK(std::abs(dense[6*i] - std::cos(times[i])) < 2e-8);
            CHECK(std::abs(dense[6*i+4] - std::cos(times[i])) < 2e-8);
        }
        field->samples = 0;
        StepStats stats;
        CHECK(w.step(.4, &stats) == SimError::Ok);
        CHECK(field->samples == 14 && stats.total_substeps == 137 && stats.force_evaluations == 13*137);
        const auto& e = w.entities();
        CHECK(std::abs(e.x[0] - dense[dense.size()-6]) < 1e-14);
        std::vector<Row> actual;
        for (size_t i = 0; i < e.count(); ++i) actual.push_back({e.x[i],e.y[i],e.z[i],e.vx[i],e.vy[i],e.vz[i]});
        if (baseline.empty()) baseline = actual;
        else CHECK(std::memcmp(baseline.data(), actual.data(), actual.size()*sizeof(Row)) == 0);
    }
}

void maneuver() {
    // The original native constant-segment entry point uses the same impulse and fuel semantics.
    SimWorld direct({.worker_threads=1, .initial_capacity=1});
    auto craft = direct.spawn_entity({.dry_mass_kg=100, .fuel_mass_kg=20});
    const OpenLoopSegment kick{.delta_v_m_s=1.5, .is_impulse=1};
    CHECK(direct.set_open_loop_plan(craft, 0, std::span(&kick, 1)));
    CHECK(direct.step(1) == SimError::Ok && direct.step(1) == SimError::Ok);
    CHECK(direct.entities().vx[0] == 1.5 && direct.entities().fuel_mass_kg[0] < 20);

    // A failure in the legacy half of a mixed tick cannot publish an earlier accepted lane.
    SimWorld mixed({.worker_threads=1, .chunk_size=1, .initial_capacity=3});
    mixed.set_gravity_field(std::make_shared<CountedGravity>());
    const auto planned = mixed.spawn_entity({.position_m={10,0,0}, .fuel_mass_kg=10});
    CHECK(mixed.set_open_loop_plan(planned, .125, std::span(&kick, 1)));
    mixed.spawn_entity({.position_m={3,0,0}});
    const auto singular = mixed.spawn_entity({.position_m={0,0,0}});
    CHECK(mixed.step(.125) == SimError::NonFiniteState);
    CHECK(mixed.time_s() == 0 && mixed.entities().vx[1] == 0 && mixed.entities().x[1] == 3);
    CHECK(mixed.entities().dt_s[1] == .125 && mixed.entities().fuel_mass_kg[0] == 10);
    CHECK(mixed.despawn_entity(singular));
    CHECK(mixed.step(.125) == SimError::Ok && mixed.entities().vx[1] < 0 && mixed.entities().vx[0] > 1);

    Cde2SimConfig config{};
    config.struct_size = sizeof(config); config.worker_threads = 2; config.initial_capacity = 4; config.integrator_kind = 1;
    auto* w = cde2_sim_create(&config);
    CHECK(w);
    Cde2SpawnDesc ship{};
    ship.flags = kFlagActive | kFlagManeuverable;
    ship.dry_mass_kg = 100; ship.fuel_mass_kg = 20; ship.max_thrust_n = 10;
    auto id = cde2_sim_spawn(w, &ship);
    std::array<Cde2PlanSegment, 65> nodes{};
    for (size_t i = 0; i < nodes.size(); ++i) {
        nodes[i].isp = 300; nodes[i].start = i; nodes[i].dv = .1; nodes[i].vector[0] = 1;
    }
    Cde2ManeuverPlan plan{nodes.data(), nodes.size(), nullptr, 0, nullptr, 0};
    const double times[] = {0, 32, 64, 65};
    double states[24], fuel[4];
    Cde2PredictionRequest req{id, times, 4, states, 24, fuel, 4, 0, -1};
    uint64_t token = 0;
    nodes[0].vector[0] = 0;
    CHECK(cde2_sim_preview_plan(w, &plan, 0, &req, &token) == CDE2_SIM_INVALID_ARGUMENT && !token);
    nodes[0].vector[0] = 1;
    CHECK(cde2_sim_preview_plan(w, &plan, 0, &req, &token) == 0 && token);
    CHECK(cde2_sim_commit_plan(w, id, token) == 0);
    CHECK(cde2_sim_step(w, 65, nullptr) == 0);
    Cde2SoAView view;
    CHECK(cde2_sim_view_soa(w, &view) == 0 && std::abs(view.vx[0]-6.5) < 1e-13);
    CHECK(view.fuel_mass_kg[0] == fuel[3] && view.vx[0] == states[21] && view.revisions[0] == 2);
    Cde2SimEvent events[70];
    size_t count = 0;
    CHECK(cde2_sim_get_events(w, events, 70, &count) == 0);
    CHECK(std::count_if(events, events+count, [](const auto& e) { return e.kind == CDE2_EVENT_IMPULSE_APPLIED; }) == 65);
    CHECK(cde2_sim_step(w, .25, nullptr) == 0 && cde2_sim_get_events(w, events, 70, &count) == 0 && count == 0);
    cde2_sim_destroy(w);
}

void guidance() {
    constexpr double kEarthMu = 3.986004418e14;
    constexpr double r0 = 7.0e6;
    const double v0 = std::sqrt(kEarthMu / r0);

    // 1. ZeroEffortMiss intercepts a target in LEO with curved gravity-gradient lead.
    {
        SimWorld w({.worker_threads = 4, .initial_capacity = 16});
        w.set_gravity_field(std::make_shared<AnalyticGravityField>(
            std::vector<AnalyticGravityField::Body>{{.pos_m = {0, 0, 0}, .mu_m3_s2 = kEarthMu, .radius_m = 6.371e6}}));
        const auto target = w.spawn_entity({.position_m = {r0, 0, 0}, .velocity_m_s = {0, v0, 0}, .bounding_radius_m = 20});
        const auto interceptor = w.spawn_entity({
            .position_m = {r0 + 2500.0, -4000.0, 500.0},
            .velocity_m_s = {0, v0 + 180.0, 0},
            .dry_mass_kg = 200.0, .fuel_mass_kg = 400.0, .max_thrust_n = 30000.0, .isp_s = 350.0,
        });
        SimCommand cmd{.kind = CommandKind::SetClosedLoopGuidance, .target = interceptor};
        cmd.guidance = {.target = target, .law = GuidanceLaw::ZeroEffortMiss, .nav_gain = 3.5, .max_throttle = 1.0, .cutoff_range_m = 20.0};
        w.enqueue_command(cmd);

        double min_dist = 1e30;
        for (int step = 0; step < 120; ++step) {
            CHECK(w.step(0.25) == SimError::Ok);
            const auto& e = w.entities();
            const uint32_t ts = e.dense_slot(target), is = e.dense_slot(interceptor);
            const Vec3d rel0{e.prev_x[ts] - e.prev_x[is], e.prev_y[ts] - e.prev_y[is], e.prev_z[ts] - e.prev_z[is]};
            const Vec3d rel1{e.x[ts] - e.x[is], e.y[ts] - e.y[is], e.z[ts] - e.z[is]};
            const auto cpa = swept_sphere_cpa_fp64(rel0, rel1, 20.0);
            min_dist = std::min(min_dist, std::sqrt(cpa.min_dist_sq));
        }
        CHECK(min_dist < 5.0);
    }

    // 2. BrakeToTarget nulls relative velocity and holds against orbital gravity gradient (g_target - g_self).
    {
        SimWorld w({.worker_threads = 4, .initial_capacity = 16});
        w.set_gravity_field(std::make_shared<AnalyticGravityField>(
            std::vector<AnalyticGravityField::Body>{{.pos_m = {0, 0, 0}, .mu_m3_s2 = kEarthMu, .radius_m = 6.371e6}}));
        const auto target = w.spawn_entity({.position_m = {r0, 0, 0}, .velocity_m_s = {0, v0, 0}});
        // 50 km radial offset => strong orbital gravity gradient (~0.11 m/s^2) plus 40 m/s initial relative velocity.
        const auto chaser = w.spawn_entity({
            .position_m = {r0 + 50000.0, 0, 0},
            .velocity_m_s = {25.0, v0 - 30.0, 10.0},
            .dry_mass_kg = 1000.0, .fuel_mass_kg = 500.0, .max_thrust_n = 15000.0, .isp_s = 400.0,
        });
        SimCommand cmd{.kind = CommandKind::SetClosedLoopGuidance, .target = chaser};
        cmd.guidance = {.target = target, .law = GuidanceLaw::BrakeToTarget, .nav_gain = 3.0, .max_throttle = 1.0};
        w.enqueue_command(cmd);

        for (int step = 0; step < 80; ++step) {
            CHECK(w.step(0.25) == SimError::Ok);
        }
        const auto& e = w.entities();
        const uint32_t ts = e.dense_slot(target), cs = e.dense_slot(chaser);
        const Vec3d dv{e.vx[ts] - e.vx[cs], e.vy[ts] - e.vy[cs], e.vz[ts] - e.vz[cs]};
        // Without gravity-gradient compensation, tidal accel (~0.11 m/s^2) creates sustained steady-state drift;
        // with compensation, relative velocity decays smoothly to well below 1e-2 m/s!
        CHECK(dv.norm() < 1e-2);
    }
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    if (std::string_view(argv[1]) == "dop853") dop853();
    else if (std::string_view(argv[1]) == "maneuver") maneuver();
    else if (std::string_view(argv[1]) == "guidance") guidance();
    else return 2;
}
