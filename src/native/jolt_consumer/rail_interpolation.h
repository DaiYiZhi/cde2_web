#pragma once
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstring>

// Keep the Hermite arithmetic identical across consumers without changing
// contraction of unrelated Jolt code or its historical linear expressions.
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC push_options
#pragma GCC optimize ("fp-contract=off")
#endif
#if defined(__clang__)
#define CDE2_RAIL_NO_CONTRACT _Pragma("clang fp contract(off)")
#else
#define CDE2_RAIL_NO_CONTRACT
#endif

// Shared by the numerical flight core and Jolt's kinematic ephemeris reader.
// No simulation state, allocation, or monotonic-query assumption.
namespace cde2_rail {
struct Interval { size_t left; double u, h; };
inline void coefficients(double p0,double p1,double v0,double v1,double h,double* c) noexcept {
    CDE2_RAIL_NO_CONTRACT
    const double d=p1-p0;c[0]=p0;c[1]=h*v0;
    c[2]=3*d-2*c[1]-h*v1;c[3]=-2*d+c[1]+h*v1;
}
inline void component(const double* c,double u,double h,double& p,double& v) noexcept {
    CDE2_RAIL_NO_CONTRACT
    p=c[0]+u*(c[1]+u*(c[2]+u*c[3]));
    v=(c[1]+u*(2*c[2]+3*u*c[3]))/h;
}
inline bool geometry(size_t frames, double dt, double start, double end) noexcept {
    CDE2_RAIL_NO_CONTRACT
    const double magnitude=std::max(std::abs(start),std::abs(end));
    const double ulp=std::nextafter(magnitude,INFINITY)-magnitude;
    return frames>=2 && std::isfinite(dt) && dt>0 && std::isfinite(start) &&
        std::isfinite(end) && end>start && dt>=ulp && start+dt>start &&
        end>start+(frames-2)*dt && end-(start+(frames-2)*dt)<=dt;
}
inline bool interval(double t, size_t frames, double dt, bool hermite,
                     double start, double end, Interval& out) noexcept {
    CDE2_RAIL_NO_CONTRACT
    if (!std::isfinite(t)) return false;
    if (hermite) {
        if (t<start || t>end) return false;
        out.left=std::min(size_t((t-start)/dt),frames-2);
        auto knot=[&](size_t i){return i==frames-1?end:start+i*dt;};
        if(out.left && t<knot(out.left)) --out.left;
        if(out.left<frames-2 && t>=knot(out.left+1)) ++out.left;
        const double t0=knot(out.left);
        out.h=knot(out.left+1)-t0;
        out.u=(t-t0)/out.h;
    } else {
        const double p=frames<=1 || dt<=0 ? 0 : std::max(0.,std::min(t/dt,double(frames-1)));
        out.left=size_t(p); out.u=p-out.left; out.h=dt;
    }
    return true;
}
inline bool evaluate(const double* a, const double* b, const Interval& q,
                     bool hermite, double* out) noexcept {
    CDE2_RAIL_NO_CONTRACT
    if (hermite && (q.u==0 || q.u==1)) {
        std::memcpy(out,q.u==0?a:b,6*sizeof(double));
    } else if (hermite) {
        for (size_t j=0;j<3;++j) {
            double c[4];coefficients(a[j],b[j],a[j+3],b[j+3],q.h,c);
            component(c,q.u,q.h,out[j],out[j+3]);
        }
    } else {
        for(size_t j=0;j<6;++j) out[j]=a[j]+(b[j]-a[j])*q.u;
    }
    for(size_t j=0;j<6;++j) if(!std::isfinite(out[j])) return false;
    return true;
}
}
#undef CDE2_RAIL_NO_CONTRACT
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC pop_options
#endif
