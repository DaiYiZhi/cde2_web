#include "cde2_sim/world.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <numbers>

using namespace cde2::sim;
#define CHECK(expr) do { if (!(expr)) { std::fprintf(stderr, "line %d: %s\n", __LINE__, #expr); std::exit(1); } } while(false)

namespace {
constexpr double mu = 3.986004418e14, tau = 2*std::numbers::pi;
struct Track {
    std::array<double,512> times{}, fuel{};
    std::array<double,512*6> states{};
    Cde2AdaptivePredictionRequest request(EntityId id, double horizon) {
        Cde2AdaptivePredictionRequest r{};
        r.entity_id = id.raw(); r.max_horizon_s = horizon; r.max_turns = 1;
        r.out_times_s = times.data(); r.out_states = states.data(); r.out_fuel_kg = fuel.data();
        r.capacity = times.size();
        return r;
    }
    Vec3d vector(size_t i, size_t col = 0) const {
        const double* row = states.data()+i*6+col;
        return {row[0],row[1],row[2]};
    }
};

Vec3d ellipse(double a, double e, double mean) {
    // Independent Kepler oracle; monotone bisection also covers the fast periapsis.
    double lo = mean-e, hi = mean+e;
    for (int i = 0; i < 58; ++i) {
        const double E = (lo+hi)/2;
        if (E-e*std::sin(E) < mean) lo = E; else hi = E;
    }
    const double E = (lo+hi)/2;
    return {a*(std::cos(E)-e), a*std::sqrt(1-e*e)*std::sin(E), 0};
}

void orbit(double e, IntegratorKind method, bool moving = false, bool hermite = false) {
    SimWorld w({.worker_threads=1, .initial_capacity=2, .integrator=method, .rel_tol=1e-11});
    AnalyticGravityField::Body earth{.mu_m3_s2=mu};
    if (moving) { earth.pos_m = {1e10,0,0}; earth.vel_m_s = {0, 30000, 0}; }
    w.set_gravity_field(std::make_shared<AnalyticGravityField>(std::vector{earth}));
    const double rp = e == 0 ? 6.6e6 : 6.8e6, a = rp/(1-e), speed = std::sqrt(mu*(1+e)/rp);
    auto id = w.spawn_entity({.position_m=earth.pos_m + Vec3d{rp,0,0}, .velocity_m_s=earth.vel_m_s + Vec3d{0,speed,0}});
    Track track;
    const double period = e < 1 ? tau*std::sqrt(a*a*a/mu) : 0;
    auto r = track.request(id, e > 1 ? 7200 : std::max(86400.,period*1.05));
    r.sampling_mode = hermite;
    if (e > 1) r.max_turns = 1.25;
    w.predict_adaptive_batch(&r,1);
    CHECK(r.status == 0 && !r.truncated && r.out_count >= 2);
    const double end = track.times[r.out_count-1];
    if (e > 1) {
        CHECK(end == 7200 && r.out_swept_rad < tau);
        const double axis = -a;
        for (size_t i=1; i<r.out_count; ++i) {
            const double mean = .5*(track.times[i-1]+track.times[i])*std::sqrt(mu/(axis*axis*axis));
            double F = std::asinh(mean/e);
            for (int k=0; k<10; ++k) F -= (e*std::sinh(F)-F-mean)/(e*std::cosh(F)-1);
            const Vec3d expected{axis*(e-std::cosh(F)),axis*std::sqrt(e*e-1)*std::sinh(F),0};
            CHECK(((track.vector(i-1)+track.vector(i))*.5-expected).norm() <= 6e-4*expected.norm());
        }
        return;
    }
    CHECK(std::abs(end/period-1) < .01 && std::abs(r.out_swept_rad-tau) < 1e-9);
    size_t near = 0, far = 0;
    double near_dt = 0, far_dt = 0, worst = 0, worst_angle = 0;
    for (size_t i = 1; i < r.out_count; ++i) {
        const double t0 = track.times[i-1], t1 = track.times[i], dt = t1-t0;
        CHECK(dt > 0);
        const auto p0 = track.vector(i-1)-earth.pos_m-earth.vel_m_s*t0;
        const auto p1 = track.vector(i)-earth.pos_m-earth.vel_m_s*t1;
        const auto v0 = track.vector(i-1,3)-earth.vel_m_s, v1 = track.vector(i,3)-earth.vel_m_s;
        worst_angle = std::max({worst_angle,std::atan2(p0.cross(p1).norm(),p0.dot(p1)),
            std::atan2(v0.cross(v1).norm(),v0.dot(v1))});
        const auto exact = ellipse(a,e,tau*(t0+t1)*.5/period);
        const Vec3d middle = (p0+p1)*.5 + (hermite ? (v0-v1)*(dt/8) : Vec3d{});
        worst = std::max(worst, (middle-exact).norm()/exact.norm());
        const double anomaly = std::abs(std::atan2(exact.y,exact.x));
        if (anomaly < tau/12) { ++near; near_dt += dt; }
        if (anomaly > 5*tau/12) { ++far; far_dt += dt; }
    }
    const double density = near*far_dt/(far*near_dt);
    std::printf("e=%.2f method=%u moving=%d hermite=%d count=%zu end_s=%.6f angle=%.8f midpoint/R=%.9g near/far=%.3f\n",
        e, unsigned(method), moving, hermite, r.out_count, end, worst_angle, worst, density);
    if (hermite) {
        CHECK(worst <= 1e-4 && worst_angle <= .451);
        CHECK(r.out_count >= 16 && r.out_count <= 64);
        return;
    }
    CHECK(worst <= 6e-4 && worst_angle <= .065);
    if (e == 0) CHECK(r.out_count >= 80 && r.out_count <= 180);
    else CHECK(r.out_count <= 220 && density > 50);
    r.capacity = 5;
    w.predict_adaptive_batch(&r,1);
    CHECK(!r.status && r.truncated && r.out_count == 5 && track.times[4] < period);
    r.capacity = 512; r.max_turns = .1; r.min_horizon_s = period/3;
    w.predict_adaptive_batch(&r,1);
    CHECK(!r.status && !r.truncated && track.times[r.out_count-1] == r.min_horizon_s);
}

void boundaries() {
    SimWorld w({.worker_threads=1, .initial_capacity=2});
    const auto id = w.spawn_entity({.velocity_m_s={1,0,0}, .dry_mass_kg=100, .fuel_mass_kg=10, .max_thrust_n=100});
    std::array<OpenLoopSegment,2> plan{{{.start_s=5, .duration_s=2, .thrust_n=10},
                                       {.start_s=9, .delta_v_m_s=2, .is_impulse=1, .direction={0,1,0}}}};
    CHECK(w.set_open_loop_plan(id, 0,plan));
    Track track;
    for (unsigned mode : {0,1}) {
        auto r = track.request(id,20);
        r.sampling_mode = mode;
        w.predict_adaptive_batch(&r,1);
        CHECK(!r.status && !r.truncated && w.time_s() == 0);
        const auto end = track.times.begin()+r.out_count;
        for (double t : {0.,5.,7.,9.,20.}) CHECK(std::find(track.times.begin(),end,t) != end);
        auto at = std::find(track.times.begin(),end,9.) - track.times.begin();
        CHECK(std::count(track.times.begin(),end,9.) == 1+mode);
        if (mode) {
            CHECK(track.vector(at,3).y == 0 && track.vector(at+1,3).y == 2);
            CHECK((track.vector(at+1)-track.vector(at)).norm_sq() == 0 && track.fuel[at+1] < track.fuel[at]);
        }
    }
    w.set_gravity_field(std::make_shared<AnalyticGravityField>(std::vector<AnalyticGravityField::Body>{
        {.pos_m={-5,0,0},.mu_m3_s2=1e-18}, {.pos_m={5,0,0},.mu_m3_s2=1e-18}}));
    auto flyby = w.spawn_entity({.position_m={-10,3,0},.velocity_m_s={1,0,0}});
    auto r = track.request(flyby,20);
    w.predict_adaptive_batch(&r,1);
    CHECK(!r.status && !r.truncated);
    CHECK(std::any_of(track.times.begin(),track.times.begin()+r.out_count,[](double t){return std::abs(t-10)<1e-9;}));
}

void determinism() {
    std::vector<Track> baseline(32);
    std::array<Cde2AdaptivePredictionRequest,32> previous{};
    for (unsigned threads : {1,16}) {
        SimWorld w({.worker_threads=threads,.initial_capacity=32,.integrator=IntegratorKind::Dop853});
        w.set_gravity_field(std::make_shared<AnalyticGravityField>(
            std::vector<AnalyticGravityField::Body>{{.mu_m3_s2=mu}}));
        std::vector<Track> tracks(32);
        std::array<Cde2AdaptivePredictionRequest,32> req;
        for (size_t i=0; i<req.size(); ++i) {
            const double r = 6.6e6+i*1e5;
            auto id = w.spawn_entity({.position_m={r,0,0}, .velocity_m_s={0,std::sqrt(mu*(1+.01*i)/r),0}});
            req[i] = tracks[i].request(id,50000);
        }
        w.predict_adaptive_batch(req.data(),req.size());
        for (size_t i=0; i<req.size(); ++i) {
            const auto& r = req[i];
            CHECK(!r.status && !r.truncated);
            if (threads == 1) { baseline[i] = tracks[i]; previous[i] = r; continue; }
            CHECK(previous[i].out_count == r.out_count && previous[i].out_swept_rad == r.out_swept_rad);
            CHECK(std::memcmp(baseline[i].states.data(),r.out_states,r.out_count*6*sizeof(double)) == 0);
            CHECK(std::memcmp(baseline[i].times.data(),r.out_times_s,r.out_count*sizeof(double)) == 0);
            CHECK(std::memcmp(baseline[i].fuel.data(),r.out_fuel_kg,r.out_count*sizeof(double)) == 0);
        }
    }
}

void abi_and_budgets() {
    Cde2SimConfig config{};
    config.struct_size = sizeof(config); config.initial_capacity = 2; config.worker_threads = 2;
    config.max_dt_s = .01;
    auto* world = cde2_sim_create(&config);
    CHECK(world && cde2_sim_abi_version() == 1);
    Cde2SpawnDesc ship{};
    ship.flags = kFlagActive | kFlagManeuverable;
    ship.dry_mass_kg = 100; ship.fuel_mass_kg = 1; ship.max_thrust_n = 20; ship.isp_s = 5;
    const auto id = EntityId::from_raw(cde2_sim_spawn(world,&ship));
    Track track;
    auto valid = track.request(id,1000);
    valid.out_fuel_kg = nullptr;
    auto invalid = valid;
    invalid.out_times_s = nullptr;
    std::array requests{valid,invalid};
    CHECK(cde2_sim_predict_adaptive_batch(nullptr,nullptr,0) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_predict_adaptive_batch(world,nullptr,1) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(cde2_sim_predict_adaptive_batch(world,requests.data(),requests.size()) == CDE2_SIM_INVALID_ARGUMENT);
    CHECK(requests[1].status == CDE2_SIM_INVALID_ARGUMENT && !requests[1].out_count);
    CHECK(!requests[0].status && requests[0].truncated && requests[0].out_count == 2);
    CHECK(track.times[1] > 190 && track.times[1] <= 201);
    invalid = valid; invalid.capacity = 1;
    CHECK(cde2_sim_predict_adaptive_batch(world,&invalid,1) == CDE2_SIM_INVALID_ARGUMENT);
    const double end = 10;
    CHECK(!cde2_sim_set_external_thrust(world,id.raw(),1,0,0,1,end));
    CHECK(!cde2_sim_apply_pending_commands(world));
    auto burn = track.request(id,end);
    burn.sampling_mode = 1;
    CHECK(!cde2_sim_predict_adaptive_batch(world,&burn,1) && !burn.status && !burn.truncated);
    auto first_empty = std::find(track.fuel.begin(),track.fuel.begin()+burn.out_count,0.);
    CHECK(first_empty != track.fuel.begin()+burn.out_count);
    CHECK(std::abs(track.times[first_empty-track.fuel.begin()] - ship.isp_s*kStandardGravity/20) < 1e-10);
    cde2_sim_destroy(world);
}
} // namespace

int main() {
    orbit(0,IntegratorKind::Dopri54);
    orbit(.92,IntegratorKind::Dop853);
    orbit(1.5,IntegratorKind::Dop853);
    orbit(0,IntegratorKind::Dop853,true);
    orbit(0,IntegratorKind::Dop853,false,true);
    orbit(.92,IntegratorKind::Dop853,false,true);
    orbit(.95,IntegratorKind::Dop853,false,true);
    boundaries();
    abi_and_budgets();
    determinism();
}
