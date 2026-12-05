#pragma once
// Dashboard-only diagnostics. These values never authorize contact or collision.
// REBOUND provides relative-state magnitudes; the compatibility adapter keeps
// the dashboard's eccentricity vector, circular angles and unbound/null rules.
inline void display_orbit(decltype(&reb_orbit_from_particle_err) orbit_fn,
                          const double* row,const double* center,double g,double* out) noexcept {
    const double nan=std::numeric_limits<double>::quiet_NaN();
    std::fill(out,out+14,nan);
    Vec r={row[0]-center[0],row[1]-center[1],row[2]-center[2]};
    Vec v={row[3]-center[3],row[4]-center[4],row[5]-center[5]};
    double pm=std::max(0.,center[6]),bm=std::max(0.,row[6]),mu=g*(pm+bm);
    double d=std::sqrt(dot(r,r)),speed=std::sqrt(dot(v,v));
    Vec h=cross(r,v);
    double hm=std::sqrt(dot(h,h));
    if (!(d>0) || !(mu>0) || !(hm>0)) return;
    reb_particle p{},primary{};
    p.x=r[0]; p.y=r[1]; p.z=r[2]; p.vx=v[0]; p.vy=v[1]; p.vz=v[2];
    primary.m=pm+bm;
    int error=0;
    auto base=orbit_fn(g,p,primary,&error);
    if (!error) { d=base.d; speed=base.v; hm=base.h; }
    Vec node={-h[1],h[0],0};
    double nm=std::sqrt(dot(node,node));
    Vec e=plus(times(cross(v,h),1./mu),times(r,-1./d));
    double ecc=std::sqrt(dot(e,e));
    constexpr double tolerance=8*std::numeric_limits<double>::epsilon();
    double kinetic=.5*speed*speed,potential=mu/d,energy=kinetic-potential;
    double a=std::abs(energy)>tolerance*std::max(kinetic,potential) ? -mu/(2*energy) : nan;
    const double pi=std::acos(-1.),tau=2*pi;
    auto angle=[tau](double value) { double result=std::fmod(value,tau); return result<0 ? result+tau : result; };
    const Vec normal=times(h,1./hm);
    auto in_plane_angle=[&](Vec from,Vec to) {
        return angle(std::atan2(dot(cross(from,to),normal),dot(from,to)));
    };
    bool has_node=nm>tolerance*hm,has_peri=ecc>tolerance*std::max(1.,speed*hm/mu);
    Vec axis=has_node ? node : Vec{1,0,0};
    double inc=std::atan2(nm,h[2]);
    double ascending=has_node ? angle(std::atan2(node[1],node[0])) : 0;
    double omega=has_peri ? in_plane_angle(axis,e) : 0;
    double f=in_plane_angle(has_peri ? e : axis,r);
    double peri=(hm/mu)*(hm/(1+ecc)),n=0,period=nan,apo=nan,hill=0;
    if (std::isfinite(a) && a>0) {
        n=std::sqrt(mu/a)/a;
        if (n>0) period=tau/n;
        apo=a*(1+ecc);
        if (pm>0 && bm>0) hill=a*std::pow(bm/(3*pm),1./3.);
    }
    const double result[]={a,ecc,inc,ascending,omega,f,period,n,hm,d,speed,hill,peri,apo};
    std::copy(result,result+14,out);
}
