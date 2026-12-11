#include "cde2_sim/world.h"

#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string_view>
#include <tuple>

using namespace cde2::sim;
namespace {
#define CHECK(expr) do { if (!(expr)) { std::fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #expr); std::exit(1); } } while (false)

constexpr uint32_t physical = kFlagActive | kFlagCollidable;
using Clock = std::chrono::steady_clock;

EntityId segment(EntityTable& e, Vec3d p, Vec3d q, double radius, uint32_t flags = physical) {
    const size_t i = e.count();
    const auto id = e.spawn({.position_m = p, .velocity_m_s = q-p, .bounding_radius_m = radius,
                             .flags = flags}, 0, 1);
    e.x[i] = q.x; e.y[i] = q.y; e.z[i] = q.z;
    return id;
}

struct Reference {
    EntityId a, b;
    long double enter, exit, distance;
};

// Independent pairwise interval oracle. All N*(N-1)/2 pairs are visited and the
// quadratic coefficients and discriminant are evaluated in extended precision.
std::vector<Reference> brute_force(const EntityTable& e, double margin) {
    std::vector<Reference> hits;
    for (size_t i = 0; i < e.count(); ++i) {
        if ((e.flags[i] & physical) != physical) continue;
        for (size_t j = i+1; j < e.count(); ++j) {
            if ((e.flags[j] & physical) != physical) continue;
            const long double r = static_cast<long double>(e.radius_m[i]) + e.radius_m[j] + margin;
            const long double x = static_cast<long double>(e.prev_x[i]) - e.prev_x[j];
            const long double y = static_cast<long double>(e.prev_y[i]) - e.prev_y[j];
            const long double z = static_cast<long double>(e.prev_z[i]) - e.prev_z[j];
            const long double dx = (static_cast<long double>(e.x[i]) - e.x[j]) - x;
            const long double dy = (static_cast<long double>(e.y[i]) - e.y[j]) - y;
            const long double dz = (static_cast<long double>(e.z[i]) - e.z[j]) - z;
            const long double a = dx*dx + dy*dy + dz*dz;
            const long double b = x*dx + y*dy + z*dz;
            const long double c = x*x + y*y + z*z - r*r;
            long double enter = 0, exit = 1, u = 0;
            if (a == 0) {
                if (c > 0) continue;
            } else {
                const long double disc = b*b-a*c;
                if (disc < 0) continue;
                const long double root = std::sqrt(disc);
                enter = std::max(0.0L, (-b-root)/a);
                exit = std::min(1.0L, (-b+root)/a);
                if (enter > exit) continue;
                u = std::clamp(-b/a, 0.0L, 1.0L);
            }
            const auto [lo,hi] = std::minmax(e.dense_entity[i], e.dense_entity[j]);
            hits.push_back({lo,hi,enter,exit,std::hypot(x+u*dx,y+u*dy,z+u*dz)});
        }
    }
    std::sort(hits.begin(), hits.end(), [](const Reference& a, const Reference& b) {
        return std::tie(a.a,a.b) < std::tie(b.a,b.b);
    });
    return hits;
}

void compare_to_oracle(const std::vector<Reference>& ref, std::vector<ProximityHit> hits) {
    CHECK(hits.size() == ref.size());
    CHECK(std::is_sorted(hits.begin(), hits.end(), ProximityHit::earlier));
    std::sort(hits.begin(), hits.end(), [](const ProximityHit& a, const ProximityHit& b) {
        return std::tie(a.entity_a,a.entity_b) < std::tie(b.entity_a,b.entity_b);
    });
    for (size_t i = 0; i < hits.size(); ++i) {
        CHECK(hits[i].entity_a == ref[i].a && hits[i].entity_b == ref[i].b);
        CHECK(std::abs(hits[i].fraction-ref[i].enter) < 1e-10L);
        CHECK(std::abs(hits[i].exit_fraction-ref[i].exit) < 1e-10L);
        CHECK(std::abs(hits[i].min_distance_m-ref[i].distance) < 1e-7L);
        CHECK(std::abs(hits[i].normal.norm()-1) < 1e-12);
    }
}

auto bits(const ProximityHit& h) {
    return std::bit_cast<std::array<uint64_t,13>>(std::array<double,13>{
        h.t_contact_s,h.fraction,h.exit_fraction,h.min_distance_m,h.normal.x,h.normal.y,h.normal.z,
        h.contact_pos_m.x,h.contact_pos_m.y,h.contact_pos_m.z,h.rel_vel_m_s.x,h.rel_vel_m_s.y,h.rel_vel_m_s.z});
}

void intervals() {
    auto interval = [](Vec3d p, Vec3d q, double r, double enter, double exit) {
        const auto c = swept_sphere_cpa_fp64(p,q,r);
        CHECK(std::abs(c.entry_fraction-enter) < 1e-13 && std::abs(c.exit_fraction-exit) < 1e-13);
    };
    interval({-10,0,0},{10,0,0},2,0.4,0.6);
    interval({-10,2,0},{10,2,0},2,0.5,0.5);
    interval({-10,2.000000001,0},{10,2.000000001,0},2,-1,-1);
    interval({2,0,0},{2,0,0},2,0,1);
    interval({0,0,0},{10,0,0},2,0,0.2);
    interval({-10,0,0},{-2,0,0},2,1,1);
    interval({-2,0,0},{-10,0,0},2,0,0);
    interval({-1,0,0},{1,0,0},0,0.5,0.5);
    interval({-1,-2,-3},{2,4,6},0,1.0/3,1.0/3);
    for (int n = 1; n <= 512; ++n) {
        const double m = 3*n+7, u = n/(n+m);
        interval({3.0-4*n,4.0+3*n,0},{3+4*m,4-3*m,0},5,u,u);
    }
    interval({-1e-18,0,0},{1e-18,0,0},0,0.5,0.5);

    ThreadPool pool(4);
    SpatialIndex index;
    EntityTable e(4);
    constexpr double origin = 1.5e11;
    const auto a = segment(e,{origin-10000,0,0},{origin+10000,0,0},2);
    const auto b = segment(e,{origin,0,0},{origin,0,0},5);
    const auto marker = segment(e,{origin,5,0},{origin,5,0},5,kFlagActive);
    segment(e,{origin,0,0},{origin,0,0},20,kFlagCollidable);
    index.rebuild(e,pool);
    CHECK(index.indexed_count() == 3);
    std::vector<ProximityHit> hits;
    index.query_entity_contacts(e,0,17,18,pool,hits);
    CHECK(hits.size() == 1 && hits[0].entity_a == a && hits[0].entity_b == b);
    const auto& h = hits[0];
    CHECK(std::abs(h.t_contact_s - (17.0+9993.0/20000)) < 1e-9);
    CHECK(std::abs(h.exit_fraction - 10007.0/20000) < 1e-13);
    CHECK(h.normal.x == -1 && h.contact_pos_m.x == origin-5 && h.rel_vel_m_s.x == 20000);
    std::vector<EntityId> ids;
    index.query_radius(e,{origin,0,0},0,ids);
    CHECK((ids == std::vector<EntityId>{b,marker}));
    CHECK(e.despawn(b));
    index.rebuild(e,pool);
    index.query_radius(e,{origin,0,0},0,ids);
    CHECK((ids == std::vector<EntityId>{marker}));
    e.flags[e.dense_slot(marker)] = 0;
    e.flags[e.dense_slot(a)] = 0;
    index.rebuild(e,pool);
    index.query_radius(e,{origin,0,0},100000,ids);
    CHECK(index.indexed_count() == 0 && ids.empty());

    EntityTable coincident(1025);
    for (int i = 0; i < 1025; ++i)
        segment(coincident,{3,3,3},{3,3,3},1, i == 0 || i == 1024 ? physical : kFlagActive);
    index.rebuild(coincident,pool);
    index.query_entity_contacts(coincident,0,0,1,pool,hits);
    CHECK(hits.size() == 1 && hits[0].fraction == 0 && hits[0].exit_fraction == 1);
    index.query_radius(coincident,{3,3,3},0,ids);
    CHECK(ids == coincident.dense_entity);
}

void planet() {
    SimWorld world({.worker_threads = 4});
    constexpr double radius = 6371000, speed = 50;
    world.set_gravity_field(std::make_shared<AnalyticGravityField>(
        std::vector<AnalyticGravityField::Body>{{.vel_m_s={speed,0,0},.radius_m=radius}}));
    const auto touching = world.spawn_entity({.position_m={radius+102,0,0},.velocity_m_s={speed-200,0,0},
                                               .bounding_radius_m=2});
    const auto grazing = world.spawn_entity({.position_m={-1000,radius+12,0},.velocity_m_s={speed+2000,0,0},
                                              .bounding_radius_m=2});
    CHECK(world.step(1) == SimError::Ok);
    std::vector<ProximityHit> hits;
    world.query_proximity_contacts(0,hits);
    CHECK(hits.size() == 1 && hits[0].entity_a == touching && hits[0].entity_a != grazing);
    const auto& h = hits.front();
    CHECK(h.planet_index == 0 && !h.entity_b.valid());
    CHECK(std::abs(h.t_contact_s-0.5) < 1e-9 && h.exit_fraction == 1);
    CHECK(std::abs(h.contact_pos_m.x - (radius+speed*0.5)) < 1e-6);
    CHECK(std::abs(h.rel_vel_m_s.x+200) < 1e-7 && h.normal.x == 1);
    CHECK(world.events().items().size() == 3);
    const auto& event = world.events().items().back();
    CHECK(event.kind == EventKind::ProximityContact && event.aux_id == 0 && event.entity_a == touching);
    CHECK(event.time_s == h.t_contact_s && event.position_m.x == h.contact_pos_m.x && event.normal.x == 1);
    world.query_proximity_contacts(0,hits);
    CHECK(world.events().size() == 3);
}

void randomized() {
    EntityTable e(2000);
    std::mt19937_64 rng(0xcde230);
    std::uniform_real_distribution<double> unit(-1,1);
    for (size_t i = 0; i < 1992; ++i) {
        Vec3d p{2800*unit(rng),2800*unit(rng),2800*unit(rng)};
        Vec3d d{unit(rng),unit(rng),unit(rng)};
        d = d * (30000*std::abs(unit(rng))/d.norm());
        const double radius = 2 + 48*std::abs(unit(rng));
        segment(e,p,p+d,radius, i%113 == 0 ? kFlagActive : physical);
    }
    // Tangency, common velocity, starting overlap, and identical Morton centers.
    segment(e,{-15000,5,0},{15000,5,0},2);
    segment(e,{0,0,0},{0,0,0},3);
    for (int i = 0; i < 6; ++i) segment(e,{0,0,0},{10,10,10},1);
    ThreadPool serial(1), parallel(16);
    SpatialIndex first, second;
    for (int frame = 0; frame < 4; ++frame) {
        const double margin = frame == 1 ? 3.25 : 0;
        if (frame == 1) {
            for (size_t i = 0; i < e.count(); ++i) { e.prev_y[i] += 1; e.y[i] += 1; }
        }
        if (frame == 2) {
            for (size_t i = 0; i < 60; ++i) e.x[i] += 1e7;
        }
        if (frame == 3) { e.flags[0] = physical; e.flags[1] = kFlagActive; }
        first.rebuild(e,serial); second.rebuild(e,parallel);
        const auto ref = brute_force(e,margin);
        std::vector<ProximityHit> a,b;
        first.query_entity_contacts(e,margin,7,8,serial,a);
        second.query_entity_contacts(e,margin,7,8,parallel,b);
        compare_to_oracle(ref,b);
        CHECK(a.size() == b.size() && a.size() > 25);
        for (size_t i = 0; i < a.size(); ++i) {
            CHECK(a[i].entity_a == b[i].entity_a && a[i].entity_b == b[i].entity_b && bits(a[i]) == bits(b[i]));
        }
        std::printf("2000 entities frame=%d contacts=%zu\n",frame,b.size());
    }
}

void streams() {
    // Two passive populations crossing obliquely, with one physical contact per four lanes.
    // Many disjoint trajectories have overlapping swept boxes. Speed difference is 10 km/s.
    EntityTable e(10000);
    for (int direction : {-1,1}) {
        for (int i = 0; i < 5000; ++i) {
            const double along_row = (i%100)*50.0, z = (i/100)*35.0;
            const Vec3d center{-0.8*along_row,0.6*along_row,z + (direction == 1 && i%4 ? 8 : 0)};
            const Vec3d half{direction*1500.0,direction*2000.0,0};
            segment(e,center-half,center+half,2);
        }
    }
    const auto oracle = brute_force(e,0);
    CHECK(oracle.size() == 1250);
    ThreadPool pool(16);
    SpatialIndex index;
    const auto start = Clock::now();
    index.rebuild(e,pool);
    const double cold = std::chrono::duration<double,std::milli>(Clock::now()-start).count();
    std::vector<ProximityHit> hits;
    std::vector<double> times, totals;
    ProximityScratch scratch;
    for (int i = 0; i < 21; ++i) {
        // Translate the complete snapshot. Distances, velocities and true intervals are invariant.
        for (size_t j = 0; j < e.count(); ++j) { e.prev_x[j] += 1; e.x[j] += 1; }
        const auto t0 = Clock::now();
        index.rebuild(e,pool);
        const auto t = Clock::now();
        index.query_entity_contacts(e,0,0,1,pool,hits,&scratch);
        const auto done = Clock::now();
        times.push_back(std::chrono::duration<double,std::milli>(done-t).count());
        totals.push_back(std::chrono::duration<double,std::milli>(done-t0).count());
    }
    compare_to_oracle(oracle,hits);
    times.erase(times.begin());
    totals.erase(totals.begin());
    std::sort(times.begin(),times.end());
    std::sort(totals.begin(),totals.end());
    std::printf("5000+5000 unpowered objects, 49995000 oracle pairs, %zu contacts; cold build %.3f ms, "
                "query P50 %.3f ms P95 %.3f ms, rebuild+query P50 %.3f ms P95 %.3f ms\n",
                hits.size(),cold,times[10],times[19],totals[10],totals[19]);
}

void volumes() {
    // 1. Expanding sphere: fast crossing + cloud expanding faster than relative motion (a < 0)
    //    + multi-tick chord additivity (time-step invariance).
    {
        const auto ov = swept_expanding_sphere_overlap_fp64({-100, 0, 0}, {100, 0, 0}, 10.0, 10.0, 5.0);
        CHECK(ov.hit && std::abs(ov.entry_fraction - 0.425) < 1e-12 && std::abs(ov.exit_fraction - 0.575) < 1e-12);
        CHECK(std::abs(ov.path_length_m - 30.0) < 1e-12 && ov.min_radial_offset_m < 1e-12);
        // Cloud expanding faster than target moves (r: 2 -> 22, |d| = 4, target starts at x=10 => enters at u=0.4).
        const auto fast_expand = swept_expanding_sphere_overlap_fp64({10, 0, 0}, {14, 0, 0}, 2.0, 22.0, 0.0);
        // |10 + 4u| = 2 + 20u => 16u = 8 => u = 0.5, stays inside to u = 1.0!
        CHECK(fast_expand.hit && std::abs(fast_expand.entry_fraction - 0.5) < 1e-12 &&
              std::abs(fast_expand.exit_fraction - 1.0) < 1e-12);
        // Time-step invariance: 1 tick vs 4 sub-ticks across an expanding sphere sum to identical path length!
        const Vec3d p0{-80, 12, 0}, p1{80, 12, 0};
        const double r0 = 15.0, r1 = 25.0, tr = 3.0;
        const auto full = swept_expanding_sphere_overlap_fp64(p0, p1, r0, r1, tr);
        CHECK(full.hit);
        double split_len = 0.0;
        for (int k = 0; k < 4; ++k) {
            const double f0 = k / 4.0, f1 = (k + 1) / 4.0;
            const auto sub = swept_expanding_sphere_overlap_fp64(
                p0 + (p1 - p0) * f0, p0 + (p1 - p0) * f1, std::lerp(r0, r1, f0), std::lerp(r0, r1, f1), tr);
            if (sub.hit) split_len += sub.path_length_m;
        }
        CHECK(std::abs(split_len - full.path_length_m) < 1e-10);
    }

    // 2. Expanding oriented capsule: head-on, broadside, oblique, end-cap grazing, and multi-tick invariance.
    {
        // Head-on along X-axis through a 200 m capsule (h=100, r=10, target r=5 => spans [-115, +115]).
        const auto head_on = swept_expanding_capsule_overlap_fp64(
            {-500, 0, 0}, {500, 0, 0}, {1, 0, 0}, 10.0, 10.0, 100.0, 100.0, 5.0);
        CHECK(head_on.hit && std::abs(head_on.path_length_m - 230.0) < 1e-11 && head_on.min_radial_offset_m < 1e-12);

        // Broadside crossing along Y at x=50 (inside cylinder body, spans y in [-15, +15] => path 30 m).
        const auto broadside = swept_expanding_capsule_overlap_fp64(
            {50, -100, 0}, {50, 100, 0}, {1, 0, 0}, 10.0, 10.0, 100.0, 100.0, 5.0);
        CHECK(broadside.hit && std::abs(broadside.path_length_m - 30.0) < 1e-11 &&
              std::abs(broadside.axial_offset_m - 50.0) < 1e-11 && broadside.min_radial_offset_m < 1e-12);

        // Miss past end-cap: x=120 > h + r + tr = 115.
        const auto miss_cap = swept_expanding_capsule_overlap_fp64(
            {120, -100, 0}, {120, 100, 0}, {1, 0, 0}, 10.0, 10.0, 100.0, 100.0, 5.0);
        CHECK(!miss_cap.hit);

        // Oblique crossing of an expanding tilted capsule: verify exact multi-tick path additivity + dense oracle!
        const Vec3d axis{3.0, 4.0, 0.0};
        const Vec3d u_hat = axis * (1.0 / axis.norm());
        const Vec3d q0{-200, 150, -30}, q1{250, -120, 40};
        const double r0 = 12.0, r1 = 24.0, h0 = 80.0, h1 = 120.0, tr = 4.0;
        const auto ob = swept_expanding_capsule_overlap_fp64(q0, q1, axis, r0, r1, h0, h1, tr);
        CHECK(ob.hit && ob.volume_m3 > 0.0);
        double sub_sum = 0.0;
        for (int k = 0; k < 5; ++k) {
            const double f0 = k / 5.0, f1 = (k + 1) / 5.0;
            const auto sub = swept_expanding_capsule_overlap_fp64(
                q0 + (q1 - q0) * f0, q0 + (q1 - q0) * f1, axis,
                std::lerp(r0, r1, f0), std::lerp(r0, r1, f1),
                std::lerp(h0, h1, f0), std::lerp(h0, h1, f1), tr);
            if (sub.hit) sub_sum += sub.path_length_m;
        }
        CHECK(std::abs(sub_sum - ob.path_length_m) < 1e-10);

        // Verify analytic [entry, exit] against 20,000-sample brute-force oracle along u in [0, 1].
        constexpr int kSamples = 20000;
        double first_u = 2.0, last_u = -1.0;
        for (int s = 0; s <= kSamples; ++s) {
            const double u = static_cast<double>(s) / kSamples;
            const Vec3d q = q0 + (q1 - q0) * u;
            const double h = std::lerp(h0, h1, u);
            const double reff = std::lerp(r0, r1, u) + tr;
            const double z = std::clamp(q.dot(u_hat), -h, h);
            if ((q - u_hat * z).norm_sq() <= reff * reff) {
                first_u = std::min(first_u, u);
                last_u = std::max(last_u, u);
            }
        }
        CHECK(std::abs(ob.entry_fraction - first_u) < 2.0 / kSamples);
        CHECK(std::abs(ob.exit_fraction - last_u) < 2.0 / kSamples);
    }
}
} // namespace
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string_view suite(argv[1]);
    if (suite == "intervals") intervals();
    else if (suite == "planet") planet();
    else if (suite == "randomized") randomized();
    else if (suite == "streams") streams();
    else if (suite == "volumes") volumes();
    else return 2;
}
