#pragma once

#include <array>
#include <cmath>
#include <limits>

namespace cde2_rail {

struct RailState {
    double x, y, z;
    double vx, vy, vz;
};
static_assert(sizeof(RailState) == 6 * sizeof(double));

namespace contact {
using Point = std::array<long double, 3>;
using Polynomial = std::array<long double, 6>;

inline long double dot(const Point &a, const Point &b)
{
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
}

// Form differences at the stored knots before interpolating. Common orbital
// motion and the display origin do not belong in the contact calculation.
struct RelativeCurve {
    std::array<Point, 4> c{};
    Point end, end_velocity;
    bool linear = true;

    RelativeCurve(const RailState &a0, const RailState &b0, const RailState &a1,
                  const RailState &b1, long double h, bool hermite_a, bool hermite_b)
    {
        auto difference = [](double a, double b) { return static_cast<long double>(a) - b; };
        c[0] = {difference(a0.x,b0.x), difference(a0.y,b0.y), difference(a0.z,b0.z)};
        end = {difference(a1.x,b1.x), difference(a1.y,b1.y), difference(a1.z,b1.z)};
        c[1] = {difference(a0.vx,b0.vx), difference(a0.vy,b0.vy), difference(a0.vz,b0.vz)};
        end_velocity = {difference(a1.vx,b1.vx), difference(a1.vy,b1.vy), difference(a1.vz,b1.vz)};
        const Point da = {difference(a1.x,a0.x), difference(a1.y,a0.y), difference(a1.z,a0.z)};
        const Point db = {difference(b1.x,b0.x), difference(b1.y,b0.y), difference(b1.z,b0.z)};
        const Point va0 = {a0.vx,a0.vy,a0.vz}, va1 = {a1.vx,a1.vy,a1.vz};
        const Point vb0 = {b0.vx,b0.vy,b0.vz}, vb1 = {b1.vx,b1.vy,b1.vz};
        for (size_t i = 0; i < 3; ++i) {
            const long double delta = end[i] - c[0][i];
            if (hermite_a || hermite_b) {
                if (hermite_a && hermite_b) {
                    c[1][i] *= h;
                    end_velocity[i] *= h;
                } else {
                    c[1][i] = (hermite_a ? va0[i]*h : da[i]) - (hermite_b ? vb0[i]*h : db[i]);
                    end_velocity[i] = (hermite_a ? va1[i]*h : da[i]) - (hermite_b ? vb1[i]*h : db[i]);
                }
                const long double left = c[1][i] - delta, right = end_velocity[i] - delta;
                c[2][i] = -2*left - right;
                c[3][i] = left + right;
                linear &= c[2][i] == 0 && c[3][i] == 0;
            } else {
                c[1][i] = end_velocity[i] = delta;
            }
        }
    }

    Point position(long double u) const
    {
        Point p;
        // Anchor at the nearer knot, including exact endpoint values.
        for (size_t i = 0; i < 3; ++i) {
            if (u <= 0.5L)
                p[i] = c[0][i] + u*(c[1][i] + u*(c[2][i] + u*c[3][i]));
            else {
                const long double v = u - 1;
                p[i] = end[i] + v*(end_velocity[i] + v*(c[2][i] + (3+v)*c[3][i]));
            }
        }
        return p;
    }

    long double radial_velocity(long double u) const
    {
        Point v;
        for (size_t i = 0; i < 3; ++i)
            v[i] = c[1][i] + u*(2*c[2][i] + 3*u*c[3][i]);
        return dot(position(u), v);
    }
};

// A degree-five radial velocity has at most five interior roots. Its
// derivative's roots partition it into monotone pieces, including repeated
// roots at the partition boundaries. All workspaces are fixed-size.
struct Roots {
    std::array<long double, 5> values{};
    size_t size = 0;
};

template<class Evaluate>
long double bisect(long double lo, long double hi, bool lo_negative, Evaluate evaluate)
{
    for (;;) {
        const long double mid = lo + (hi-lo)*0.5L;
        if (mid == lo || mid == hi) return hi;
        const long double value = evaluate(mid);
        if (value == 0) return mid;
        if ((value < 0) == lo_negative) lo = mid;
        else hi = mid;
    }
}

template<class Evaluate>
Roots roots_between_extrema(const Roots &extrema, Evaluate evaluate)
{
    Roots roots;
    long double lo = 0, at_lo = evaluate(lo);
    for (size_t i = 0; i <= extrema.size; ++i) {
        const long double hi = i == extrema.size ? 1 : extrema.values[i];
        const long double at_hi = evaluate(hi);
        if (at_hi == 0 && hi < 1)
            roots.values[roots.size++] = hi;
        else if (at_lo != 0 && at_hi != 0 && (at_lo < 0) != (at_hi < 0))
            roots.values[roots.size++] = bisect(lo, hi, at_lo < 0, evaluate);
        lo = hi;
        at_lo = at_hi;
    }
    return roots;
}

inline Polynomial derivative(const Polynomial &p, int degree)
{
    Polynomial result{};
    for (int i = 1; i <= degree; ++i) result[i-1] = i*p[i];
    return result;
}

inline Roots polynomial_roots(const Polynomial &p, int degree)
{
    while (degree && p[degree] == 0) --degree;
    if (!degree) return {};
    if (degree == 1) {
        Roots roots;
        const long double u = -p[0]/p[1];
        if (u > 0 && u < 1) roots.values[roots.size++] = u;
        return roots;
    }
    const Roots extrema = polynomial_roots(derivative(p, degree), degree-1);
    return roots_between_extrema(extrema, [&](long double u) {
        long double value = p[degree];
        for (int i = degree-1; i >= 0; --i) value = value*u + p[i];
        return value;
    });
}

inline Roots distance_extrema(const RelativeCurve &curve)
{
    if (curve.linear) {
        const auto &v = curve.c[1];
        return polynomial_roots({dot(curve.c[0], v), dot(v, v)}, 1);
    }
    // d(|p|^2)/du = 2 p.v. Retain the factored p.v evaluation when
    // locating its zeros: expanding |p|^2 loses small targets on long paths.
    Polynomial radial{};
    for (size_t i = 0; i <= 3; ++i)
        for (size_t j = 1; j <= 3; ++j)
            radial[i+j-1] += j * dot(curve.c[i], curve.c[j]);
    return roots_between_extrema(polynomial_roots(derivative(radial, 5), 4),
                                 [&](long double u) { return curve.radial_velocity(u); });
}

// On each monotone distance interval there is at most one entry. The left
// endpoint belongs to the preceding interval (the first pose is handled by
// Jolt). This also keeps a shared knot or an isolated graze from firing twice.
template<class Visit>
void visit_entries(const RelativeCurve &curve, long double radius, Visit visit)
{
    const long double radius_sq = radius*radius;
    auto gap = [&](long double u) {
        const Point p = curve.position(u);
        return dot(p,p) - radius_sq;
    };
    const Roots extrema = distance_extrema(curve);
    long double lo = 0;
    bool inside = gap(0) <= 0;
    for (size_t i = 0; i <= extrema.size; ++i) {
        const long double hi = i == extrema.size ? 1 : extrema.values[i];
        const Point witness = curve.position(hi);
        long double distance = dot(witness,witness) - radius_sq;
        // A tangential minimum can round a few arithmetic ulps away from
        // zero. Only snap an interior extremum, in extended precision.
        if (i < extrema.size && std::abs(distance) <= 4*std::numeric_limits<long double>::epsilon()*radius_sq)
            distance = 0;
        if (!inside && distance <= 0) {
            const long double entry = distance == 0 ? hi : bisect(lo, hi, false, gap);
            visit(entry, witness);
        }
        inside = distance <= 0;
        lo = hi;
    }
}
} // namespace contact
} // namespace cde2_rail
